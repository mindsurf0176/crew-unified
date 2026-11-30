"""Synthetic credentials and local loopback only; no actual Google auth requests."""
import asyncio
import base64
import hashlib
import json
import os
from pathlib import Path
import time
from urllib.parse import parse_qs, urlencode, urlsplit

import httpx
import pytest

from kiro_unified.google_oauth import (GoogleOAuthManager, OAuthConfig, OAuthError,
    AUTHORIZATION_ENDPOINT, TOKEN_ENDPOINT, USERINFO_ENDPOINT, DEFAULT_SCOPES)
from kiro_unified.private_storage import private_directory, write_private


@pytest.fixture
def manager(tmp_path):
    return GoogleOAuthManager(tmp_path / 'crew-home', OAuthConfig('synthetic-public-client.apps.googleusercontent.com'))


def seed(manager, *, expired=False, refresh=True, **changes):
    private_directory(manager.directory)
    value = dict(schema=1, client_id=manager.config.client_id, scopes=list(DEFAULT_SCOPES),
                 account_id='synthetic-account', access_token='synthetic-access',
                 refresh_token='synthetic-refresh' if refresh else None,
                 expires_at=time.time() + (-60 if expired else 3600))
    value.update(changes)
    write_private(manager.path, json.dumps(value).encode())


def token_reply(**changes):
    return dict(access_token='synthetic-new-access', refresh_token='synthetic-new-refresh',
                token_type='Bearer', expires_in=3600, **changes)


def test_constructor_and_status_are_readonly_and_missing_client_is_explicit(tmp_path, monkeypatch):
    monkeypatch.delenv('CREW_UNIFIED_GOOGLE_CLIENT_ID', raising=False)
    monkeypatch.delenv('CREW_UNIFIED_GOOGLE_CLIENT_SECRET', raising=False)
    home = tmp_path / 'absent'
    manager = GoogleOAuthManager(home, OAuthConfig())
    status = manager.status()
    assert status['code'] == 'setup_required' and not status['client_configured']
    assert not status['authenticated'] and status['network_requests'] is False
    assert status['credential_store'] == 'crew-owned'
    assert not home.exists()


def test_explicit_private_desktop_client_configuration_survives_restart(manager):
    config = OAuthConfig.from_desktop_json({'installed': {'client_id': 'owned.apps.googleusercontent.com',
        'client_secret': 'synthetic-secret', 'auth_uri': AUTHORIZATION_ENDPOINT, 'token_uri': TOKEN_ENDPOINT}})
    result = manager.configure(config)
    assert result['client_configured'] and not result['authenticated']
    loaded = GoogleOAuthManager(manager.home)
    assert loaded.config == config
    assert 'synthetic-secret' not in repr(loaded.config)
    assert 'synthetic-secret' not in json.dumps(result)
    if os.name != 'nt':
        assert manager.config_path.stat().st_mode & 0o777 == 0o600
        assert manager.directory.stat().st_mode & 0o777 == 0o700


@pytest.mark.parametrize('document', [{}, {'web': {'client_id': 'owned'}},
    {'installed': {'client_id': 'owned', 'token_uri': 'https://not-google.invalid/token'}},
    {'installed': {'client_id': 'spaces not allowed'}}])
def test_client_registration_rejects_wrong_type_or_endpoints(document):
    with pytest.raises(OAuthError):
        OAuthConfig.from_desktop_json(document)


async def test_missing_client_or_login_never_reaches_http(manager, tmp_path):
    async def never(request):
        pytest.fail('No auth request expected')
    manager._transport = httpx.MockTransport(never)
    with pytest.raises(OAuthError) as error:
        await manager.access_token()
    assert error.value.code == 'auth_required'
    missing = GoogleOAuthManager(tmp_path / 'other', OAuthConfig())
    with pytest.raises(OAuthError) as error:
        await missing.login(open_browser=lambda url: pytest.fail('No browser expected'))
    assert error.value.code == 'setup_required'


async def test_valid_cached_access_and_status_never_refresh(manager):
    seed(manager)
    manager._transport = httpx.MockTransport(lambda request: pytest.fail('Cached token requires no request'))
    original = manager.path.read_bytes()
    assert await manager.access_token() == 'synthetic-access'
    status = manager.status()
    assert status['authenticated'] and status['configured']
    assert status['account_email'] is None and status['live_status'] == 'live_unverified'
    assert 'synthetic-access' not in json.dumps(status)
    assert manager.path.read_bytes() == original


