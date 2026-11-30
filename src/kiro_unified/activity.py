"""Bounded, private request metadata. Never persist prompts, output or credentials."""
from __future__ import annotations

from contextlib import contextmanager
from datetime import datetime, timezone
import json
import os
from pathlib import Path
import re
import threading
import time
import uuid

from .private_storage import private_directory, read_private, write_private, create_private

MAX_RECORDS = 200
MAX_BYTES = 262144
ROUTES = {'codex-login', 'claude-login', 'gemini-login', 'openai-api', 'anthropic-api', 'gemini-api', 'antigravity-oauth'}
# Diagnostic receipts do not register a selectable/inference-enabled connection.
ROUTES.add('antigravity-login')
MESSAGES = {
    'ok': 'The model returned a valid response. Tools and Crew session behavior are not checked by this test.',
    'auth_required': 'Sign in with the official CLI or configure a valid API credential, then test again.',
    'account_disabled': 'Service access is disabled for this account. Use the provider\'s official support or appeal process before retrying.',
    'organization_denied': 'Your organization does not allow this model connection. Check account policy or select an authorized connection.',
    'context_limit': 'The conversation exceeds the model context limit. Compact the Crew session before retrying.',
    'quota_exceeded': 'The provider refused the request because of quota or a rate limit. Check your account limits and retry later.',
    'model_unavailable': 'The selected model is unavailable to this account. Check the exact model ID and entitlement.',
    'cli_incompatible': 'The installed CLI does not provide the required inference-only contract. Update or prepare the documented adapter.',
    'network_error': 'The provider could not be reached. Check connectivity and the provider service, then retry.',
    'timeout': 'The bounded connection test timed out. Check the provider or retry later.',
    'setup_required': 'The required provider CLI, credential or patched Crew environment is not configured.',
    'project_required': 'This account has no configured project for this connection. Set an existing authorized project explicitly; no project is created automatically.',
    'invalid_response': 'The model did not return a valid common-runtime response. Verify model compatibility.',
    'provider_error': 'The provider request failed. Check sign-in, account access and model compatibility.',
}


def classify_error(error: BaseException) -> str:
    """Inspect an error in memory but return only a fixed product-owned code."""
    import asyncio
    code = getattr(error, 'code', None)
    if isinstance(code, str) and code in MESSAGES and code != 'ok':
        return code
    if isinstance(error, (TimeoutError, asyncio.TimeoutError)):
        return 'timeout'
    value = str(error).lower()
    if 'service has been disabled in this account' in value:
        return 'account_disabled'
    if 'timed out' in value or 'timeout' in value:
        return 'timeout'
    if 'oauth_not_allowed_for_organization' in value or 'organization' in value and ('denied' in value or 'not allow' in value):
        return 'organization_denied'
    if re.search(r'\b429\b', value) or any(text in value for text in ('quota exceeded', 'quota exhausted', 'insufficient_quota', 'resource_exhausted', 'rate limit')):
        return 'quota_exceeded'
    if re.search(r'\b401\b', value) or any(text in value for text in ('not signed', 'not logged in', 'sign-in was not found', 'sign in', 'api key', 'api_key', 'unauthenticated')):
        return 'auth_required'
    if re.search(r'\b403\b', value):
        return 'organization_denied'
    if re.search(r'\b404\b', value) or 'model not found' in value or 'model_not_found' in value:
        return 'model_unavailable'
    if any(text in value for text in ('cli version', 'inference-only contract', 'verified inference-only', 'required option', 'empty tools registry')):
        return 'cli_incompatible'
    if any(text in value for text in ('valid json', 'invalid json', 'json action', 'unsupported tool', 'response shape', 'schema')):
        return 'invalid_response'
    if isinstance(error, (ConnectionError, OSError)) or any(text in value for text in ('network', 'could not reach', 'dns', 'unreachable')):
        return 'network_error'
    if any(text in value for text in ('not configured', 'could not be started', 'install ', 'crew bridge', 'crew environment', 'not found')):
        return 'setup_required'
    return 'provider_error'


