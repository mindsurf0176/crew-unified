"""Experimental direct Cloud Code transport using only Crew's own Google login.

The service may reject consumer accounts or independently registered OAuth apps.
Transport support does not establish Google authorization or account entitlement.
The compatibility preset sends the pinned Antigravity client metadata used by
OpenCodex. Crew is unofficial; no CLI credentials or API fallback is used. Onboarding
is available only through explicit setup_project, never generation or discovery.
"""
from __future__ import annotations

import asyncio
import json
import re
import uuid
from typing import Protocol

import httpx

from .google_oauth import OAuthError
from .providers import (Action, Provider, ProviderError, MAX_OUTPUT_BYTES,
    _actual_usage, _content, _messages, _native_action, _provider_http_error,
    _text_action, _tools)

PROJECT_URL = 'https://cloudcode-pa.googleapis.com/v1internal:loadCodeAssist'
INFERENCE_URL = 'https://daily-cloudcode-pa.googleapis.com/v1internal:generateContent'
MODELS_URL = 'https://daily-cloudcode-pa.googleapis.com/v1internal:fetchAvailableModels'
ONBOARD_URL = 'https://daily-cloudcode-pa.googleapis.com/v1internal:onboardUser'
# OpenCodex 5c350d013261e84fd1b2d965c5b08976a8b7da24 compatibility profile.
# These are wire identity fields, not the identity of the Crew product.
IDE_VERSION = '2.5.5'
USER_AGENT = f'antigravity/ide/{IDE_VERSION} (os_type=windows; arch=amd64; aidev_client; auth_method=oauth)'
CLI_USER_AGENT = 'antigravity/cli/1.3.4 (os_type=darwin; arch=arm64; aidev_client; auth_method=oauth)'
CLI_WIRE_MODEL = re.compile(r'^gemini-4-[a-z][a-z0-9]*(?:-(?:low|medium|high|xhigh))?$')
PROJECT_METADATA = {'ideType': 'ANTIGRAVITY'}
ONBOARD_METADATA = {'ide_type': 'ANTIGRAVITY', 'ide_name': 'antigravity', 'ide_version': IDE_VERSION}
REQUEST_TIMEOUT = 120
SETUP_ATTEMPTS = 20
SETUP_POLL_SECONDS = 1
CONNECT_ATTEMPTS = 2
_OPERATIONS = {PROJECT_URL: 'project', INFERENCE_URL: 'inference', MODELS_URL: 'catalog', ONBOARD_URL: 'setup'}
_TRACE_PHASES = {
    'connection.connect_tcp': 'connect', 'connection.start_tls': 'tls',
    'http11.send_request_headers': 'send_headers', 'http2.send_request_headers': 'send_headers',
    'http11.send_request_body': 'send_body', 'http2.send_request_body': 'send_body',
    'http11.receive_response_headers': 'response_headers', 'http2.receive_response_headers': 'response_headers',
    'http11.receive_response_body': 'response_body', 'http2.receive_response_body': 'response_body',
}
_DISABLED_MESSAGE = 'this service has been disabled in this account for violation of terms of service'
_ERROR_STATUSES = frozenset({'INVALID_ARGUMENT', 'UNAUTHENTICATED', 'PERMISSION_DENIED', 'RESOURCE_EXHAUSTED', 'NOT_FOUND', 'INTERNAL', 'UNAVAILABLE', 'DEADLINE_EXCEEDED', 'ACCOUNT_DISABLED'})
_FINISH_REASONS = frozenset({'STOP', 'MAX_TOKENS', 'SAFETY', 'RECITATION', 'OTHER', 'BLOCKLIST', 'PROHIBITED_CONTENT', 'SPII', 'MALFORMED_FUNCTION_CALL', 'UNEXPECTED_TOOL_CALL'})


def _diagnose(error, stage, reason, *, http_status=None, error_status=None, finish_reason=None, function_count=None):
    """Fixed metadata only; never copy input, response messages or arguments."""
    values = {'stage': stage, 'reason': reason}
    if type(http_status) is int and 100 <= http_status <= 599:
        values['http_status'] = http_status
    if isinstance(error_status, str) and error_status in _ERROR_STATUSES:
        values['error_status'] = error_status
    if finish_reason is not None:
        values['finish_reason'] = finish_reason if isinstance(finish_reason, str) and finish_reason in _FINISH_REASONS else 'unknown'
    if type(function_count) is int:
        values['function_count'] = min(2, max(0, function_count))
    error.diagnostics = values
    return error


