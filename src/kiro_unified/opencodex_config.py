"""Explicit loopback OpenCodex connection; upstream accounts remain untouched."""
from __future__ import annotations

import json
import os
from pathlib import Path
import re
from urllib.parse import urlsplit

import httpx

from .private_storage import private_directory, read_private, write_private

MAX_CONFIG_BYTES = 32768
MAX_RESPONSE_BYTES = 2 * 1024 * 1024
_MODEL = re.compile(r'[A-Za-z0-9][A-Za-z0-9._-]*(?:/[A-Za-z0-9][A-Za-z0-9._-]*){1,7}\Z')


class OpenCodexConfigError(ValueError):
    def __init__(self, message: str, *, code: str = 'setup_required'):
        super().__init__(message)
        self.code = code


def model_id(value: str) -> str:
    if not isinstance(value, str) or len(value) > 180 or value.rsplit('/', 1)[-1].casefold() == 'auto' or not _MODEL.fullmatch(value) or value.split('/', 1)[0].casefold() in {'combo', 'policy'}:
        raise ValueError('Choose an explicit qualified OpenCodex provider/model ID; aliases, auto and control characters are not supported.')
    return value


def catalog_model_id(row: dict) -> str | None:
    """Project the OCX OpenAI listing onto explicit upstream identities only.

    serve-options.ts emits native OpenAI rows bare/owned_by=openai and routed
    rows qualified; alias promotion can retain the qualified native_id. Virtual
    combos deliberately also claim owned_by=openai, so owner alone is not enough.
    """
    if not isinstance(row, dict) or row.get('is_combo') or row.get('is_policy'):
        return None
    owner = row.get('owned_by')
    if owner is not None and (not isinstance(owner, str) or owner.casefold() in {'opencodex', 'combo', 'policy'}):
        return None
    candidate = row.get('native_id', row.get('id'))
    try:
        return model_id(candidate)
    except ValueError:
        pass
    # A malformed native identity must never fall back to a display alias.
    if 'native_id' in row or row.get('alias_of') or owner != 'openai' or not isinstance(candidate, str) or '/' in candidate:
        return None
    try:
        return model_id('openai/' + candidate)
    except ValueError:
        return None


def base_url(value: str) -> str:
    try:
        if not isinstance(value, str) or len(value) > 256 or any(ord(c) <= 32 or ord(c) == 127 for c in value):
            raise ValueError
        parsed = urlsplit(value)
        if parsed.scheme != 'http' or parsed.username is not None or parsed.password is not None or parsed.query or parsed.fragment or '?' in value or '#' in value:
            raise ValueError
        host = parsed.hostname
        if host not in {'127.0.0.1', 'localhost', '::1'} or parsed.port is None or not 1 <= parsed.port <= 65535 or parsed.path not in {'/v1', '/v1/'}:
            raise ValueError
        # No resolver or environment proxy can turn localhost into a remote host.
        authority = '[::1]' if host == '::1' else '127.0.0.1'
        return f'http://{authority}:{parsed.port}/v1'
    except (TypeError, ValueError):
        raise OpenCodexConfigError('Use an explicit loopback OpenCodex URL: http://127.0.0.1:PORT/v1 or http://[::1]:PORT/v1.') from None


def connection_path(home: Path | None = None) -> Path:
    home = Path(home) if home is not None else Path(os.environ.get('KIROCREW_HOME', str(Path.home() / '.kiro/crew')))
    if not home.is_absolute():
        raise OpenCodexConfigError('The Crew home must be an absolute directory.')
    return home / 'auth-store-staging/crew-unified-opencodex/connection.json'


def _validate(value: dict) -> dict:
    if not isinstance(value, dict) or set(value) - {'schema', 'base_url', 'api_key'} or type(value.get('schema')) is not int or value.get('schema') != 1:
        raise OpenCodexConfigError('The private OpenCodex connection configuration is invalid.')
    cleaned = {'schema': 1, 'base_url': base_url(value.get('base_url'))}
    if 'api_key' in value:
        key = value['api_key']
        if not isinstance(key, str) or len(key) > 4096 or any(ord(c) < 33 or ord(c) == 127 for c in key):
            raise OpenCodexConfigError('The local proxy API key is invalid; provide a single bounded token.')
        if key:
            cleaned['api_key'] = key
    return cleaned