async def test_concurrent_managers_refresh_own_store_once_and_preserve_cache(manager):
    seed(manager, expired=True, project_id='fixture-project')
    calls = []
    async def handler(request):
        assert str(request.url) == TOKEN_ENDPOINT
        payload = parse_qs(request.content.decode())
        assert payload['grant_type'] == ['refresh_token']
        assert payload['refresh_token'] == ['synthetic-refresh']
        calls.append(payload)
        await asyncio.sleep(.05)
        # Google may retain the prior refresh token.
        value = token_reply();value.pop('refresh_token')
        return httpx.Response(200, json=value)
    transport = httpx.MockTransport(handler)
    manager._transport = transport
    other = GoogleOAuthManager(manager.home, manager.config, http_transport=transport)
    assert await asyncio.gather(manager.access_token(), other.access_token()) == ['synthetic-new-access'] * 2
    assert len(calls) == 1
    assert manager._read()['refresh_token'] == 'synthetic-refresh'
    assert manager.project_id() == 'fixture-project'
    assert manager.status()['authenticated']


async def test_expired_without_refresh_refuses_without_network(manager):
    seed(manager, expired=True, refresh=False)
    manager._transport = httpx.MockTransport(lambda r: pytest.fail('No refresh credential'))
    with pytest.raises(OAuthError) as error:
        await manager.access_token()
    assert error.value.code == 'auth_required'
    assert not manager.status()['configured']


async def test_refresh_failure_is_safe_and_never_replaces_credentials(manager):
    seed(manager, expired=True)
    before = manager.path.read_bytes()
    manager._transport = httpx.MockTransport(lambda r: httpx.Response(400, text='synthetic-refresh account@example.test https://auth.invalid/private'))
    with pytest.raises(OAuthError) as error:
        await manager.access_token()
    assert error.value.code == 'auth_required'
    assert 'synthetic' not in str(error.value) and 'example.test' not in str(error.value)
    assert manager.path.read_bytes() == before


@pytest.mark.parametrize('reply', [dict(access_token='x', token_type='Bearer', expires_in=True),
    dict(access_token='x', token_type='Basic', expires_in=3600),
    dict(access_token='x', token_type='Bearer', expires_in=3600, scope='unrelated')])
async def test_malformed_token_reply_is_not_persisted(manager, reply):
    seed(manager, expired=True)
    before = manager.path.read_bytes()
    manager._transport = httpx.MockTransport(lambda r: httpx.Response(200, json=reply))
    with pytest.raises(OAuthError) as error:
        await manager.access_token()
    assert error.value.code == 'invalid_response' and manager.path.read_bytes() == before


async def test_redirect_and_oversized_token_responses_are_refused(manager):
    seed(manager, expired=True)
    for reply in [httpx.Response(302, headers={'Location': 'https://not-google.invalid/steal'}),
                  httpx.Response(200, content=b'x' * 65537)]:
        calls = []
        def handler(request):
            calls.append(request)
            return reply
        manager._transport = httpx.MockTransport(handler)
        with pytest.raises(OAuthError):
            await manager.access_token()
        assert len(calls) == 1


