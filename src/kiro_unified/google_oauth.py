"""Crew-owned Google desktop OAuth with an explicit public compatibility preset.

The preset is public installed-app metadata, not user credentials or Google
approval. Credentials always remain separate from OpenCodex and the IDE.

Only explicit ``login`` opens a browser. Token retrieval can refresh this store's
own expired token; status is local and never validates account entitlement.
"""
from __future__ import annotations

import asyncio
from contextlib import asynccontextmanager
from dataclasses import dataclass, field
import base64
import hashlib
import hmac
import json
import os
from pathlib import Path
import re
import secrets
import stat
import time
from urllib.parse import parse_qs, urlencode, urlsplit
import uuid
import webbrowser

import httpx

from .private_storage import private_directory, read_private, write_private, create_private

AUTHORIZATION_ENDPOINT = 'https://accounts.google.com/o/oauth2/v2/auth'
TOKEN_ENDPOINT = 'https://oauth2.googleapis.com/token'
USERINFO_ENDPOINT = 'https://openidconnect.googleapis.com/v1/userinfo'
DEFAULT_SCOPES = ('https://www.googleapis.com/auth/cloud-platform',
                  'https://www.googleapis.com/auth/userinfo.email',
                  'https://www.googleapis.com/auth/userinfo.profile',
                  'https://www.googleapis.com/auth/cclog',
                  'https://www.googleapis.com/auth/experimentsandconfigs', 'openid')
# Public installed-app registration metadata reproduced from MIT OpenCodex
# 5c350d013261e84fd1b2d965c5b08976a8b7da24/src/oauth/google-antigravity.ts.
# These identify the Google app; they are not a user's password or OAuth tokens.
COMPATIBILITY_CLIENT_ID = '1071006060591-tmhssin2h21lcre235vtolojh4g403ep.apps.googleusercontent.com'
COMPATIBILITY_CLIENT_SECRET = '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'
COMPATIBILITY_SOURCE = 'opencodex-compatibility-preset'
MAX_BYTES = 65536
CALLBACK_PATH = '/oauth/callback'


class OAuthError(ValueError):
    """Fixed codes only: provider response bodies and tokens never enter errors."""
    def __init__(self, code: str, *, diagnostics: dict | None = None):
        self.code = code
        self.diagnostics = diagnostics
        super().__init__({'setup_required': 'Check the Google OAuth registration and local callback port.',
                          'auth_required': 'Sign in to the Crew-owned Google OAuth connection.',
                          'auth_cancelled': 'Google OAuth sign-in was cancelled.',
                          'timeout': 'Google OAuth sign-in or credential lock timed out.',
                          'invalid_response': 'Google OAuth returned an invalid response.',
                          'network_error': 'Google OAuth could not be reached.',
                          'unsafe_storage': 'Google OAuth storage must be private and owner controlled.'}.get(code, 'Google OAuth failed.'))


