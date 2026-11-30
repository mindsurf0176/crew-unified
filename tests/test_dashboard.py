"""Dashboard tests use synthetic profiles, HTTP clients and a fake Crew bridge only."""
import http.client
import json
import os
from pathlib import Path
import threading

import pytest

from kiro_unified.crew_bridge import CrewBridge
from kiro_unified.dashboard import Dashboard, create_server
from kiro_unified.dashboard_store import DashboardStore


class Bridge:
    def __init__(self):
        self.keys = []
        self.applied = False

    def status(self):
        return {'available': True, 'ready': True, 'applied_model': None, 'note': 'Synthetic integration.'}

    def save_key(self, identifier, route, key):
        self.keys.append((identifier, route, key))
        return 'secret://fixture-' + identifier

    def preview(self, profile):
        return {'ready': bool(profile['selected_id']), 'preview_id': 'preview', 'changes': [], 'notes': []}

    def apply(self, token, directory):
        if token != 'preview':
            raise ValueError('Preview expired.')
        self.applied = True
        return {'applied': True}


@pytest.fixture
def server(tmp_path):
    assets = tmp_path / 'web'
    assets.mkdir()
    (assets / 'index.html').write_text('<meta name="crew-unified-csrf" content="__CREW_UNIFIED_CSRF__">')
    (assets / 'app.js').write_text('/* fixture */')
    bridge = Bridge()
    login_calls = []
    app = Dashboard(tmp_path / 'crew', bridge=bridge, assets=assets,
                    login=lambda route: login_calls.append(route) or {'opened': False, 'command': 'fixture', 'note': 'unverified'},
                    diagnostics=lambda: {'ready': True, 'network_requests': False})
    http = create_server(tmp_path / 'crew', port=0, dashboard=app)
    thread = threading.Thread(target=http.serve_forever, daemon=True)
    thread.start()
    yield http, app, bridge, login_calls
    http.shutdown()
    http.server_close()
    thread.join()


def request(server, path, *, payload=None, headers=None, method=None):
    instance, app, *_ = server
    connection = http.client.HTTPConnection('127.0.0.1', instance.server_port)
    origin = 'http://127.0.0.1:' + str(instance.server_port)
    actual = {'Origin': origin, 'X-CSRF-Token': app.csrf, 'Content-Type': 'application/json',
              'Authorization': 'Bearer ' + app.session_token}
    actual.update(headers or {})
    connection.request(method or ('POST' if payload is not None else 'GET'), path,
                       body=json.dumps(payload) if payload is not None else None, headers=actual)
    response = connection.getresponse()
    body = response.read()
    result = (response.status, body, dict(response.getheaders()))
    connection.close()
    return result


def test_initial_state_and_html_are_real_and_private(server):
    status, body, headers = request(server, '/')
    assert status == 200 and server[1].csrf.encode() not in body
    assert b'__CREW_UNIFIED_CSRF__' not in body
    assert headers['Cache-Control'] == 'no-store'
    assert "frame-ancestors 'none'" in headers['Content-Security-Policy']
    state = json.loads(request(server, '/api/state')[1])
    assert state['connections'] == [] and state['selected_model'] is None
    assert state['diagnostics'] is None
    assert request(server, '/../crew/config.json')[0] == 404


@pytest.mark.parametrize('headers', [
    {'Host': 'evil.example'}, {'Host': 'localhost:17840'},
    {'Origin': 'https://evil.example'}, {'X-CSRF-Token': 'invalid'}, {'Origin': ''},
])
def test_rejects_foreign_hosts_origins_and_missing_csrf(server, headers):
    assert request(server, '/api/connections', payload={'route': 'codex-login', 'model': 'auto'}, headers=headers)[0] == 403
    assert server[1].store.read()['connections'] == []