async def test_loopback_login_pkce_exact_callback_and_state(manager):
    browser_urls, exchanges = [], []
    async def handler(request):
        if request.method == 'GET':
            assert str(request.url) == USERINFO_ENDPOINT
            assert request.headers['Authorization'] == 'Bearer synthetic-new-access'
            return httpx.Response(200, json={'sub': 'synthetic-user', 'email': 'selected@example.test', 'email_verified': True})
        payload = parse_qs(request.content.decode())
        exchanges.append(payload)
        assert payload['grant_type'] == ['authorization_code']
        assert payload['code'] == ['synthetic-code']
        query = parse_qs(urlsplit(browser_urls[0]).query)
        challenge = base64.urlsafe_b64encode(hashlib.sha256(payload['code_verifier'][0].encode()).digest()).rstrip(b'=').decode()
        assert query['code_challenge'] == [challenge] and query['code_challenge_method'] == ['S256']
        assert query['redirect_uri'] == payload['redirect_uri']
        assert payload['client_id'] == [manager.config.client_id]
        return httpx.Response(200, json=token_reply())
    manager._transport = httpx.MockTransport(handler)
    def browser(url):
        browser_urls.append(url)
        assert url.startswith(AUTHORIZATION_ENDPOINT + '?')
        query = parse_qs(urlsplit(url).query)
        assert 'access_token' not in query and 'client_secret' not in query
        callback = query['redirect_uri'][0]
        good = {'code': 'synthetic-code', 'state': query['state'][0], 'scope': ' '.join(DEFAULT_SCOPES),
                'authuser': '0', 'prompt': 'consent', 'iss': 'https://accounts.google.com'}
        with httpx.Client(trust_env=False) as client:
            assert client.get(callback + '?' + urlencode(dict(good, state='wrong'))).status_code == 400
            assert client.get(callback.replace('/oauth/callback', '/wrong') + '?' + urlencode(good)).status_code == 400
            assert client.get(callback + '?' + urlencode(good), headers={'Host': 'localhost'}).status_code == 400
            assert client.get(callback + '?' + urlencode(good) + '&state=duplicate').status_code == 400
            assert client.get(callback + '?' + urlencode(dict(good, iss='https://wrong-issuer.invalid'))).status_code == 400
            assert client.get(callback + '?' + urlencode(good) + '&iss=https%3A%2F%2Faccounts.google.com').status_code == 400
            assert client.get(callback + '?' + urlencode(good)).status_code == 200
        return True
    result = await manager.login(open_browser=browser, timeout=5)
    assert result['authenticated'] and result['live_status'] == 'live_unverified'
    assert result['account_email'] == 'selected@example.test'
    assert len(exchanges) == 1
    assert manager.last_login_diagnostics == {'requests': 7, 'accepted': 1, 'rejected': 6,
        'reasons': {'state_mismatch': 1, 'callback_target': 2, 'duplicate_parameters': 2, 'issuer_mismatch': 1}}
    assert 'synthetic-code' not in json.dumps(manager.last_login_diagnostics)
    assert manager.config_path.exists() and manager.path.exists()
    assert GoogleOAuthManager(manager.home).status()['authenticated']


async def test_callback_denial_and_timeout_do_not_save_credentials(manager):
    def browser(url):
        q = parse_qs(urlsplit(url).query)
        with httpx.Client(trust_env=False) as client:
            client.get(q['redirect_uri'][0] + '?' + urlencode({'error': 'access_denied', 'state': q['state'][0]}))
        return True
    with pytest.raises(OAuthError) as error:
        await manager.login(open_browser=browser, timeout=5)
    assert error.value.code == 'auth_cancelled' and not manager.path.exists()
    with pytest.raises(OAuthError) as error:
        await manager.login(open_browser=lambda url: True, timeout=1)
    assert error.value.code == 'timeout' and not manager.path.exists()
    assert error.value.diagnostics == {'requests': 0, 'accepted': 0, 'rejected': 0, 'reasons': {}}


async def test_cancelled_login_closes_owned_listener(manager):
    opened = asyncio.Event()
    addresses = []
    loop = asyncio.get_running_loop()
    def browser(url):
        addresses.append(parse_qs(urlsplit(url).query)['redirect_uri'][0])
        loop.call_soon_threadsafe(opened.set)
        return True
    task = asyncio.create_task(manager.login(open_browser=browser, timeout=10))
    await opened.wait()
    task.cancel()
    with pytest.raises(asyncio.CancelledError):
        await task
    address = urlsplit(addresses[0])
    with pytest.raises(OSError):
        await asyncio.open_connection(address.hostname, address.port)
    assert not manager.path.exists()


async def test_project_cache_and_logout_only_mutate_own_store(manager, tmp_path):
    sentinel = tmp_path / 'unrelated'; sentinel.write_text('preserve')
    seed(manager)
    await manager.set_project('own-test-project')
    assert manager.project_id() == 'own-test-project'
    assert manager.status()['project_id'] == 'own-test-project'
    with pytest.raises(OAuthError):
        await manager.set_project('https://not-a-project.invalid/secret')
    await manager.logout()
    assert not manager.path.exists() and sentinel.read_text() == 'preserve'


async def test_unsafe_credential_file_or_link_is_refused(manager, tmp_path):
    seed(manager)
    if os.name != 'nt':
        manager.path.chmod(0o644)
        assert manager.status()['code'] == 'unsafe_storage'
        with pytest.raises(OAuthError):
            await manager.access_token()
        manager.path.chmod(0o600)
    original = tmp_path / 'original-private'
    original.write_bytes(manager.path.read_bytes())
    original.chmod(0o600)
    manager.path.unlink()
    try:
        manager.path.symlink_to(original)
    except OSError:
        pytest.skip('This Windows account cannot create symlinks')
    assert manager.status()['code'] == 'unsafe_storage'
    with pytest.raises(OAuthError):
        await manager.access_token()
    assert original.exists()