class TokenManager(Protocol):
    async def access_token(self) -> str: ...


def _project_id(payload: dict) -> str | None:
    for name in ('cloudaicompanionProject', 'projectId', 'project'):
        value = payload.get(name)
        if isinstance(value, dict):
            value = value.get('id')
        if isinstance(value, str) and re.fullmatch(r'[A-Za-z0-9][A-Za-z0-9._:-]{0,127}', value):
            return value
    return None


def _failure(response: httpx.Response, payload: dict) -> ProviderError:
    error = payload.get('error')
    failure = None
    if isinstance(error, dict):
        message = error.get('message')
        code = error.get('status')
        # Read only to classify; never relay the remote message or credential.
        if code == 'ACCOUNT_DISABLED' or (isinstance(message, str) and _DISABLED_MESSAGE in ' '.join(message.casefold().split())):
            failure = ProviderError('Google has disabled this account for the service. Resolve the restriction with Google; disabled-account responses are never retried.', code='account_disabled')
    failure = failure or _provider_http_error(httpx.Response(response.status_code, json=payload), 'antigravity-oauth')
    return _diagnose(failure, 'http', 'http_error', http_status=response.status_code,
                     error_status=error.get('status') if isinstance(error, dict) else None)


def _transport_class(error: httpx.HTTPError) -> str:
    for kind, name in ((httpx.ConnectTimeout, 'connect_timeout'), (httpx.ConnectError, 'connect_error'),
            (httpx.ReadTimeout, 'read_timeout'), (httpx.ReadError, 'read_error'),
            (httpx.WriteTimeout, 'write_timeout'), (httpx.WriteError, 'write_error'),
            (httpx.PoolTimeout, 'pool_timeout'), (httpx.ProtocolError, 'protocol_error'),
            (httpx.ProxyError, 'proxy_error')):
        if isinstance(error, kind):
            return name
    return 'transport_error'