def load_connection(home: Path | None = None) -> dict:
    """Provider-only secret read; no implicit discovery, login or file creation."""
    try:
        path = connection_path(home)
        value = json.loads(read_private(path, max_bytes=MAX_CONFIG_BYTES))
        private_directory(path.parent)  # Existing directory only, verified after read.
        return _validate(value)
    except (OSError, ValueError, TypeError):
        raise OpenCodexConfigError('Configure the Crew-owned OpenCodex loopback connection with cru opencodex configure.') from None


def connection_status(home: Path | None = None) -> dict:
    try:
        value = load_connection(home)
    except OpenCodexConfigError:
        return {'configured': False, 'code': 'setup_required', 'network_requests': False,
                'inference_requests': 0, 'credential_store': 'crew-owned-proxy-only',
                'upstream_auth': 'managed-by-opencodex'}
    return {'configured': True, 'code': 'configured', 'base_url': value['base_url'],
            'api_key_present': bool(value.get('api_key')), 'network_requests': False,
            'inference_requests': 0, 'credential_store': 'crew-owned-proxy-only',
            'upstream_auth': 'managed-by-opencodex', 'live_status': 'unverified'}


def configure_connection(url: str, *, api_key: str | None = None, home: Path | None = None,
                         replace: bool = False) -> dict:
    path = connection_path(home)
    value = {'schema': 1, 'base_url': base_url(url)}
    if api_key is not None:
        value['api_key'] = api_key
    value = _validate(value)
    if path.exists() or path.is_symlink():
        existing = load_connection(home)  # Never overwrite an unsafe existing store.
        if api_key is None and existing['base_url'] == value['base_url'] and existing.get('api_key'):
            value['api_key'] = existing['api_key']
        if value != existing and not replace:
            raise OpenCodexConfigError('An OpenCodex connection already exists. Use --replace to change it.')
        if value == existing:
            return connection_status(home)
    private_directory(path.parent)
    write_private(path, json.dumps(value, ensure_ascii=True, allow_nan=False).encode(), max_bytes=MAX_CONFIG_BYTES)
    return connection_status(home)


async def fetch_models(home: Path | None = None, *, client: httpx.AsyncClient | None = None) -> dict:
    """Explicit bounded models request only; no authentication/account discovery."""
    config = load_connection(home)
    headers = {'Accept': 'application/json', 'User-Agent': 'Crew-Unified'}
    if config.get('api_key'):
        headers['X-OpenCodex-API-Key'] = config['api_key']
    async def fetch(transport):
        try:
            async with transport.stream('GET', config['base_url'] + '/models', headers=headers,
                                        timeout=15, follow_redirects=False) as response:
                if response.status_code != 200:
                    code = 'auth_required' if response.status_code in {401, 403} else 'network_error' if response.status_code >= 500 else 'provider_error'
                    raise OpenCodexConfigError('OpenCodex model discovery failed. Check the local proxy connection and its own dashboard.', code=code)
                data = bytearray()
                async for chunk in response.aiter_bytes():
                    if len(data) + len(chunk) > MAX_RESPONSE_BYTES:
                        raise OpenCodexConfigError('The OpenCodex model catalog exceeds its size limit.', code='provider_error')
                    data.extend(chunk)
                payload = json.loads(data)
                entries = payload.get('data') if isinstance(payload, dict) else None
                if not isinstance(entries, list) or len(entries) > 10000:
                    raise ValueError
                safe = set()
                for entry in entries:
                    if not isinstance(entry, dict):
                        continue
                    identifier = catalog_model_id(entry)
                    if identifier is not None:
                        safe.add(identifier)
                return {'models': sorted(safe), 'catalog_access': 'available', 'network_requests': True,
                        'inference_requests': 0, 'upstream_auth': 'managed-by-opencodex'}
        except OpenCodexConfigError:
            raise
        except httpx.HTTPError:
            raise OpenCodexConfigError('Crew could not reach the configured local OpenCodex model catalog.', code='network_error') from None
        except (ValueError, UnicodeError, TypeError):
            raise OpenCodexConfigError('OpenCodex returned an invalid model catalog.', code='provider_error') from None
    if client is not None:
        return await fetch(client)
    async with httpx.AsyncClient(trust_env=False) as transport:
        return await fetch(transport)