@dataclass(frozen=True)
class OAuthConfig:
    client_id: str = ''
    scopes: tuple[str, ...] = DEFAULT_SCOPES
    client_secret: str | None = field(default=None, repr=False)
    registration_source: str = 'custom-client'

    def __post_init__(self):
        if self.registration_source not in {'custom-client', 'environment', COMPATIBILITY_SOURCE}:
            raise OAuthError('setup_required')
        if self.registration_source == COMPATIBILITY_SOURCE and (self.client_id != COMPATIBILITY_CLIENT_ID
                or self.client_secret != COMPATIBILITY_CLIENT_SECRET or self.scopes != DEFAULT_SCOPES):
            raise OAuthError('setup_required')
        if (not isinstance(self.client_id, str) or len(self.client_id) > 256
                or self.client_id and not re.fullmatch(r'[A-Za-z0-9._-]+', self.client_id)):
            raise OAuthError('setup_required')
        if (not isinstance(self.scopes, tuple) or not self.scopes or len(self.scopes) > 20
                or any(not isinstance(s, str) or len(s) > 256 or not re.fullmatch(r'[A-Za-z0-9:/._-]+', s) for s in self.scopes)):
            raise OAuthError('setup_required')
        if self.client_secret is not None and (not isinstance(self.client_secret, str)
                or len(self.client_secret) > 4096 or any(ord(c) < 33 for c in self.client_secret)):
            raise OAuthError('setup_required')

    @classmethod
    def from_desktop_json(cls, value: dict) -> OAuthConfig:
        if not isinstance(value, dict) or not isinstance(value.get('installed'), dict):
            raise OAuthError('setup_required')
        entry = value['installed']
        if (entry.get('auth_uri', AUTHORIZATION_ENDPOINT) not in (AUTHORIZATION_ENDPOINT, 'https://accounts.google.com/o/oauth2/auth')
                or entry.get('token_uri', TOKEN_ENDPOINT) != TOKEN_ENDPOINT):
            raise OAuthError('setup_required')
        return cls(client_id=entry.get('client_id', ''), client_secret=entry.get('client_secret') or None)

    @classmethod
    def compatibility(cls) -> OAuthConfig:
        return cls(client_id=COMPATIBILITY_CLIENT_ID, client_secret=COMPATIBILITY_CLIENT_SECRET,
                   registration_source=COMPATIBILITY_SOURCE)

    @classmethod
    def from_env(cls) -> OAuthConfig:
        client_id = os.environ.get('CREW_UNIFIED_GOOGLE_CLIENT_ID', '')
        secret = os.environ.get('CREW_UNIFIED_GOOGLE_CLIENT_SECRET') or None
        if not client_id and not secret:
            return cls.compatibility()
        if not client_id:
            raise OAuthError('setup_required')
        return cls(client_id=client_id, client_secret=secret, registration_source='environment')


def _valid_token(value) -> bool:
    return isinstance(value, str) and 0 < len(value) <= 16384 and all(33 <= ord(c) <= 126 for c in value)