@pytest.mark.parametrize('identity', [dict(sub='synthetic-user', email='person@example.test', email_verified=False),
    dict(sub='synthetic-user', email='person@example.test'),
    dict(sub='synthetic-user', email='bad\nmetadata', email_verified=True),
    dict(email='person@example.test', email_verified=True)])
async def test_userinfo_requires_google_verified_email_and_subject(manager, identity):
    manager._transport = httpx.MockTransport(lambda r: httpx.Response(200, json=identity))
    with pytest.raises(OAuthError) as error:
        await manager._userinfo('synthetic-access')
    assert error.value.code == 'invalid_response'
    assert not manager.path.exists()


def test_downloaded_google_legacy_metadata_never_changes_request_endpoints():
    config = OAuthConfig.from_desktop_json({'installed': {'client_id': 'owned.apps.googleusercontent.com',
        'auth_uri': 'https://accounts.google.com/o/oauth2/auth', 'token_uri': TOKEN_ENDPOINT}})
    assert config.client_id == 'owned.apps.googleusercontent.com'


@pytest.mark.parametrize('intervening', ['configure', 'logout'])
async def test_pending_login_does_not_overwrite_later_owner_changes(manager, intervening):
    entered, resume = asyncio.Event(), asyncio.Event()
    async def exchange(payload):
        entered.set()
        await resume.wait()
        return token_reply()
    async def userinfo(token):
        return {'account_email': 'own@example.test', 'account_sub': 'own-subject'}
    manager._exchange, manager._userinfo = exchange, userinfo
    def browser(url):
        query = parse_qs(urlsplit(url).query)
        with httpx.Client(trust_env=False) as client:
            client.get(query['redirect_uri'][0] + '?' + urlencode({'code': 'synthetic-code', 'state': query['state'][0]}))
        return True
    pending = asyncio.create_task(manager.login(open_browser=browser, timeout=5))
    await entered.wait()
    other = GoogleOAuthManager(manager.home)
    if intervening == 'configure':
        other.configure(OAuthConfig('later-owned-client.apps.googleusercontent.com'))
    else:
        await other.logout()
    owner_config = manager.config_path.read_bytes()
    resume.set()
    with pytest.raises(OAuthError) as error:
        await pending
    assert error.value.code == 'auth_cancelled'
    assert manager.config_path.read_bytes() == owner_config
    assert not manager.path.exists()


async def test_old_manager_cannot_read_tokens_after_client_binding_changes(manager):
    manager.configure(manager.config)
    seed(manager)
    other = GoogleOAuthManager(manager.home)
    other.configure(OAuthConfig('later-owned-client.apps.googleusercontent.com'))
    with pytest.raises(OAuthError) as error:
        await manager.access_token()
    assert error.value.code == 'auth_required'


async def test_logout_clears_own_credentials_after_client_change_or_corruption(manager):
    manager.configure(manager.config)
    seed(manager)
    other = GoogleOAuthManager(manager.home)
    other.configure(OAuthConfig('later-owned-client.apps.googleusercontent.com'))
    await other.logout()
    assert not manager.path.exists()
    write_private(manager.path, b'not valid json')
    await other.logout()
    assert not manager.path.exists()


async def test_later_client_configuration_invalidates_inflight_refresh(manager):
    manager.configure(manager.config)
    seed(manager, expired=True)
    before = manager.path.read_bytes()
    async def handler(request):
        other = GoogleOAuthManager(manager.home)
        other.configure(OAuthConfig('later-owned-client.apps.googleusercontent.com'))
        return httpx.Response(200, json=token_reply())
    manager._transport = httpx.MockTransport(handler)
    with pytest.raises(OAuthError) as error:
        await manager.access_token()
    assert error.value.code == 'auth_required'
    assert manager.path.read_bytes() == before


def test_default_public_compatibility_registration_is_explicit_and_readonly(tmp_path, monkeypatch):
    monkeypatch.delenv('CREW_UNIFIED_GOOGLE_CLIENT_ID', raising=False)
    monkeypatch.delenv('CREW_UNIFIED_GOOGLE_CLIENT_SECRET', raising=False)
    manager = GoogleOAuthManager(tmp_path / 'absent')
    status = manager.status()
    assert status['client_configured'] and not status['authenticated']
    assert status['registration_source'] == 'opencodex-compatibility-preset'
    assert status['code'] == 'auth_required' and status['policy_status'] == 'unverified'
    assert not manager.home.exists()
    assert 'GOCSPX' not in repr(manager.config)
    assert 'GOCSPX' not in json.dumps(status)