def test_api_key_is_vault_write_only_not_profile_or_response(server):
    key = 'synthetic-credential-123'
    status, body, _ = request(server, '/api/connections', payload={'route': 'openai-api', 'model': 'fixture', 'api_key': key})
    assert status == 200 and key.encode() not in body
    connection = json.loads(body)['connections'][0]
    assert connection['key_present'] and not connection['selected']
    assert 'vault_ref' not in connection
    assert key.encode() not in server[1].store.path.read_bytes()
    assert server[2].keys[0][2] == key
    assert request(server, '/api/connections/select', payload={'id': connection['id']})[0] == 200
    assert json.loads(request(server, '/api/state')[1])['selected_model'] == 'openai-api/fixture'
    assert not server[2].applied
    assert request(server, '/api/crew/preview', payload={})[0] == 200
    assert request(server, '/api/crew/apply', payload={'preview_id': 'preview'})[0] == 200
    assert server[2].applied
    assert request(server, '/api/connections/delete', payload={'id': connection['id']})[0] == 200
    assert json.loads(request(server, '/api/state')[1])['selected_model'] is None


@pytest.mark.parametrize('payload', [
    {'route': 'openai-api', 'model': 'auto'}, {'route': 'unknown', 'model': 'x'},
    {'route': 'codex-login', 'model': 'auto', 'api_key': 'no'},
    {'route': 'codex-login', 'model': 'auto', 'label': '\n'},
    {'id': '../../escape', 'route': 'codex-login', 'model': 'auto'},
])
def test_connection_validation(server, payload):
    assert request(server, '/api/connections', payload=payload)[0] == 400
    assert server[1].store.read()['connections'] == []


def test_login_and_diagnostics_only_on_explicit_action(server):
    request(server, '/api/state')
    assert not server[3] and server[1].diagnostics is None
    assert request(server, '/api/login', payload={'route': 'openai-api'})[0] == 400
    assert request(server, '/api/login', payload={'route': 'claude-login'})[0] == 200
    assert server[3] == ['claude-login']
    assert request(server, '/api/diagnostics/run', payload={})[0] == 200
    assert server[1].diagnostics['network_requests'] is False


def test_bounded_request(server):
    assert request(server, '/api/connections', payload={'api_key': 'x' * 40000})[0] == 413


@pytest.mark.skipif(os.name == 'nt', reason='POSIX mode bits; native Windows DACL checks tested separately')
def test_private_storage_refuses_symlinks_and_unsafe_permissions(tmp_path):
    store = DashboardStore(tmp_path / 'home')
    outside = tmp_path / 'outside'
    outside.write_text('{}')
    store.path.symlink_to(outside)
    with pytest.raises(ValueError):
        store.write({'connections': []})
    assert outside.read_text() == '{}'
    store.path.unlink()
    store.directory.chmod(0o755)
    with pytest.raises(ValueError):
        DashboardStore(tmp_path / 'home')


def test_bridge_preserves_config_and_refuses_stale_preview(tmp_path, monkeypatch):
    home = tmp_path / 'crew'
    store = DashboardStore(home)
    config = {'agent': {'acp_backend': 'unified', 'model': 'codex-login/auto', 'sandbox': 'strict'},
              'mobile': {'keep': True}, 'unknown': {'keep': 'exact'}}
    path = home / 'config.json'
    from kiro_unified.private_storage import create_private
    create_private(path, json.dumps(config).encode())
    bridge = CrewBridge(home, python=Path('/fixture/python'))
    def call(operation, **payload):
        if operation == 'apply':
            import hashlib
            from kiro_unified.dashboard_store import write_private
            raw = path.read_bytes()
            if hashlib.sha256(raw).hexdigest() != payload['expected_digest']:
                raise ValueError('Crew settings changed after preview.')
            current = json.loads(raw)
            write_private(store.directory / 'config-backup-fixture.json', raw)
            current['agent'].update(payload['changes'])
            write_private(path, json.dumps(current).encode())
        return {'ok': True}
    monkeypatch.setattr(bridge, '_call', call)
    profile = {'selected_id': 'chosen', 'connections': [{'id': 'chosen', 'route': 'openai-api', 'model': 'fixture', 'vault_ref': 'secret://fixture'}]}
    preview = bridge.preview(profile)
    assert preview['ready'] and json.loads(path.read_bytes()) == config
    bridge.apply(preview['preview_id'], store.directory)
    changed = json.loads(path.read_bytes())
    assert changed['mobile'] == config['mobile'] and changed['unknown'] == config['unknown']
    assert changed['agent']['sandbox'] == 'strict'
    assert changed['agent']['unified_env'] == {'OPENAI_API_KEY': 'secret://fixture'}
    assert changed['agent']['model'] == 'openai-api/fixture'
    assert len(list(store.directory.glob('config-backup-*.json'))) == 1
    preview = bridge.preview(profile)
    path.write_text(json.dumps(config))
    with pytest.raises(ValueError, match='changed'):
        bridge.apply(preview['preview_id'], store.directory)
    assert json.loads(path.read_bytes()) == config