class GoogleOAuthManager:
    def __init__(self, home: Path | None = None, config: OAuthConfig | None = None, *, client: httpx.AsyncClient | None = None, http_transport=None):
        self.home = Path(home or os.environ.get('KIROCREW_HOME') or Path.home() / '.kiro/crew').absolute()
        self.directory = self.home / 'auth-store-staging/crew-unified-google'
        self.path = self.directory / 'credentials.json'
        self.lock_path = self.directory / 'credentials.lock'
        self.config_path = self.directory / 'client.json'
        if config is None:
            try:
                saved = json.loads(read_private(self.config_path, max_bytes=MAX_BYTES))
                config = OAuthConfig(client_id=saved['client_id'], scopes=tuple(saved['scopes']), client_secret=saved.get('client_secret'), registration_source=saved.get('registration_source', 'custom-client'))
            except FileNotFoundError:
                config = OAuthConfig.from_env()
            except (OSError, ValueError, TypeError, KeyError, UnicodeError):
                raise OAuthError('unsafe_storage') from None
        self.config = config
        self._transport = http_transport
        self._client = client
        self.last_login_diagnostics = {'requests': 0, 'accepted': 0, 'rejected': 0, 'reasons': {}}

    def configure(self, config: OAuthConfig) -> dict:
        if not isinstance(config, OAuthConfig) or not config.client_id:
            raise OAuthError('setup_required')
        try:
            private_directory(self.directory)
            write_private(self.config_path, json.dumps({'client_id': config.client_id, 'client_secret': config.client_secret,
                                                        'scopes': list(config.scopes), 'registration_source': config.registration_source, 'revision': uuid.uuid4().hex}).encode(), max_bytes=MAX_BYTES)
        except (OSError, ValueError):
            raise OAuthError('unsafe_storage') from None
        self.config = config
        return self.status()

    @asynccontextmanager
    async def _http_client(self):
        if self._client is not None:
            yield self._client
        else:
            async with httpx.AsyncClient(transport=self._transport, trust_env=False,
                                         follow_redirects=False, timeout=20) as client:
                yield client

    def _require_client(self):
        if not self.config.client_id:
            raise OAuthError('setup_required')

    def _read(self) -> dict | None:
        try:
            registration = json.loads(read_private(self.config_path, max_bytes=MAX_BYTES))
            registered = OAuthConfig(client_id=registration['client_id'], scopes=tuple(registration['scopes']), client_secret=registration.get('client_secret'), registration_source=registration.get('registration_source', 'custom-client'))
            if registered != self.config:
                raise OAuthError('auth_required')
        except FileNotFoundError:
            pass
        except OAuthError:
            raise
        except (OSError, ValueError, TypeError, KeyError, UnicodeError):
            raise OAuthError('unsafe_storage') from None
        try:
            value = json.loads(read_private(self.path, max_bytes=MAX_BYTES))
        except FileNotFoundError:
            return None
        except (OSError, ValueError, UnicodeError):
            raise OAuthError('unsafe_storage') from None
        try:
            if (not isinstance(value, dict) or value.get('schema') != 1
                    or value.get('client_id') != self.config.client_id
                    or not _valid_token(value.get('access_token'))
                    or value.get('refresh_token') is not None and not _valid_token(value['refresh_token'])
                    or type(value.get('expires_at')) not in (int, float)
                    or not 0 < value['expires_at'] < 10**12
                    or value.get('login_revision') is not None and (not isinstance(value['login_revision'], str)
                        or not re.fullmatch(r'[a-f0-9]{32}', value['login_revision']))
                    or not isinstance(value.get('scopes'), list)
                    or not set(self.config.scopes).issubset(value['scopes'])
                    or value.get('account_email') is not None and (not isinstance(value['account_email'], str)
                        or not re.fullmatch(r'[^\s@<>]{1,128}@[^\s@<>]{1,125}', value['account_email']))
                    or value.get('project_id') is not None and (not isinstance(value['project_id'], str)
                        or not re.fullmatch(r'[A-Za-z0-9][A-Za-z0-9:._-]{0,127}', value['project_id']))):
                raise ValueError
        except (TypeError, ValueError):
            raise OAuthError('auth_required') from None
        return value

    def status(self) -> dict:
        result = {'configured': False, 'client_configured': bool(self.config.client_id),
                  'credential_store': 'crew-owned', 'registration_source': self.config.registration_source, 'code': 'setup_required' if not self.config.client_id else 'auth_required',
                  'auth_status': 'not_signed_in', 'authenticated': False, 'account_email': None, 'live_status': 'live_unverified', 'project_id': None, 'entitlement': 'unverified',
                  'policy_status': 'unverified', 'network_requests': False}
        if not self.config.client_id:
            return result
        try:
            value = self._read()
        except OAuthError as error:
            result['code'] = error.code
            return result
        if value:
            expired = value['expires_at'] <= time.time() + 30
            result.update(configured=not expired or bool(value.get('refresh_token')), code='configured',
                          auth_status='expired' if expired else 'stored', authenticated=not expired, project_id=value.get('project_id'), account_email=value.get('account_email'))
            if not result['configured']:
                result['code'] = 'auth_required'
        return result

    @asynccontextmanager
    async def _locked(self):
        fd = None
        deadline = time.monotonic() + 30
        while True:
            fd = None
            try:
                private_directory(self.directory)
                try:
                    create_private(self.lock_path, b'0')
                except FileExistsError:
                    pass
                if os.name == 'nt':
                    from ._windows_private import lock_parents, open_private
                    with lock_parents(self.lock_path):
                        fd = open_private(self.lock_path, create=False)
                else:
                    fd = os.open(self.lock_path, os.O_RDWR | os.O_NOFOLLOW)
                info = os.fstat(fd)
                if (not stat.S_ISREG(info.st_mode) or info.st_nlink != 1
                        or os.name != 'nt' and (info.st_uid != os.getuid() or info.st_mode & 0o077)
                        or info.st_size > 1):
                    raise ValueError
                if info.st_size == 1:
                    break
            except OSError as error:
                if fd is not None:
                    os.close(fd)
                    fd = None
                if os.name != 'nt' or 32 not in (getattr(error, 'winerror', None), error.errno):
                    raise OAuthError('unsafe_storage') from None
            except ValueError:
                if fd is not None:
                    os.close(fd)
                raise OAuthError('unsafe_storage') from None
            if fd is not None:
                os.close(fd)
            # A new lock file is briefly empty, or still has its creator's
            # Windows write handle. Wait without locking its not-yet-ready byte.
            if time.monotonic() >= deadline:
                raise OAuthError('timeout')
            await asyncio.sleep(.05)
        acquired = False
        try:
            while not acquired:
                try:
                    if os.name == 'nt':
                        import msvcrt
                        os.lseek(fd, 0, os.SEEK_SET)
                        msvcrt.locking(fd, msvcrt.LK_NBLCK, 1)
                    else:
                        import fcntl
                        fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
                    acquired = True
                except (BlockingIOError, PermissionError, OSError):
                    if time.monotonic() >= deadline:
                        raise OAuthError('timeout') from None
                    await asyncio.sleep(.05)
            # Read through the locking handle after acquiring the byte range.
            # A second Windows handle cannot read that byte while another
            # manager holds it, even though both handles pass the ACL checks.
            os.lseek(fd, 0, os.SEEK_SET)
            if os.read(fd, 2) != b'0':
                raise OAuthError('unsafe_storage')
            yield
        finally:
            if acquired:
                if os.name == 'nt':
                    import msvcrt
                    os.lseek(fd, 0, os.SEEK_SET)
                    msvcrt.locking(fd, msvcrt.LK_UNLCK, 1)
                else:
                    import fcntl
                    fcntl.flock(fd, fcntl.LOCK_UN)
            os.close(fd)

    def _save(self, value: dict):
        try:
            write_private(self.path, json.dumps(value, allow_nan=False).encode(), max_bytes=MAX_BYTES)
            if os.name != 'nt':
                fd = os.open(self.directory, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW)
                try:
                    os.fsync(fd)
                finally:
                    os.close(fd)
        except (OSError, ValueError, TypeError):
            raise OAuthError('unsafe_storage') from None

    async def _exchange(self, payload: dict) -> dict:
        try:
            async with self._http_client() as client:
                async with client.stream('POST', TOKEN_ENDPOINT, data=payload,
                                         headers={'Accept': 'application/json'}, follow_redirects=False, timeout=20) as response:
                    raw = bytearray()
                    async for block in response.aiter_bytes():
                        raw.extend(block)
                        if len(raw) > MAX_BYTES:
                            raise OAuthError('invalid_response')
                    if response.status_code != 200:
                        raise OAuthError('auth_required')
            value = json.loads(raw)
            if (not isinstance(value, dict) or value.get('token_type', '').lower() != 'bearer'
                    or not _valid_token(value.get('access_token'))
                    or type(value.get('expires_in')) is not int or not 1 <= value['expires_in'] <= 86400
                    or 'refresh_token' in value and not _valid_token(value['refresh_token'])):
                raise ValueError
            if 'scope' in value and (not isinstance(value['scope'], str)
                    or not set(self.config.scopes).issubset(value['scope'].split())):
                raise ValueError
            return value
        except OAuthError:
            raise
        except (httpx.HTTPError, OSError):
            raise OAuthError('network_error') from None
        except (ValueError, TypeError, AttributeError, UnicodeError):
            raise OAuthError('invalid_response') from None

    async def _userinfo(self, access_token: str) -> dict:
        """Only an explicit login reads the verified Google account identity."""
        try:
            async with self._http_client() as client:
                async with client.stream('GET', USERINFO_ENDPOINT,
                        headers={'Accept': 'application/json', 'Authorization': 'Bearer ' + access_token},
                        follow_redirects=False, timeout=20) as response:
                    raw = bytearray()
                    async for block in response.aiter_bytes():
                        raw.extend(block)
                        if len(raw) > MAX_BYTES:
                            raise OAuthError('invalid_response')
                    if response.status_code != 200:
                        raise OAuthError('auth_required')
            value = json.loads(raw)
            if (not isinstance(value, dict) or value.get('email_verified') is not True
                    or not isinstance(value.get('email'), str)
                    or not re.fullmatch(r'[^\s@<>]{1,128}@[^\s@<>]{1,125}', value['email'])
                    or not isinstance(value.get('sub'), str)
                    or not re.fullmatch(r'[A-Za-z0-9._-]{1,256}', value['sub'])):
                raise ValueError
            return {'account_email': value['email'], 'account_sub': value['sub']}
        except OAuthError:
            raise
        except (httpx.HTTPError, OSError):
            raise OAuthError('network_error') from None
        except (ValueError, TypeError, UnicodeError):
            raise OAuthError('invalid_response') from None

    def _payload(self, **values) -> dict:
        result = {'client_id': self.config.client_id, **values}
        if self.config.client_secret:
            result['client_secret'] = self.config.client_secret
        return result

    async def _token_locked(self) -> dict:
        value = self._read()
        if not value:
            raise OAuthError('auth_required')
        if value['expires_at'] <= time.time() + 30:
            if not value.get('refresh_token'):
                raise OAuthError('auth_required')
            refreshed = await self._exchange(self._payload(grant_type='refresh_token', refresh_token=value['refresh_token']))
            self._read()  # A later explicit client registration invalidates this in-flight refresh.
            value.update(access_token=refreshed['access_token'], expires_at=time.time() + refreshed['expires_in'])
            if refreshed.get('refresh_token'):
                value['refresh_token'] = refreshed['refresh_token']
            self._save(value)
        return value

    def _snapshot_binding(self, value: dict) -> str:
        revision = value.get('login_revision')
        if not isinstance(revision, str) or not re.fullmatch(r'[a-f0-9]{32}', revision):
            raise OAuthError('auth_required')
        try:
            registration = json.loads(read_private(self.config_path, max_bytes=MAX_BYTES))
            client_revision = registration.get('revision', '')
        except FileNotFoundError:
            client_revision = ''
        except (OSError, ValueError, TypeError, UnicodeError):
            raise OAuthError('unsafe_storage') from None
        if not isinstance(client_revision, str):
            raise OAuthError('unsafe_storage')
        return hashlib.sha256(('crew-google-snapshot-v1\0' + revision + '\0' + self.config.client_id
                               + '\0' + client_revision).encode()).hexdigest()

    async def credential_snapshot(self) -> dict:
        """Take this account's token and cached project together, never separately."""
        self._require_client()
        async with self._locked():
            value = await self._token_locked()
            if not value.get('login_revision'):
                # Upgrade an existing Crew record once; refresh rotation keeps this
                # generation stable. No upstream account file is ever imported.
                value['login_revision'] = uuid.uuid4().hex
                self._save(value)
            return {'access_token': value['access_token'], 'binding': self._snapshot_binding(value),
                    'project_id': value.get('project_id')}

    def credential_binding(self) -> str | None:
        """Read-only generation for status/test filtering; never refresh or upgrade."""
        value = self._read()
        if not value or not value.get('login_revision'):
            return None
        return self._snapshot_binding(value)

    async def validate_snapshot(self, binding: str) -> None:
        """Reject stale work after an account/client change or local logout."""
        self._require_client()
        async with self._locked():
            value = self._read()
            self._validate_binding(value, binding)

    def _validate_binding(self, value: dict | None, binding: str):
        if (not value or not isinstance(binding, str) or not re.fullmatch(r'[a-f0-9]{64}', binding)
                or not hmac.compare_digest(self._snapshot_binding(value), binding)):
            raise OAuthError('auth_required')

    async def access_token(self) -> str:
        self._require_client()
        async with self._locked():
            return (await self._token_locked())['access_token']

    get_access_token = access_token

    def project_id(self) -> str | None:
        value = self._read()
        return value.get('project_id') if value else None

    async def set_project(self, project_id: str, *, binding: str | None = None):
        if not isinstance(project_id, str) or not re.fullmatch(r'[A-Za-z0-9][A-Za-z0-9:._-]{0,127}', project_id):
            raise OAuthError('invalid_response')
        self._require_client()
        async with self._locked():
            value = self._read()
            if not value:
                raise OAuthError('auth_required')
            if binding is not None:
                self._validate_binding(value, binding)
            value['project_id'] = project_id
            self._save(value)

    async def login(self, *, open_browser=None, timeout: float = 180, port: int | None = None) -> dict:
        diagnostics = {'requests': 0, 'accepted': 0, 'rejected': 0, 'reasons': {}}
        self.last_login_diagnostics = diagnostics
        self._require_client()
        callback_path = '/callback' if self.config.registration_source == COMPATIBILITY_SOURCE else CALLBACK_PATH
        if port is None:
            port = 51121 if self.config.registration_source == COMPATIBILITY_SOURCE else 0
        if not 1 <= timeout <= 600 or type(port) is not int or not 0 <= port <= 65535:
            raise OAuthError('setup_required')
        self.configure(self.config)  # Explicit login registers this owner's client before the browser opens.
        registration = read_private(self.config_path, max_bytes=MAX_BYTES)
        verifier = secrets.token_urlsafe(48)
        challenge = base64.urlsafe_b64encode(hashlib.sha256(verifier.encode('ascii')).digest()).rstrip(b'=').decode('ascii')
        state = secrets.token_urlsafe(32)
        code_future = asyncio.get_running_loop().create_future()
        tasks = set()
        expected_host = ''

        def reject(reason):
            diagnostics['rejected'] += 1
            diagnostics['reasons'][reason] = diagnostics['reasons'].get(reason, 0) + 1

        class CallbackRejected(ValueError):
            pass

        async def callback(reader, writer):
            diagnostics['requests'] += 1
            if len(tasks) >= 16:
                reject('capacity')
                writer.close()
                return
            task = asyncio.current_task()
            tasks.add(task)
            response_code, message = 400, 'Invalid OAuth callback.'
            try:
                data = await asyncio.wait_for(reader.readuntil(b'\r\n\r\n'), timeout=5)
                if len(data) > 8192:
                    raise ValueError
                lines = data.decode('ascii').split('\r\n')
                method, target, protocol = lines[0].split(' ')
                headers = {}
                for line in lines[1:]:
                    if not line:
                        continue
                    key, value = line.split(':', 1)
                    key = key.lower()
                    if key in headers:
                        raise ValueError
                    headers[key] = value.strip()
                parsed = urlsplit(target)
                query = parse_qs(parsed.query, keep_blank_values=True, max_num_fields=12)
                peer = writer.get_extra_info('peername')
                if method != 'GET' or protocol not in ('HTTP/1.1', 'HTTP/1.0'):
                    raise CallbackRejected('request_shape')
                if (not target.startswith('/') or parsed.scheme or parsed.netloc or parsed.fragment
                        or parsed.path != callback_path or headers.get('host') != expected_host):
                    raise CallbackRejected('callback_target')
                if not peer or peer[0] != '127.0.0.1':
                    raise CallbackRejected('callback_peer')
                if headers.get('content-length', '0') != '0' or 'transfer-encoding' in headers:
                    raise CallbackRejected('request_body')
                if set(query) - {'code', 'state', 'scope', 'authuser', 'prompt', 'hd', 'error', 'error_description', 'error_uri', 'iss'}:
                    raise CallbackRejected('unexpected_parameters')
                if any(len(values) != 1 for values in query.values()):
                    raise CallbackRejected('duplicate_parameters')
                if len(query.get('state', [])) != 1 or not hmac.compare_digest(query['state'][0].encode('utf-8'), state.encode('ascii')):
                    raise CallbackRejected('state_mismatch')
                if 'iss' in query and query['iss'] != ['https://accounts.google.com']:
                    raise CallbackRejected('issuer_mismatch')
                if code_future.done():
                    reject('already_handled')
                    response_code, message = 409, 'OAuth callback already handled.'
                elif 'error' in query:
                    reject('provider_denied')
                    code_future.set_exception(OAuthError('auth_cancelled'))
                    response_code, message = 200, 'Sign-in was cancelled. You may close this window.'
                elif len(query.get('code', [])) == 1 and _valid_token(query['code'][0]):
                    diagnostics['accepted'] += 1
                    code_future.set_result(query['code'][0])
                    response_code, message = 200, 'Sign-in received. Return to Crew Unified.'
                else:
                    raise CallbackRejected('invalid_code')
            except CallbackRejected as error:
                reject(str(error))
            except (ValueError, TypeError, UnicodeError, asyncio.TimeoutError, asyncio.IncompleteReadError, asyncio.LimitOverrunError, ConnectionError, OSError):
                reject('malformed_http')
            finally:
                try:
                    body = message.encode('ascii')
                    writer.write(f'HTTP/1.1 {response_code} OAuth\r\nContent-Type: text/plain; charset=utf-8\r\nContent-Length: {len(body)}\r\nCache-Control: no-store\r\nReferrer-Policy: no-referrer\r\nContent-Security-Policy: default-src \'none\'\r\nConnection: close\r\n\r\n'.encode() + body)
                    await writer.drain()
                except (ConnectionError, OSError):
                    pass
                writer.close()
                tasks.discard(task)

        try:
            server = await asyncio.start_server(callback, '127.0.0.1', port, limit=8192)
        except OSError:
            raise OAuthError('setup_required', diagnostics={**diagnostics, 'reasons': dict(diagnostics['reasons'])}) from None
        try:
            actual_port = server.sockets[0].getsockname()[1]
            expected_host = f'127.0.0.1:{actual_port}'
            redirect = f'http://{expected_host}{callback_path}'
            url = AUTHORIZATION_ENDPOINT + '?' + urlencode({'client_id': self.config.client_id, 'redirect_uri': redirect,
                'response_type': 'code', 'scope': ' '.join(self.config.scopes), 'state': state,
                'code_challenge': challenge, 'code_challenge_method': 'S256', 'access_type': 'offline', 'prompt': 'select_account consent'})
            try:
                deadline = time.monotonic() + timeout
                opened = await asyncio.wait_for(asyncio.to_thread(open_browser or webbrowser.open, url), timeout=timeout)
                if opened is False:
                    raise OAuthError('auth_required')
                code = await asyncio.wait_for(code_future, timeout=max(.001, deadline - time.monotonic()))
            except asyncio.TimeoutError:
                raise OAuthError('timeout') from None
            except (OSError, webbrowser.Error):
                raise OAuthError('auth_required') from None
            token = await self._exchange(self._payload(grant_type='authorization_code', code=code, code_verifier=verifier, redirect_uri=redirect))
            identity = await self._userinfo(token['access_token'])
            value = {'schema': 1, 'client_id': self.config.client_id, 'scopes': list(self.config.scopes),
                     'account_id': uuid.uuid4().hex, 'login_revision': uuid.uuid4().hex, 'access_token': token['access_token'],
                     'refresh_token': token.get('refresh_token'), 'expires_at': time.time() + token['expires_in'], **identity}
            async with self._locked():
                if read_private(self.config_path, max_bytes=MAX_BYTES) != registration:
                    raise OAuthError('auth_cancelled')
                self._save(value)
            return self.status()
        except OAuthError as error:
            error.diagnostics = {**diagnostics, 'reasons': dict(diagnostics['reasons'])}
            raise
        finally:
            server.close()
            await server.wait_closed()
            for task in list(tasks):
                task.cancel()
            if tasks:
                await asyncio.gather(*list(tasks), return_exceptions=True)
            if not code_future.done():
                code_future.cancel()
            elif not code_future.cancelled():
                code_future.exception()  # Consume a cancelled browser's fixed denial error.

    async def logout(self) -> dict:
        """Delete only this local credential; no remote revocation or upstream writes."""
        async with self._locked():
            try:
                registration = json.loads(read_private(self.config_path, max_bytes=MAX_BYTES))
                registration['revision'] = uuid.uuid4().hex
                write_private(self.config_path, json.dumps(registration).encode(), max_bytes=MAX_BYTES)
            except FileNotFoundError:
                pass
            try:
                read_private(self.path, max_bytes=MAX_BYTES)
            except FileNotFoundError:
                pass
            else:
                self.path.unlink()
        return self.status()