def safe_model(value) -> str:
    if not isinstance(value, str) or not re.fullmatch(r'[A-Za-z0-9][A-Za-z0-9._:/@+\-]{0,199}', value) or value.startswith(('sk-', 'Bearer')):
        return '[invalid-model]'
    return value


def usage_values(value) -> dict | None:
    if not isinstance(value, dict):
        return None
    result = {key: item if type(item) is int and 0 <= item <= 10**12 else None
              for key, item in ((key, value.get(key)) for key in ('input_tokens', 'output_tokens', 'total_tokens'))}
    if value.get('total_tokens_derived') is True and result['input_tokens'] is not None and result['output_tokens'] is not None and result['total_tokens'] == result['input_tokens'] + result['output_tokens']:
        result['total_tokens_derived'] = True
    if result['total_tokens'] is None and result['input_tokens'] is not None and result['output_tokens'] is not None:
        result['total_tokens'] = result['input_tokens'] + result['output_tokens']
        result['total_tokens_derived'] = True
    return result if any(item is not None for item in result.values()) else None


def result_record(route: str, model: str, *, code: str, latency_ms: int | None, usage=None,
                  identifier: str | None = None, kind: str = 'inference', auth_binding: str | None = None) -> dict:
    if route not in ROUTES or code not in MESSAGES or kind not in {'inference', 'connection_test'}:
        raise ValueError('Invalid activity metadata.')
    if identifier is not None and (not isinstance(identifier, str) or not re.fullmatch(r'[A-Za-z0-9-]{1,64}', identifier)):
        raise ValueError('Invalid connection identifier.')
    if auth_binding is not None and (not isinstance(auth_binding, str) or not re.fullmatch(r'[a-f0-9]{64}', auth_binding)):
        raise ValueError('Invalid authentication generation.')
    return {'record_id': str(uuid.uuid4()), 'id': identifier, 'kind': kind, 'route': route,
            'model': safe_model(model), 'status': 'success' if code == 'ok' else 'error',
            'code': code, 'message': MESSAGES[code], 'latency_ms': None if latency_ms is None else max(0, min(int(latency_ms), 86400000)),
            'usage': usage_values(usage), 'auth_binding': auth_binding, 'checked_at': datetime.now(timezone.utc).isoformat()}