def test_missing_bridge_never_stores_plaintext_key(tmp_path, monkeypatch):
    monkeypatch.delenv('KIRO_UNIFIED_CREW_PYTHON', raising=False)
    bridge = CrewBridge(tmp_path)
    assert not bridge.status()['available']
    store = DashboardStore(tmp_path)
    with pytest.raises(ValueError, match='KIRO_UNIFIED_CREW_PYTHON'):
        store.save({'route': 'openai-api', 'model': 'fixture', 'api_key': 'synthetic'}, bridge.save_key)
    assert not store.read()['connections']


def test_bridge_passes_key_only_over_stdin(tmp_path, monkeypatch):
    import subprocess
    import sys
    captured = []

    def run(argv, **kwargs):
        captured.append((argv, kwargs))
        return subprocess.CompletedProcess(argv, 0, stdout='{"ok":true}', stderr='')

    monkeypatch.setattr(subprocess, 'run', run)
    bridge = CrewBridge(tmp_path, python=Path(sys.executable))
    result = bridge.save_key('fixture-id', 'openai-api', 'synthetic-write-only')
    assert result == 'secret://crew-unified-fixture-id'
    argv, kwargs = captured[0]
    assert all('synthetic-write-only' not in argument for argument in argv)
    assert json.loads(kwargs['input'])['key'] == 'synthetic-write-only'
    assert kwargs['capture_output'] and kwargs['timeout'] == 20


def test_bridge_does_not_echo_subprocess_failure_or_key(tmp_path, monkeypatch):
    import subprocess
    import sys

    monkeypatch.setattr(subprocess, 'run', lambda argv, **_kwargs:
                        subprocess.CompletedProcess(argv, 1, stdout='synthetic-secret', stderr='synthetic-secret'))
    bridge = CrewBridge(tmp_path, python=Path(sys.executable))
    with pytest.raises(ValueError) as error:
        bridge.save_key('fixture-id', 'openai-api', 'synthetic-secret')
    assert 'synthetic-secret' not in str(error.value)


def test_bridge_requires_unified_setup_and_one_time_preview(tmp_path, monkeypatch):
    store = DashboardStore(tmp_path)
    path = tmp_path / 'config.json'
    from kiro_unified.private_storage import create_private
    create_private(path, json.dumps({'agent': {'acp_backend': 'codex'}}).encode())
    bridge = CrewBridge(tmp_path)
    def call(operation, **payload):
        if operation == 'apply':
            import hashlib
            from kiro_unified.dashboard_store import write_private
            raw = path.read_bytes()
            if hashlib.sha256(raw).hexdigest() != payload['expected_digest']:
                raise ValueError('Crew settings changed after preview.')
            current = json.loads(raw)
            write_private(store.directory / 'config-backup-fixture.json', raw)
            current['agent'].update(payload['changes'])
            write_private(path, json.dumps(current).encode())
        return {'ok': True}
    monkeypatch.setattr(bridge, '_call', call)
    profile = {'selected_id': 'fixture', 'connections': [{'id': 'fixture', 'route': 'codex-login', 'model': 'auto'}]}
    assert not bridge.preview(profile)['ready']
    path.write_text(json.dumps({'agent': {'acp_backend': 'unified'}}))
    preview = bridge.preview(profile)
    bridge.apply(preview['preview_id'], store.directory)
    with pytest.raises(ValueError, match='expired'):
        bridge.apply(preview['preview_id'], store.directory)


