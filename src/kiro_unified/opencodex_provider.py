"""Loopback Responses transport. Crew alone executes returned tool decisions.

Explicit model selection here does not override OpenCodex's own routing/account
policy. Configure that policy in OpenCodex before claiming a pinned upstream.
"""
from __future__ import annotations

import asyncio
import json
from pathlib import Path

import httpx

from .opencodex_config import load_connection, model_id, fetch_models, catalog_model_id
from .providers import (Provider, ProviderError, Action, API_TIMEOUT, MAX_OUTPUT_BYTES,
                        _messages, _content, _tools, _native_action, parse_action,
                        _actual_usage, _provider_http_error, _effort)


class OpenCodexProvider(Provider):
    def __init__(self, home: Path | None = None, *, client: httpx.AsyncClient | None = None):
        self.home, self.client = home, client
        self.latest_usage = None

    def _config(self):
        try:
            return load_connection(self.home)
        except ValueError:
            raise ProviderError('Configure the Crew-owned local OpenCodex connection first.', code='setup_required') from None

    async def available_models(self):
        try:
            return await fetch_models(self.home, client=self.client)
        except ValueError as error:
            raise ProviderError('OpenCodex model discovery failed; check its local connection.', code=getattr(error, 'code', 'provider_error')) from None

    async def _request(self, client, config, method, path, body=None):
        headers = {'Accept': 'application/json', 'User-Agent': 'Crew-Unified'}
        if config.get('api_key'):
            # Unlike Bearer, this dedicated header cannot become an upstream token.
            headers['X-OpenCodex-API-Key'] = config['api_key']
        try:
            async with client.stream(method, config['base_url'] + path, headers=headers,
                                     json=body, timeout=API_TIMEOUT, follow_redirects=False) as response:
                data = bytearray()
                async for chunk in response.aiter_bytes():
                    if len(data) + len(chunk) > MAX_OUTPUT_BYTES:
                        raise ProviderError('OpenCodex response exceeds the size limit.', code='provider_error')
                    data.extend(chunk)
                bounded = httpx.Response(response.status_code, content=bytes(data))
                if response.status_code != 200:
                    self._special_error(bounded)
                    raise _provider_http_error(bounded, 'opencodex')
                result = json.loads(data)
                if not isinstance(result, dict):
                    raise ValueError
                if result.get('error'):
                    self._special_error(bounded)
                    raise _provider_http_error(bounded, 'opencodex')
                return result
        except httpx.TimeoutException:
            raise ProviderError('The local OpenCodex request timed out; its completion is unknown. No automatic retry was made.', code='timeout') from None
        except httpx.HTTPError:
            raise ProviderError('The local OpenCodex connection failed; its completion is unknown. No automatic retry was made.', code='network_error') from None
        except (ValueError, UnicodeError, TypeError):
            raise ProviderError('OpenCodex returned an invalid response.', code='provider_error') from None

    @staticmethod
    def _special_error(response):
        # Only machine codes, never provider messages or embedded upstream bodies.
        try:
            error = response.json().get('error')
            code = error.get('code') if isinstance(error, dict) else None
        except (ValueError, AttributeError):
            return
        if code in ('context_length_exceeded', 'context_window_exceeded'):
            raise ProviderError('OpenCodex reported a full context window; compact the Crew session before trying again.', code='context_limit')
        if code == 'account_disabled':
            raise ProviderError('OpenCodex reported that the selected upstream account is disabled.', code='account_disabled')

    async def generate(self, messages: list[dict], tools: list[dict], *, model: str, cwd: str, effort: str = '') -> Action:
        self.latest_usage = None
        try:
            model = model_id(model)
        except ValueError:
            raise ProviderError('Choose an explicit OpenCodex model ID.', code='model_unavailable') from None
        effort = _effort(effort)
        history, declarations = _messages(messages), _tools(tools)
        config = self._config()
        body = {'model': model, 'input': [{'role': m['role'], 'content': _content(m, 'openai')} for m in history],
                'tools': [{'type': 'function', 'name': f'tool_{i}', 'description': t['description'], 'parameters': t['schema']}
                          for i, t in enumerate(declarations)],
                'tool_choice': 'auto' if declarations else 'none', 'parallel_tool_calls': False,
                'stream': False, 'store': False}

        async def run(client):
            if effort:
                catalog = await self._request(client, config, 'GET', '/models')
                rows = catalog.get('data')
                rows = rows if isinstance(rows, list) else []
                matches = [row for row in rows if catalog_model_id(row) == model]
                row = matches[0] if len(matches) == 1 else {}
                ladder = row.get('reasoning_efforts')
                if row.get('supports_reasoning_effort') is not True or not isinstance(ladder, list) or not any(
                    isinstance(level, dict) and level.get('value') == effort for level in ladder
                ):
                    raise ProviderError('OpenCodex does not advertise the requested model reasoning effort; no inference was sent.', code='cli_incompatible')
                body['reasoning'] = {'effort': effort}
            if self._config() != config:
                raise ProviderError('The OpenCodex connection changed; submit a new request.', code='setup_required')
            result = await self._request(client, config, 'POST', '/responses', body)
            if self._config() != config:
                raise ProviderError('The OpenCodex connection changed during the request; its result was withheld.', code='setup_required')
            return result

        try:
            async with asyncio.timeout(API_TIMEOUT):
                if self.client is not None:
                    result = await run(self.client)
                else:
                    async with httpx.AsyncClient(trust_env=False, follow_redirects=False) as client:
                        result = await run(client)
        except TimeoutError:
            raise ProviderError('The OpenCodex request exceeded its deadline; completion is unknown. No automatic retry was made.', code='timeout') from None
        # OCX synthesizes all-zero usage when the upstream supplied none.
        usage = _actual_usage(result, 'opencodex')
        self.latest_usage = usage if usage and any(usage.values()) else None
        if result.get('status') != 'completed':
            raise ProviderError('OpenCodex did not return a completed response.', code='provider_error')
        output = result.get('output')
        if not isinstance(output, list) or any(not isinstance(item, dict) for item in output):
            raise ProviderError('OpenCodex returned an invalid decision.', code='provider_error')
        calls, text = [], []
        for item in output:
            kind = item.get('type')
            if kind == 'function_call':
                calls.append(item)
            elif kind == 'message':
                parts = item.get('content')
                if item.get('role') != 'assistant' or not isinstance(parts, list) or any(
                    not isinstance(part, dict) or part.get('type') != 'output_text' or not isinstance(part.get('text'), str) for part in parts
                ):
                    raise ProviderError('OpenCodex returned an invalid assistant message.', code='provider_error')
                text.extend(part['text'] for part in parts)
            elif kind != 'reasoning':
                raise ProviderError('OpenCodex returned a hosted or unsupported tool action; Crew refused it.', code='provider_error')
        if len(calls) > 1:
            raise ProviderError('OpenCodex returned multiple tool decisions; none were executed.', code='provider_error')
        if calls:
            if not isinstance(calls[0].get('name'), str):
                raise ProviderError('OpenCodex returned an invalid function name.', code='provider_error')
            return _native_action(calls[0].get('name'), calls[0].get('arguments'), '\n'.join(text), tools)
        return parse_action({'text': '\n'.join(text), 'tool': None, 'arguments': {}}, tools)