class ActivityStore:
    def __init__(self, home: Path):
        self.directory = private_directory(home / 'auth-store-staging' / 'crew-unified-dashboard')
        self.path = self.directory / 'activity.json'
        self.lock_path = self.directory / 'activity.lock'
        self.lock = threading.RLock()

    @contextmanager
    def _locked(self):
        with self.lock:
            try:
                create_private(self.lock_path, b'\0')
            except FileExistsError:
                read_private(self.lock_path, max_bytes=1)
            if os.name == 'nt':
                from ._windows_private import open_private
                fd = open_private(self.lock_path, create=False)
            else:
                fd = os.open(self.lock_path, os.O_RDONLY | os.O_NOFOLLOW)
            try:
                if os.name == 'nt':
                    import msvcrt
                    deadline = time.monotonic() + 5
                    while True:
                        try:
                            msvcrt.locking(fd, msvcrt.LK_NBLCK, 1)
                            break
                        except OSError:
                            if time.monotonic() >= deadline:
                                raise ValueError('Activity storage is busy.') from None
                            time.sleep(0.025)
                else:
                    import fcntl
                    deadline = time.monotonic() + 5
                    while True:
                        try:
                            fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
                            break
                        except BlockingIOError:
                            if time.monotonic() >= deadline:
                                raise ValueError('Activity storage is busy.') from None
                            time.sleep(0.025)
                yield
            finally:
                os.close(fd)

    def _read(self) -> list[dict]:
        try:
            records = json.loads(read_private(self.path, max_bytes=MAX_BYTES))
        except FileNotFoundError:
            return []
        if not isinstance(records, list) or len(records) > MAX_RECORDS:
            raise ValueError('Activity metadata is invalid.')
        # Reconstruct from an allowlist; never return arbitrary persisted fields.
        clean = []
        for value in records:
            if not isinstance(value, dict):
                raise ValueError('Activity metadata is invalid.')
            normalized = result_record(value.get('route'), value.get('model'), code=value.get('code'),
                                       latency_ms=value.get('latency_ms', 0), usage=value.get('usage'),
                                       identifier=value.get('id'), kind=value.get('kind', 'inference'), auth_binding=value.get('auth_binding'))
            stamp = value.get('checked_at')
            try:
                datetime.fromisoformat(stamp)
                uuid.UUID(value.get('record_id'))
            except (ValueError, TypeError, AttributeError):
                raise ValueError('Activity metadata is invalid.') from None
            normalized.update(checked_at=stamp, record_id=value['record_id'])
            clean.append(normalized)
        return clean

    def append(self, record: dict) -> None:
        # Normalize everything through the public allowlist, including caller data.
        clean = result_record(record.get('route'), record.get('model'), code=record.get('code'),
                              latency_ms=record.get('latency_ms', 0), usage=record.get('usage'),
                              identifier=record.get('id'), kind=record.get('kind', 'inference'), auth_binding=record.get('auth_binding'))
        with self._locked():
            records = [clean, *self._read()][:MAX_RECORDS]
            raw = json.dumps(records, ensure_ascii=True, allow_nan=False).encode()
            while len(raw) > MAX_BYTES and records:
                records.pop()
                raw = json.dumps(records, ensure_ascii=True, allow_nan=False).encode()
            write_private(self.path, raw, max_bytes=MAX_BYTES)

    def snapshot(self) -> dict:
        with self._locked():
            records = self._read()
        known = [r['usage'] for r in records if r['usage'] is not None]
        totals = {key: sum(u[key] for u in known if u[key] is not None) if any(u[key] is not None for u in known) else None
                  for key in ('input_tokens', 'output_tokens', 'total_tokens')}
        return {'records': records, 'summary': {'requests': len(records),
                'successes': sum(r['status'] == 'success' for r in records),
                'failures': sum(r['status'] == 'error' for r in records),
                'usage_known_requests': len(known), **totals}}


class ObservedProvider:
    def __init__(self, provider, route: str, home: Path | None = None):
        self.provider, self.route, self.home = provider, route, home
        self.record_kind = 'inference'
        self.connection_id = None
        self.activity_saved = None
        self.record_activity = True

    def __getattr__(self, name):
        return getattr(self.provider, name)

    def __setattr__(self, name, value):
        own = {'provider', 'route', 'home', 'record_kind', 'connection_id', 'activity_saved', 'record_activity'}
        provider = self.__dict__.get('provider')
        if name not in own and provider is not None and hasattr(provider, name):
            setattr(provider, name, value)
        else:
            object.__setattr__(self, name, value)

    @property
    def latest_usage(self):
        return getattr(self.provider, 'latest_usage', None)

    async def generate(self, messages, tools, *, model, cwd, effort=''):
        started, code = time.monotonic(), 'ok'
        try:
            return await self.provider.generate(messages, tools, model=model, cwd=cwd, effort=effort)
        except BaseException as error:
            code = classify_error(error)
            raise
        finally:
            if self.record_activity and os.environ.get('CREW_UNIFIED_ACTIVITY', '1') != '0':
                try:
                    home = self.home or Path(os.environ.get('KIROCREW_HOME', str(Path.home() / '.kiro/crew')))
                    ActivityStore(home).append(result_record(self.route, model, code=code,
                        latency_ms=round((time.monotonic() - started) * 1000), usage=self.latest_usage,
                        identifier=self.connection_id, kind=self.record_kind))
                    self.activity_saved = True
                except (OSError, ValueError, TypeError):
                    # Local instrumentation must never retry or reroute inference.
                    self.activity_saved = False


def observe_provider(provider, route: str, home: Path | None = None):
    return provider if isinstance(provider, ObservedProvider) else ObservedProvider(provider, route, home)