@pytest.mark.parametrize('concurrent_change', [False, True])
def test_child_uses_authoritative_crew_locked_mutator(tmp_path, monkeypatch, capsys, concurrent_change):
    import hashlib
    import io
    import sys
    import types
    from kiro_unified.crew_bridge import _bridge_main

    store = DashboardStore(tmp_path)
    path = tmp_path / 'config.json'
    original = {'agent': {'acp_backend': 'unified', 'sandbox': 'strict'}, 'mobile': {'keep': True}}
    path.write_text(json.dumps(original))
    digest = hashlib.sha256(path.read_bytes()).hexdigest()
    calls = []

    def update_config_locked(target, *, mutate, fsync):
        assert target == path and fsync is True
        calls.append('lock acquired')
        current = json.loads(target.read_bytes())
        if concurrent_change:
            current['concurrent_owner_change'] = True
            target.write_text(json.dumps(current))
        changed = mutate(current)
        target.write_text(json.dumps(changed))
        calls.append('published')

    modules = {
        'kiro_crew': {}, 'kiro_crew.agent_sdk': {}, 'kiro_crew.agent_sdk.backends': {'ACP_BACKEND_UNIFIED': 'unified'},
        'kiro_crew.secrets': {}, 'kiro_crew.secrets.vault': {'SecretVault': object},
        'kiro_crew.config': {}, 'kiro_crew.config.loader_document': {'update_config_locked': update_config_locked},
    }
    for name, values in modules.items():
        module = types.ModuleType(name)
        module.__dict__.update(values)
        monkeypatch.setitem(sys.modules, name, module)
    payload = {'operation': 'apply', 'home': str(tmp_path), 'expected_digest': digest,
               'changes': {'model': 'claude-login/auto', 'unified_models': ['claude-login/auto'], 'unified_env': {}}}
    monkeypatch.setattr(sys, 'stdin', types.SimpleNamespace(buffer=io.BytesIO(json.dumps(payload).encode())))
    assert _bridge_main() == (1 if concurrent_change else 0)
    output = json.loads(capsys.readouterr().out)
    assert output['ok'] is not concurrent_change
    changed = json.loads(path.read_bytes())
    assert changed['mobile'] == original['mobile']
    assert changed['agent']['sandbox'] == 'strict'
    if concurrent_change:
        assert calls == ['lock acquired']
        assert changed['concurrent_owner_change'] is True and 'model' not in changed['agent']
        assert not list(store.directory.glob('config-backup-*'))
    else:
        assert calls == ['lock acquired', 'published']
        assert changed['agent']['model'] == 'claude-login/auto'
        assert len(list(store.directory.glob('config-backup-*'))) == 1


def test_overlay_cannot_silently_override_dashboard_selection(tmp_path, monkeypatch):
    store = DashboardStore(tmp_path)
    path = tmp_path / 'config.json'
    path.write_text(json.dumps({'agent': {'acp_backend': 'unified'}}))
    path.chmod(0o600)
    (tmp_path / 'config.local.json').write_text(json.dumps({'agent': {'model': 'other/model'}}))
    bridge = CrewBridge(tmp_path)
    monkeypatch.setattr(bridge, '_call', lambda *_args, **_kwargs: {'ok': True})
    status = bridge.status()
    assert not status['ready'] and 'overrides' in status['note']
    assert not list(store.directory.glob('config-backup-*'))


def test_owner_gate_never_releases_credentials_over_unauthenticated_http(server):
    app = server[1]
    status, body, _ = request(server, '/', headers={'Authorization': ''})
    assert status == 200
    assert app.csrf.encode() not in body and app.owner_access.encode() not in body
    status, body, _ = request(server, '/api/state', headers={'Authorization': ''})
    assert status == 401 and app.csrf.encode() not in body
    status, _, _ = request(server, '/api/login', payload={'route': 'codex-login'}, headers={'Authorization': ''})
    assert status == 401 and not server[3]
    status, _, _ = request(server, '/api/session', payload={'token': 'invalid'}, headers={'Authorization': '', 'X-CSRF-Token': ''})
    assert status == 401
    status, body, headers = request(server, '/api/session', payload={'token': app.owner_access}, headers={'Authorization': '', 'X-CSRF-Token': ''})
    assert status == 200 and json.loads(body)['csrf_token'] == app.csrf
    assert 'Set-Cookie' not in headers
    assert json.loads(body)['session_token'] == app.session_token
    assert app.session_token.encode() not in request(server, '/')[1]
    assert app.session_token.encode() not in request(server, '/api/state')[1]
    status, _, _ = request(server, '/api/session', payload={'token': app.owner_access}, headers={'Authorization': ''})
    assert status == 401
    from kiro_unified.private_storage import private_directory, read_private
    assert read_private(app.bootstrap_path)
    assert private_directory(app.bootstrap_path.parent) == app.bootstrap_path.parent
    if os.name != 'nt':
        assert app.bootstrap_path.stat().st_mode & 0o777 == 0o600
        assert app.bootstrap_path.parent.stat().st_mode & 0o777 == 0o700
    assert app.owner_access.encode() in app.bootstrap_path.read_bytes()