def test_explicit_environment_registration_overrides_public_preset(tmp_path, monkeypatch):
    monkeypatch.setenv('CREW_UNIFIED_GOOGLE_CLIENT_ID', 'own.apps.googleusercontent.com')
    monkeypatch.setenv('CREW_UNIFIED_GOOGLE_CLIENT_SECRET', 'synthetic-own-secret')
    manager = GoogleOAuthManager(tmp_path / 'home')
    assert manager.config.client_id == 'own.apps.googleusercontent.com'
    assert manager.status()['registration_source'] == 'environment'


async def test_compatibility_callback_matches_public_registration(tmp_path, monkeypatch):
    from kiro_unified.google_oauth import COMPATIBILITY_SOURCE
    manager = GoogleOAuthManager(tmp_path / 'home', OAuthConfig.compatibility())
    start_server = asyncio.start_server
    requested_ports = []
    async def isolated_listener(callback, host, port, **kwargs):
        requested_ports.append(port)
        assert host == '127.0.0.1'
        return await start_server(callback, host, 0, **kwargs)
    monkeypatch.setattr(asyncio, 'start_server', isolated_listener)
    async def exchange(payload):
        return token_reply()
    async def userinfo(token):
        return {'account_email': 'own@example.test', 'account_sub': 'own-subject'}
    manager._exchange, manager._userinfo = exchange, userinfo
    def browser(url):
        query = parse_qs(urlsplit(url).query)
        assert urlsplit(query['redirect_uri'][0]).hostname == '127.0.0.1'
        assert urlsplit(query['redirect_uri'][0]).path == '/callback'
        assert query['prompt'] == ['select_account consent']
        assert 'https://www.googleapis.com/auth/cclog' in query['scope'][0].split()
        with httpx.Client(trust_env=False) as client:
            response = client.get(query['redirect_uri'][0] + '?' + urlencode({'code': 'synthetic-code', 'state': query['state'][0]}))
            assert response.status_code == 200
        return True
    status = await manager.login(open_browser=browser, timeout=5)
    assert status['registration_source'] == COMPATIBILITY_SOURCE
    assert requested_ports == [51121]
    assert GoogleOAuthManager(manager.home).config.registration_source == COMPATIBILITY_SOURCE


async def test_timeout_carries_only_safe_fixed_callback_diagnostics(manager):
    def browser(url):
        query = parse_qs(urlsplit(url).query)
        callback = query['redirect_uri'][0]
        with httpx.Client(trust_env=False) as client:
            response = client.get(callback + '?' + urlencode({'code': 'never-store-this-code',
                'state': query['state'][0], 'iss': 'https://private-issuer.invalid/secret'}))
            assert response.status_code == 400
        return True
    with pytest.raises(OAuthError) as error:
        await manager.login(open_browser=browser, timeout=1)
    assert error.value.code == 'timeout'
    assert error.value.diagnostics == {'requests': 1, 'accepted': 0, 'rejected': 1, 'reasons': {'issuer_mismatch': 1}}
    assert manager.last_login_diagnostics == error.value.diagnostics
    encoded = json.dumps(error.value.diagnostics)
    assert 'never-store' not in encoded and 'https' not in encoded and 'private-issuer' not in encoded
    assert not manager.path.exists()


async def test_snapshot_token_project_and_binding_are_atomic_and_refresh_stable(manager):
    seed(manager, project_id='account-a-project')
    before = manager.path.read_bytes()
    assert manager.credential_binding() is None
    assert manager.path.read_bytes() == before  # Metadata read never upgrades.
    snapshot = await manager.credential_snapshot()
    assert snapshot['access_token'] == 'synthetic-access'
    assert snapshot['project_id'] == 'account-a-project'
    assert len(snapshot['binding']) == 64
    assert manager.credential_binding() == snapshot['binding']
    assert (await manager.credential_snapshot())['binding'] == snapshot['binding']
    value = manager._read(); value['expires_at'] = time.time() - 30; manager._save(value)
    manager._transport = httpx.MockTransport(lambda req: httpx.Response(200, json=token_reply()))
    refreshed = await manager.credential_snapshot()
    assert refreshed['access_token'] == 'synthetic-new-access'
    assert refreshed['binding'] == snapshot['binding']
    assert refreshed['project_id'] == snapshot['project_id']
    await manager.validate_snapshot(snapshot['binding'])