class AntigravityProvider(Provider):
    """Bounded function decisions; the common Engine retains tool execution."""
    experimental = True
    ready = False  # Registration/account entitlement requires separate live proof.

    def __init__(self, token_manager: TokenManager, *, client: httpx.AsyncClient | None = None):
        self.token_manager, self.client = token_manager, client
        self.latest_usage = None
        self.latest_transport = None

    async def _validate_snapshot(self, snapshot):
        if snapshot is not None:
            validator = getattr(self.token_manager, 'validate_snapshot', None)
            if validator is None:
                raise ProviderError('The Crew OAuth account binding cannot be verified.', code='auth_required')
            await validator(snapshot['binding'])

    async def _post(self, client: httpx.AsyncClient, url: str, token: str, body: dict, *, snapshot=None) -> dict:
        if url not in (PROJECT_URL, INFERENCE_URL, MODELS_URL, ONBOARD_URL):
            raise ProviderError('The Google transport endpoint is not permitted.', code='provider_error')
        user_agent = CLI_USER_AGENT if url == MODELS_URL or (url == INFERENCE_URL and CLI_WIRE_MODEL.fullmatch(str(body.get('model', '')))) else USER_AGENT
        headers = {'Authorization': 'Bearer ' + token, 'Content-Type': 'application/json',
                   'Accept': 'application/json', 'User-Agent': user_agent}
        recovered = None
        for attempt in range(1, CONNECT_ATTEMPTS + 1):
            await self._validate_snapshot(snapshot)
            trace_state = {'phase': 'unknown', 'sent': False, 'connect_failed': False}
            async def trace(event, _info, _state=trace_state):
                # Never inspect/copy trace info: it can contain credentials,
                # addresses or raw exception messages. Unknown events fail closed.
                base, _, outcome = event.rpartition('.')
                phase = _TRACE_PHASES.get(base)
                if phase is None and outcome == 'started' and base not in {
                        'connection.close', 'http11.response_closed', 'http2.response_closed'}:
                    _state['connect_failed'] = False
                    _state['phase'] = 'unknown'
                    if base.startswith(('http11.', 'http2.')):
                        _state['sent'] = True
                if phase is not None and outcome in {'started', 'failed'}:
                    _state['phase'] = phase
                    if outcome == 'started':
                        _state['connect_failed'] = False
                        if phase in {'send_headers', 'send_body', 'response_headers', 'response_body'}:
                            _state['sent'] = True
                    elif phase in {'connect', 'tls'}:
                        _state['connect_failed'] = not _state['sent']
            try:
                async with client.stream('POST', url, headers=headers, json=body,
                        timeout=REQUEST_TIMEOUT, follow_redirects=False, extensions={'trace': trace}) as response:
                    # Receiving a response proves this attempt was sent even if a
                    # custom transport emitted no HTTPcore trace events.
                    trace_state.update(phase='response_body', sent=True, connect_failed=False)
                    data = bytearray()
                    async for chunk in response.aiter_bytes():
                        if len(data) + len(chunk) > MAX_OUTPUT_BYTES:
                            raise ProviderError('Google returned a response exceeding the size limit.', code='provider_error')
                        data.extend(chunk)
                    try:
                        payload = json.loads(data)
                    except (ValueError, UnicodeError):
                        if response.status_code >= 300:
                            raise _failure(response, {}) from None
                        raise _diagnose(ProviderError('Google returned an invalid JSON response.', code='provider_error'), 'envelope', 'invalid_json', http_status=response.status_code) from None
                    if not isinstance(payload, dict):
                        raise _diagnose(ProviderError('Google returned an invalid response shape.', code='provider_error'), 'envelope', 'invalid_envelope', http_status=response.status_code)
                    if response.status_code >= 300 or 'error' in payload:
                        raise _failure(response, payload)
                    if recovered is not None:
                        self.latest_transport = dict(recovered, attempt=attempt, retried=True, recovered=True)
                    return payload
            except httpx.HTTPError as error:
                presend = (isinstance(error, (httpx.ConnectError, httpx.ConnectTimeout))
                           and trace_state['connect_failed'] and not trace_state['sent'])
                diagnostic = {'operation': _OPERATIONS[url], 'phase': trace_state['phase'],
                              'error_class': _transport_class(error), 'attempt': attempt,
                              'retried': attempt > 1, 'recovered': False, 'pre_send_failure': bool(presend)}
                if presend and attempt < CONNECT_ATTEMPTS:
                    recovered = dict(diagnostic)
                    self.latest_transport = recovered
                    continue
                self.latest_transport = diagnostic
                failure = ProviderError('The Google transport failed. Only a confirmed pre-send connection failure may be retried; other requests are not repeated automatically.', code='network_error')
                failure.transport_diagnostics = dict(diagnostic)
                raise failure from None

    async def generate(self, messages: list[dict], tools: list[dict], *, model: str,
                       cwd: str, effort: str = '') -> Action:
        self.latest_usage = None
        self.latest_transport = None
        from .catalog import parse_route
        try:
            if not isinstance(model, str):
                raise ValueError('Invalid model')
            parse_route('antigravity-oauth/' + model)
        except ValueError:
            raise ProviderError('Choose an explicit Gemini model ID for this experimental Google connection.', code='model_unavailable')
        if effort not in ('', 'auto'):
            raise ProviderError('Reasoning effort is not verified for this experimental connection; choose auto.', code='cli_incompatible')
        try:
            history, declarations = _messages(messages), _tools(tools)
        except ProviderError as error:
            raise _diagnose(error, 'input', 'invalid_input') from None
        request = {'contents': [{'role': 'model' if m['role'] == 'assistant' else 'user',
                    'parts': _content(m, 'gemini')} for m in history if m['role'] != 'system']}
        system = '\n'.join(m['content'] for m in history if m['role'] == 'system')
        if system:
            request['systemInstruction'] = {'parts': [{'text': system}]}
        if declarations:
            request['tools'] = [{'functionDeclarations': [{'name': f'tool_{i}',
                'description': t['description'], 'parametersJsonSchema': t['schema']}
                for i, t in enumerate(declarations)]}]
        result = await self._authorized(lambda client, token, snapshot: self._generate(client, token, model, request, snapshot=snapshot))
        self.latest_usage = _actual_usage(result, 'gemini-api')
        candidates = result.get('candidates')
        if not isinstance(candidates, list) or len(candidates) != 1 or not isinstance(candidates[0], dict):
            raise _diagnose(ProviderError('Google did not return one complete model decision.', code='provider_error'), 'decision', 'invalid_candidates', http_status=200)
        candidate = candidates[0]
        if candidate.get('finishReason') not in (None, 'STOP'):
            raise _diagnose(ProviderError('Google did not complete the model decision.', code='provider_error'), 'decision', 'non_stop', http_status=200, finish_reason=candidate.get('finishReason'))
        content = candidate.get('content')
        parts = content.get('parts') if isinstance(content, dict) else None
        if not isinstance(parts, list) or any(not isinstance(p, dict) for p in parts):
            raise _diagnose(ProviderError('Google returned invalid model content.', code='provider_error'), 'decision', 'invalid_content', http_status=200, finish_reason=candidate.get('finishReason'))
        calls = [p['functionCall'] for p in parts if 'functionCall' in p]
        if len(calls) > 1 or any(not isinstance(call, dict) for call in calls):
            raise _diagnose(ProviderError('Google returned multiple or invalid function decisions; none were executed.', code='provider_error'), 'decision', 'multiple_calls' if len(calls) > 1 else 'invalid_function', http_status=200, finish_reason=candidate.get('finishReason'), function_count=len(calls))
        text = '\n'.join(p['text'] for p in parts if isinstance(p.get('text'), str) and not p.get('thought'))
        if calls:
            try:
                return _native_action(calls[0].get('name', ''), calls[0].get('args'), text, tools)
            except ProviderError as error:
                reason = 'unknown_function' if str(error) == 'The provider returned an unknown function name.' else 'invalid_arguments'
                raise _diagnose(error, 'decision', reason, http_status=200, finish_reason=candidate.get('finishReason'), function_count=1) from None
        try:
            return _text_action(text)
        except ProviderError as error:
            raise _diagnose(error, 'decision', 'empty_text', http_status=200, finish_reason=candidate.get('finishReason'), function_count=0) from None

    async def _authorized(self, operation):
        # No hard-error retries, account rotation or paid API fallback.
        self.latest_transport = None
        try:
            async with asyncio.timeout(REQUEST_TIMEOUT):
                try:
                    reader = getattr(self.token_manager, 'credential_snapshot', None)
                    snapshot = await reader() if reader is not None else None
                    if reader is not None and (not isinstance(snapshot, dict)
                            or not isinstance(snapshot.get('binding'), str)
                            or not re.fullmatch(r'[a-f0-9]{64}', snapshot['binding'])):
                        raise ProviderError('The Crew OAuth account binding is invalid.', code='auth_required')
                    token = snapshot.get('access_token') if snapshot is not None else await self.token_manager.access_token()
                except OAuthError as error:
                    raise ProviderError(str(error), code=error.code) from None
                if not isinstance(token, str) or not token or any(c.isspace() for c in token):
                    raise ProviderError('Crew Google sign-in did not provide a valid credential.', code='auth_required')
                if self.client is None:
                    async with httpx.AsyncClient(follow_redirects=False, trust_env=False) as client:
                        result = await operation(client, token, snapshot)
                else:
                    result = await operation(self.client, token, snapshot)
                await self._validate_snapshot(snapshot)
                return result
        except OAuthError as error:
            raise ProviderError(str(error), code=error.code) from None
        except TimeoutError:
            raise ProviderError('The Google operation exceeded its time limit.', code='timeout') from None

    async def _cached_project(self, snapshot=None):
        try:
            reader = getattr(self.token_manager, 'project_id', None)
            project = snapshot.get('project_id') if snapshot is not None else reader() if reader is not None else None
        except OAuthError as error:
            raise ProviderError(str(error), code=error.code) from None
        if project is not None:
            if not isinstance(project, str) or not re.fullmatch(r'[A-Za-z0-9][A-Za-z0-9._:-]{0,127}', project):
                raise ProviderError('The Crew-owned project setting is invalid.', code='project_required')
            return project
        return None

    async def _persist_project(self, project, snapshot=None):
        try:
            writer = getattr(self.token_manager, 'set_project', None)
            if writer is not None:
                if snapshot is not None:
                    await writer(project, binding=snapshot['binding'])
                    snapshot['project_id'] = project
                else:
                    await writer(project)
        except OAuthError as error:
            raise ProviderError(str(error), code=error.code) from None

    async def _existing_project(self, client: httpx.AsyncClient, token: str, *, snapshot=None) -> str:
        project = await self._cached_project(snapshot)
        if project is None:
            project = _project_id(await self._post(client, PROJECT_URL, token, {'metadata': PROJECT_METADATA}, snapshot=snapshot))
            if project is None:
                raise ProviderError('Google did not return an existing Code Assist project. Run the explicit connection setup action; generation never enrolls a tier automatically.', code='project_required')
            await self._persist_project(project, snapshot)
        return project

    async def setup_project(self) -> dict:
        """Explicitly enroll only one returned default free/standard tier."""
        async def setup(client, token, snapshot):
            project = await self._cached_project(snapshot)
            source = 'existing'
            if project is None:
                loaded = await self._post(client, PROJECT_URL, token, {'metadata': PROJECT_METADATA}, snapshot=snapshot)
                project = _project_id(loaded)
                if project is None:
                    tiers = loaded.get('allowedTiers')
                    if not isinstance(tiers, list) or len(tiers) > 100 or any(not isinstance(t, dict) for t in tiers):
                        raise ProviderError('Google returned no valid default tier for explicit setup.', code='project_required')
                    defaults = [tier for tier in tiers if tier.get('isDefault') is True]
                    if len(defaults) != 1 or defaults[0].get('id') not in {'free-tier', 'standard-tier'}:
                        raise ProviderError('Explicit setup requires one returned default free or standard tier. No other tier was enrolled.', code='project_required')
                    body = {'tier_id': defaults[0]['id'], 'metadata': ONBOARD_METADATA}
                    for attempt in range(SETUP_ATTEMPTS):
                        operation = await self._post(client, ONBOARD_URL, token, body, snapshot=snapshot)
                        if operation.get('done') is True:
                            response = operation.get('response')
                            project = _project_id(response) if isinstance(response, dict) else None
                            if project is None:
                                raise ProviderError('Google completed setup without a valid project identifier.', code='project_required')
                            source = 'onboarding'
                            break
                        if operation.get('done') not in (None, False):
                            raise ProviderError('Google returned an invalid setup operation.', code='provider_error')
                        if attempt + 1 < SETUP_ATTEMPTS:
                            await asyncio.sleep(SETUP_POLL_SECONDS)
                    else:
                        raise ProviderError('Google connection setup did not complete within its bounded polling budget.', code='timeout')
                await self._persist_project(project, snapshot)
            return {'configured': True, 'project_source': source, 'network_requests': True,
                    'inference_requests': 0, 'billing_api_called': False,
                    'entitlement': 'unverified', 'ready': False}
        return await self._authorized(setup)

    async def available_models(self) -> dict:
        """Explicit catalog request, with no prompt, quota or account output."""
        from .catalog import parse_route
        async def catalog(client, token, snapshot):
            project = await self._existing_project(client, token, snapshot=snapshot)
            payload = await self._post(client, MODELS_URL, token, {'project': project}, snapshot=snapshot)
            models = payload.get('models')
            if not isinstance(models, dict) or len(models) > 4096:
                raise ProviderError('Google returned an invalid model catalog.', code='provider_error')
            allowed = []
            for name, metadata in models.items():
                try:
                    parse_route('antigravity-oauth/' + name)
                except ValueError:
                    continue
                if isinstance(metadata, dict):
                    allowed.append(name)
            return {'models': sorted(allowed)[:100], 'catalog_access': 'available',
                    'auth_mode': 'crew-oauth', 'network_requests': True,
                    'inference_requests': 0, 'ready': False, 'entitlement': 'unverified'}
        return await self._authorized(catalog)

    async def _generate(self, client: httpx.AsyncClient, token: str, model: str, request: dict, *, snapshot=None) -> dict:
        project = await self._existing_project(client, token, snapshot=snapshot)
        envelope = {'model': model, 'project': project, 'request': request,
                    'userAgent': 'antigravity', 'requestType': 'agent',
                    'requestId': 'agent-' + uuid.uuid4().hex}
        payload = await self._post(client, INFERENCE_URL, token, envelope, snapshot=snapshot)
        result = payload.get('response')
        if not isinstance(result, dict):
            raise _diagnose(ProviderError('Google returned no generation response envelope.', code='provider_error'), 'envelope', 'invalid_envelope', http_status=200)
        return result