def test_blank_optional_label_matches_ui_payload(server):
    status, body, _ = request(server, '/api/connections', payload={'route': 'codex-login', 'model': 'auto', 'label': ''})
    assert status == 200
    assert json.loads(body)['connections'][0]['label'] == 'codex-login'


def test_preview_hash_and_parse_share_one_snapshot(tmp_path, monkeypatch):
    import hashlib
    store = DashboardStore(tmp_path)
    path = tmp_path / 'config.json'
    first = {'agent': {'acp_backend': 'unified', 'unified_env': {'OPENAI_API_KEY': 'secret://first'}}}
    path.write_text(json.dumps(first))
    path.chmod(0o600)
    bridge = CrewBridge(tmp_path)
    monkeypatch.setattr(bridge, 'status', lambda: {'ready': True})
    original_read = bridge._read_snapshot
    newer = {'agent': {'acp_backend': 'unified', 'unified_env': {'OPENAI_API_KEY': 'secret://newer'}}}

    def read_then_concurrent_edit():
        snapshot = original_read()
        path.write_text(json.dumps(newer))
        return snapshot

    monkeypatch.setattr(bridge, '_read_snapshot', read_then_concurrent_edit)
    profile = {'selected_id': 'fixture', 'connections': [{'id': 'fixture', 'route': 'codex-login', 'model': 'auto'}]}
    preview = bridge.preview(profile)
    captured = []

    def apply_check(operation, **payload):
        captured.append(payload)
        if hashlib.sha256(path.read_bytes()).hexdigest() != payload['expected_digest']:
            raise ValueError('Crew settings changed after preview.')
        pytest.fail('A stale parsed snapshot must never be applied.')

    monkeypatch.setattr(bridge, '_call', apply_check)
    with pytest.raises(ValueError, match='changed'):
        bridge.apply(preview['preview_id'], store.directory)
    assert captured[0]['changes']['unified_env'] == {'OPENAI_API_KEY': 'secret://first'}
    assert json.loads(path.read_bytes()) == newer


def test_app_session_is_bearer_only_not_cross_port_cookie(server):
    app = server[1]
    status, _, headers = request(server, '/api/state', headers={
        'Authorization': '', 'Cookie': 'crew_unified_session=' + app.session_token})
    assert status == 401 and 'Set-Cookie' not in headers
    status, body, headers = request(server, '/api/session')
    assert status == 200 and json.loads(body) == {'csrf_token': app.csrf}
    assert 'Set-Cookie' not in headers
    assert request(server, '/api/session', headers={'Authorization': ''})[0] == 401
    assert request(server, '/api/session', headers={'Authorization': 'Bearer wrong'})[0] == 401


def test_bridge_detects_platform_venv(tmp_path, monkeypatch):
    monkeypatch.delenv('KIRO_UNIFIED_CREW_PYTHON', raising=False)
    home, checkout = tmp_path / 'home', tmp_path / 'checkout'
    home.mkdir()
    interpreter = checkout / '.venv' / ('Scripts/python.exe' if os.name == 'nt' else 'bin/python')
    interpreter.parent.mkdir(parents=True)
    interpreter.write_bytes(b'fixture')
    (home / 'live_target.json').write_text(json.dumps({'checkout': str(checkout)}))
    bridge = CrewBridge(home)
    assert bridge.python == interpreter and bridge.source == checkout / 'src'