async def test_same_client_relogin_rejects_old_project_cache_and_snapshot(manager):
    seed(manager, project_id='account-a-project')
    old = await manager.credential_snapshot()
    async with manager._locked():
        value = manager._read()
        value.update(login_revision='b' * 32, access_token='synthetic-account-b-access', project_id='account-b-project')
        manager._save(value)
    before = manager.path.read_bytes()
    with pytest.raises(OAuthError) as error:
        await manager.validate_snapshot(old['binding'])
    assert error.value.code == 'auth_required'
    with pytest.raises(OAuthError):
        await manager.set_project('stale-account-a-project', binding=old['binding'])
    assert manager.path.read_bytes() == before
    new = await manager.credential_snapshot()
    assert new['binding'] != old['binding']
    assert new['access_token'] == 'synthetic-account-b-access'
    assert new['project_id'] == 'account-b-project'
    await manager.set_project('new-account-b-project', binding=new['binding'])
    assert manager.project_id() == 'new-account-b-project'


async def test_explicit_registration_change_invalidates_snapshot_even_same_client(manager):
    manager.configure(manager.config)
    seed(manager)
    old = await manager.credential_snapshot()
    manager.configure(manager.config)
    with pytest.raises(OAuthError) as error:
        await manager.validate_snapshot(old['binding'])
    assert error.value.code == 'auth_required'
    assert manager.credential_binding() != old['binding']


async def test_logout_invalidates_snapshot_without_any_refresh(manager):
    seed(manager)
    old = await manager.credential_snapshot()
    manager._transport = httpx.MockTransport(lambda req: pytest.fail('Snapshot validation is local only'))
    await manager.logout()
    assert manager.credential_binding() is None
    with pytest.raises(OAuthError):
        await manager.validate_snapshot(old['binding'])
    with pytest.raises(OAuthError):
        await manager.set_project('old-project', binding=old['binding'])


@pytest.mark.parametrize('sentinel',[b'broken',b'x'])
async def test_corrupt_lock_sentinel_refused_after_lock_acquisition(manager,sentinel):
    from kiro_unified.private_storage import create_private, private_directory
    private_directory(manager.directory)
    create_private(manager.lock_path, sentinel)
    with pytest.raises(OAuthError) as caught:
        await manager.access_token()
    assert caught.value.code == 'unsafe_storage'


def test_two_managers_refresh_once_with_concurrent_cold_lock_creation(manager):
    from concurrent.futures import ThreadPoolExecutor
    import threading
    seed(manager,expired=True,project_id='synthetic-project')
    calls=[];barrier=threading.Barrier(2);guard=threading.Lock()
    async def handler(request):
        assert str(request.url)==TOKEN_ENDPOINT
        with guard:calls.append(1)
        return httpx.Response(200,json=token_reply())
    transport=httpx.MockTransport(handler)
    managers=[GoogleOAuthManager(manager.home,manager.config,http_transport=transport) for _ in range(2)]
    assert not manager.lock_path.exists()
    def refresh(index):
        barrier.wait(timeout=30)
        return asyncio.run(managers[index].access_token())
    with ThreadPoolExecutor(max_workers=2) as pool:
        futures=[pool.submit(refresh,index) for index in range(2)]
        assert [future.result(timeout=30) for future in futures]==['synthetic-new-access']*2
    assert calls==[1] and manager.project_id()=='synthetic-project'


async def test_empty_oauth_lock_initialization_is_bounded(manager,monkeypatch):
    import kiro_unified.google_oauth as module
    from types import SimpleNamespace
    private_directory(manager.directory)
    write_private(manager.lock_path,b'')
    ticks=iter((0,31,32))
    monkeypatch.setattr(module,'time',SimpleNamespace(monotonic=lambda:next(ticks)))
    with pytest.raises(OAuthError) as caught:
        async with manager._locked():
            pytest.fail('An uninitialized sentinel must not admit a credential operation')
    assert caught.value.code=='timeout'


async def test_oauth_bootstrap_never_retries_private_storage_validation_failure(manager,monkeypatch):
    import kiro_unified.google_oauth as module
    attempts=[]
    def rejected(*args,**kwargs):
        attempts.append(1)
        raise ValueError('Unsafe private storage')
    monkeypatch.setattr(module,'create_private',rejected)
    with pytest.raises(OAuthError) as caught:
        await manager.access_token()
    assert caught.value.code=='unsafe_storage' and attempts==[1]