def test_windows_login_uses_only_fixed_commands(monkeypatch):
    import subprocess
    import sys
    from kiro_unified.dashboard import open_login
    calls = []
    monkeypatch.setattr(sys, 'platform', 'win32')
    monkeypatch.setattr(subprocess, 'Popen', lambda argv, **kwargs: calls.append((argv, kwargs)))
    assert open_login('claude-login')['opened']
    argv, kwargs = calls[0]
    assert argv[-3:] == ['/d', '/k', 'claude auth login']
    assert Path(argv[0]).name == 'cmd.exe'
    assert kwargs['creationflags'] == 0x10 and kwargs['close_fds'] is True
    with pytest.raises(ValueError):
        open_login('claude-login & injected')
    assert len(calls) == 1


def test_loopback_startup_does_not_depend_on_reverse_dns(tmp_path, monkeypatch):
    import socket
    monkeypatch.setattr(socket, 'getfqdn', lambda *_: pytest.fail('Loopback startup must not resolve DNS'))
    server = create_server(tmp_path / 'private-crew', port=0)
    try:
        assert server.server_name == 'localhost'
        assert server.server_port > 0
    finally:
        server.server_close()


def test_connection_test_is_explicit_sanitized_and_invalidated_by_profile_edit(server):
    from kiro_unified.activity import result_record
    calls = []
    def test_connection(profile):
        calls.append(profile['id'])
        return result_record(profile['route'], profile['model'], code='ok', latency_ms=12,
                             identifier=profile['id'], usage={'input_tokens': 3, 'output_tokens': 1},
                             kind='connection_test')
    server[2].test_connection = test_connection
    status, body, _ = request(server, '/api/connections', payload={'route': 'codex-login', 'model': 'auto'})
    connection = json.loads(body)['connections'][0]
    assert connection['latest_test'] is None and not calls
    assert request(server, '/api/connections/test', payload={'id': connection['id']})[0] == 400
    assert request(server, '/api/connections/test', payload={'id': connection['id'], 'confirm': False})[0] == 400
    assert not calls
    status, body, _ = request(server, '/api/connections/test', payload={'id': connection['id'], 'confirm': True})
    assert status == 200 and json.loads(body)['status'] == 'success'
    assert calls == [connection['id']]
    state = json.loads(request(server, '/api/state')[1])
    assert state['connections'][0]['live_status'] == 'live_verified'
    assert state['connections'][0]['latest_test']['latency_ms'] == 12
    activity = json.loads(request(server, '/api/activity')[1])
    assert activity['summary']['requests'] == 1 and activity['summary']['total_tokens'] == 4
    # A credential/model/label edit needs a new test; retained history remains visible.
    changed = {'id': connection['id'], 'route': 'codex-login', 'model': 'auto', 'label': 'Edited'}
    state = json.loads(request(server, '/api/connections', payload=changed)[1])
    assert state['connections'][0]['latest_test'] is None
    assert state['activity']['requests'] == 1
    assert request(server, '/api/activity', headers={'Authorization': ''})[0] == 401


def test_bridge_detects_installer_python_before_checkout_venv(tmp_path):
    import sys
    home = tmp_path / 'crew'
    home.mkdir()
    checkout = tmp_path / 'source'
    (home / 'live_target.json').write_text(json.dumps({'checkout': str(checkout), 'setup_python': sys.executable}))
    bridge = CrewBridge(home)
    assert bridge.python == Path(sys.executable) and bridge.source == checkout / 'src'


def test_vault_connection_probe_resolves_only_selected_credential_in_crew_process(tmp_path, monkeypatch, capsys):
    import io
    import sys
    import types
    from types import SimpleNamespace
    from kiro_unified.crew_bridge import _bridge_main
    import kiro_unified.connection_tests as probes
    from kiro_unified.activity import result_record
    profile = {'id': 'fixture', 'route': 'openai-api', 'model': 'model-a', 'vault_ref': 'secret://fixture'}
    raw = json.dumps({'operation': 'test_connection', 'home': str(tmp_path), 'profile': profile}).encode()
    monkeypatch.setattr(sys, 'stdin', SimpleNamespace(buffer=io.BytesIO(raw)))
    def stub(name, **values):
        module = types.ModuleType(name)
        module.__dict__.update(values)
        module.__path__ = []
        monkeypatch.setitem(sys.modules, name, module)
    for name in ['kiro_crew', 'kiro_crew.agent_sdk', 'kiro_crew.secrets', 'kiro_crew.mcp_gateway']:
        stub(name)
    stub('kiro_crew.agent_sdk.backends', ACP_BACKEND_UNIFIED='unified')
    stub('kiro_crew.secrets.vault', SecretVault=object)
    stub('kiro_crew.config', KiroCrewConfig=SimpleNamespace(load=lambda: SimpleNamespace(agent=SimpleNamespace(unified_env={'ANTHROPIC_API_KEY': 'secret://other'}))))
    def resolve(mapping, home, **kwargs):
        assert mapping == {'OPENAI_API_KEY': 'secret://fixture'}
        return {'OPENAI_API_KEY': 'PRIVATE-VAULT-KEY'}, []
    stub('kiro_crew.mcp_gateway.secret_uri', resolve_secret_uris=resolve)
    async def probe(profile, *, credentials, home):
        assert credentials == {'OPENAI_API_KEY': 'PRIVATE-VAULT-KEY'}
        return result_record(profile['route'], profile['model'], code='ok', latency_ms=1,
                             identifier=profile['id'], kind='connection_test')
    monkeypatch.setattr(probes, 'run_connection_test', probe)
    assert _bridge_main() == 0
    output = capsys.readouterr().out
    assert json.loads(output)['result']['status'] == 'success'
    assert 'PRIVATE-VAULT-KEY' not in output


def test_owner_confirmation_api_preserves_explicit_consent_and_hides_nonce(server):
    import asyncio
    import time
    from kiro_unified.hook_confirmations import request_confirmation, list_pending
    home = server[1].home
    outcome = []
    async def queued():
        outcome.append(await request_confirmation(home, '00000000-0000-4000-8000-000000000001',
                      'preToolUse', 0, {'type': 'command', 'command': 'exit 0', 'confirm': True}, timeout=5))
    thread = threading.Thread(target=lambda: asyncio.run(queued()), daemon=True)
    thread.start()
    deadline = time.monotonic() + 3
    while not list_pending(home) and time.monotonic() < deadline:
        time.sleep(.01)
    status, body, _ = request(server, '/api/confirmations')
    assert status == 200
    pending = json.loads(body)['pending']
    assert len(pending) == 1
    assert b'nonce' not in body and b'digest' not in body
    payload = {'id': pending[0]['id'], 'approved': True}
    assert request(server, '/api/confirmations/resolve', payload=payload,
                   headers={'X-CSRF-Token': 'wrong'})[0] == 403
    assert list_pending(home)  # Reading the queue or generic auth never grants it.
    assert request(server, '/api/confirmations/resolve', payload=payload)[0] == 200
    thread.join(timeout=5)
    assert outcome == [True] and not list_pending(home)


def test_google_test_badge_expires_when_login_changes(tmp_path, monkeypatch):
    from kiro_unified.google_oauth import GoogleOAuthManager
    from kiro_unified.activity import result_record
    app = Dashboard(tmp_path / 'home', bridge=Bridge())
    app.store.save({'route': 'antigravity-oauth', 'model': 'gemini-3-test'}, app.bridge.save_key)
    connection = app.store.read()['connections'][0]
    record = result_record('antigravity-oauth', 'gemini-3-test', code='ok', latency_ms=1,
                           identifier=connection['id'], kind='connection_test', auth_binding='a'*64)
    app.activity.append(record)
    monkeypatch.setattr(GoogleOAuthManager, 'credential_binding', lambda self: 'a'*64)
    assert app.state()['connections'][0]['live_status'] == 'live_verified'
    monkeypatch.setattr(GoogleOAuthManager, 'credential_binding', lambda self: 'b'*64)
    assert app.state()['connections'][0]['live_status'] == 'live_unverified'
    monkeypatch.setattr(GoogleOAuthManager, 'credential_binding', lambda self: None)
    assert app.state()['connections'][0]['latest_test'] is None
