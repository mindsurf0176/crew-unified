"""Synthetic tests of the published host patch; no installed Crew or credentials."""
import asyncio
import hashlib
import importlib.util
import json
import os
import re
import subprocess
import sys
import types
from pathlib import Path
from types import SimpleNamespace

import pytest

ROOT = Path(__file__).resolve().parents[1]
PATCH = ROOT / 'patches/kiro-crew.patch'
SID = '00000000-0000-4000-8000-000000000001'
OTHER = '00000000-0000-4000-8000-000000000002'


def added_source(path):
    text = PATCH.read_text()
    block = text.split(f'diff --git a/{path} b/{path}\n', 1)[1].split('\ndiff --git ', 1)[0]
    assert 'new file mode' in block
    return ''.join(line[1:] + '\n' for line in block.splitlines() if line.startswith('+') and not line.startswith('+++'))


def module_from_patch(name, path):
    module = types.ModuleType(name)
    module.__file__ = str(ROOT / path)
    exec(compile(added_source(path), str(PATCH) + ':' + path, 'exec'), module.__dict__)
    return module


@pytest.fixture
def host_mirror_projection():
    """Execute the shipped projection method against synthetic upstream seams."""
    import ast
    tree = ast.parse(added_source('src/kiro_crew/providers/mirrors/unified.py'))
    cls = next(node for node in tree.body if isinstance(node, ast.ClassDef))
    method = next(node for node in cls.body if isinstance(node, ast.FunctionDef) and node.name == 'session_projection')
    projection = SimpleNamespace(servers=[], allowlist=SimpleNamespace(grants=lambda name: True),
        disabled_tools=(), disabled_servers=(), zero_tools=False, agent_spec={}, derived_spec_snapshot=None)
    namespace = dict(Any=object, Collection=list, Mapping=__import__('collections.abc', fromlist=['Mapping']).Mapping,
        SessionProjection=SimpleNamespace, CONTROL_PLANE_SERVERS=('kirocrew-core', 'kirocrew-cron'),
        session_mcp_projection=lambda *args, **kwargs: projection,
        withheld_servers=lambda restricted: frozenset({'kirocrew-guide', 'kirocrew-mate'}),
        opencode_elements=lambda elements, **kwargs: list(elements),
        is_session_bound_crew_stub=lambda stub, token: bool(token) and stub.get('bound_token') == token)
    exec(compile(ast.Module(body=[method], type_ignores=[]), 'published-unified-mirror', 'exec'), namespace)
    return lambda **kwargs: namespace['session_projection'](None, 'synthetic', **kwargs), projection


@pytest.mark.parametrize('name', ['kirocrew-core', 'kirocrew-cron'])
def test_managed_control_plane_cannot_fall_back_inside_credential_mask(host_mirror_projection, name):
    project, projection = host_mirror_projection
    projection.servers = [{'name': name, 'command': 'kirocrew', 'args': ['mcp-core'], 'env': []}]
    with pytest.raises(ValueError, match='host broker routing'):
        project()


def test_broker_projection_preserves_allowlist_and_identity_bound_limit(host_mirror_projection):
    project, projection = host_mirror_projection
    projection.allowlist.grants = lambda name: name != 'kirocrew-mate'
    stubs = [{'name': 'kirocrew-core'}, {'name': 'kirocrew-guide', 'bound_token': 'session'},
             {'name': 'kirocrew-mate', 'bound_token': 'session'}]
    result = project(stub_elements=stubs, session_token='session')
    assert [row['name'] for row in result.params['mcpServers']] == ['kirocrew-core', 'kirocrew-guide']
    result = project(stub_elements=stubs, session_token='different-session')
    assert [row['name'] for row in result.params['mcpServers']] == ['kirocrew-core']
    assert project().params['mcpServers'] == []


@pytest.fixture
def state_api():
    return module_from_patch('synthetic_unified_state', 'src/kiro_crew/acp/unified_state.py')


def trusted(tmp_path, *, side=False):
    return {'agent': {'tools': ['fs_read']}, 'cwd': str(tmp_path), 'model': 'codex-login/auto',
            'models': [], 'read_only': side, 'read_only_ceiling': side, 'reasoning_effort': ''}


def snapshot(state, sid=SID):
    return {'session_id': sid, 'cwd': state['cwd'], 'model': state['model'],
            'read_only': state['read_only'], 'read_only_ceiling': state['read_only_ceiling'],
            'reasoning_effort': state['reasoning_effort'], 'history': [{'role': 'user', 'content': 'synthetic'}]}


def test_binding_ties_first_uuid_and_restore_is_host_requested(state_api, tmp_path):
    registry = state_api.StateBindings()
    first, side = trusted(tmp_path), trusted(tmp_path, side=True)
    a, b = registry.issue(first), registry.issue(side)
    assert registry.resolve(state_api.SAVE_METHOD, {'sessionId': SID, 'binding': a}) is first
    with pytest.raises(ValueError):
        registry.resolve(state_api.SAVE_METHOD, {'sessionId': SID, 'binding': b})
    with pytest.raises(ValueError):
        registry.resolve(state_api.SAVE_METHOD, {'sessionId': OTHER, 'binding': a})
    with pytest.raises(ValueError):
        registry.resolve(state_api.LOAD_METHOD, {'sessionId': SID, 'binding': a})
    registry.release(first)
    with pytest.raises(ValueError):
        registry.resolve(state_api.SAVE_METHOD, {'sessionId': SID, 'binding': a})
    restored = trusted(tmp_path, side=True)
    token = registry.issue(restored, restore_session_id=SID)
    assert registry.resolve(state_api.LOAD_METHOD, {'sessionId': SID, 'binding': token}) is restored
    with pytest.raises(ValueError):
        registry.resolve(state_api.LOAD_METHOD, {'sessionId': OTHER, 'binding': token})


@pytest.mark.parametrize('sid', ['../escape', '/absolute', SID.upper(), None, 'not-uuid'])
def test_state_ids_cannot_supply_paths(state_api, sid):
    # The all-digit SID is unchanged by upper(); use a real alphabetic UUID there.
    if sid == SID:
        sid = 'ABCDEFAB-0000-4000-8000-000000000001'
    with pytest.raises(ValueError):
        state_api.session_uuid(sid)


def test_private_store_survives_eviction_and_merges_side_ceiling(state_api, tmp_path):
    home = tmp_path / 'crew'; home.mkdir()
    state = trusted(tmp_path)
    store = state_api.StateStore(home)
    store.save(SID, snapshot(state), state)
    target = home / 'auth-store-staging/unified-sessions' / (SID + '.json')
    if os.name == 'posix':
        assert target.stat().st_mode & 0o777 == 0o600
        assert target.parent.stat().st_mode & 0o777 == 0o700
        assert target.parent.parent.stat().st_mode & 0o777 == 0o700
    else:
        from kiro_unified.private_storage import read_private
        assert read_private(target, max_bytes=state_api.MAX_STATE_BYTES)
    saved = target.read_bytes()
    # New runtime object, explicitly restored from a more restrictive current context.
    side = trusted(tmp_path, side=True)
    restored = state_api.StateStore(home).load(SID, side)
    assert restored['read_only'] is restored['read_only_ceiling'] is True
    assert target.read_bytes() == saved
    assert set(restored) == set(snapshot(state))
    assert 'agent' not in restored and 'binding' not in restored


def test_fresh_binding_cannot_replace_old_snapshot_after_release(state_api, tmp_path):
    home = tmp_path / 'crew'; home.mkdir()
    registry = state_api.StateBindings(); store = state_api.StateStore(home)
    first = trusted(tmp_path)
    a = registry.issue(first)
    registry.resolve(state_api.SAVE_METHOD, {'sessionId': SID, 'binding': a})
    store.save(SID, snapshot(first), first)
    target = home / 'auth-store-staging/unified-sessions' / (SID + '.json')
    before = target.read_bytes()
    registry.release(first)
    side = trusted(tmp_path / 'different-workspace', side=True)
    b = registry.issue(side)
    registry.resolve(state_api.SAVE_METHOD, {'sessionId': SID, 'binding': b})
    with pytest.raises(ValueError, match='cannot replace'):
        store.save(SID, snapshot(side), side)
    assert target.read_bytes() == before
    # A second process/registry cannot claim it either, not just the first registry.
    fresh = trusted(tmp_path)
    with pytest.raises(ValueError, match='cannot replace'):
        state_api.StateStore(home).save(SID, snapshot(fresh), fresh)
    assert target.read_bytes() == before


def test_initial_publication_refuses_racing_existing_name(state_api, tmp_path, monkeypatch):
    home = tmp_path / 'crew'; home.mkdir()
    store = state_api.StateStore(home); state = trusted(tmp_path)
    if os.name == 'nt':
        import kiro_unified.private_storage as storage
        real_create = storage.create_private
        def race_create(target, data, **kwargs):
            real_create(target, b'previous snapshot', **kwargs)
            return real_create(target, data, **kwargs)
        monkeypatch.setattr(storage, 'create_private', race_create)
        with pytest.raises(ValueError, match='cannot replace'):
            store.save(SID, snapshot(state), state)
        target = home / 'auth-store-staging/unified-sessions' / (SID + '.json')
        assert target.read_bytes() == b'previous snapshot'
        assert list(target.parent.glob('*.tmp')) == []
        return
    real_link = os.link
    def race(source, destination, **kwargs):
        fd = os.open(destination, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600, dir_fd=kwargs['dst_dir_fd'])
        with os.fdopen(fd, 'wb') as stream:stream.write(b'previous snapshot')
        return real_link(source, destination, **kwargs)
    monkeypatch.setattr(state_api.os, 'link', race)
    with pytest.raises(ValueError, match='cannot replace'):
        store.save(SID, snapshot(state), state)
    target = home / 'auth-store-staging/unified-sessions' / (SID + '.json')
    assert target.read_bytes() == b'previous snapshot'
    assert list(target.parent.glob('*.tmp')) == []


@pytest.mark.parametrize('kind', ['directory-symlink', 'file-symlink', 'hardlink', 'wide-mode', 'oversize'])
def test_store_refuses_unsafe_namespace_and_inodes(state_api, tmp_path, kind):
    if os.name == 'nt' and kind == 'wide-mode':
        pytest.skip('POSIX mode-bit widening; native DACL checks covered by private storage tests')
    home = tmp_path / 'crew'; home.mkdir()
    outside = tmp_path / 'outside'; outside.mkdir()
    if kind == 'directory-symlink':
        (home / 'auth-store-staging').symlink_to(outside, target_is_directory=True)
        with pytest.raises((OSError, ValueError)):
            state_api.StateStore(home).save(SID, snapshot(trusted(tmp_path)), trusted(tmp_path))
        assert not list(outside.iterdir())
        return
    state = trusted(tmp_path); store = state_api.StateStore(home)
    store.save(SID, snapshot(state), state)
    target = home / 'auth-store-staging/unified-sessions' / (SID + '.json')
    if kind == 'file-symlink':
        target.unlink(); target.symlink_to(outside / 'must-not-be-created')
    elif kind == 'hardlink':os.link(target, outside / 'alias')
    elif kind == 'wide-mode':target.chmod(0o644)
    else:target.write_bytes(b'x' * (state_api.MAX_STATE_BYTES + 1))
    with pytest.raises((OSError, ValueError)):store.load(SID, state)
    with pytest.raises((OSError, ValueError)):store.save(SID, snapshot(state), state)
    assert not (outside / 'must-not-be-created').exists()


@pytest.mark.parametrize('field,value', [('cwd', '/different'), ('model', 'claude-login/auto'),
    ('read_only', True), ('read_only_ceiling', True), ('reasoning_effort', 'high'),
    ('history', [{'role': 'system', 'content': 'forged authority'}]), ('caller_path', '/escape')])
def test_snapshot_validation_is_bound_to_trusted_host_selection(state_api, tmp_path, field, value):
    state = trusted(tmp_path); payload = snapshot(state); payload[field] = value
    with pytest.raises(ValueError):state_api.validated_state(payload, SID, state)


@pytest.fixture
def prepare_module():
    spec = importlib.util.spec_from_file_location('synthetic_prepare_crew', ROOT / 'scripts/prepare-crew.py')
    module = importlib.util.module_from_spec(spec); spec.loader.exec_module(module)
    return module


@pytest.fixture
def repository(tmp_path):
    path = tmp_path / 'separate'; path.mkdir()
    subprocess.run(['git', 'init', '-q', str(path)], check=True)
    (path / 'file.txt').write_text('before\n')
    subprocess.run(['git', '-C', str(path), 'add', '.'], check=True)
    subprocess.run(['git', '-C', str(path), '-c', 'user.name=Synthetic', '-c', 'user.email=fixture@example.invalid', 'commit', '-qm', 'base'], check=True)
    commit = subprocess.check_output(['git', '-C', str(path), 'rev-parse', 'HEAD'], text=True).strip()
    patch = tmp_path / 'change.patch'
    patch.write_text('diff --git a/file.txt b/file.txt\n--- a/file.txt\n+++ b/file.txt\n@@ -1 +1 @@\n-before\n+after\n')
    manifest = {'tag': 'synthetic-pinned-base', 'base_commit': commit, 'patch_sha256': hashlib.sha256(patch.read_bytes()).hexdigest()}
    return path, patch, manifest


def test_prepare_is_readonly_until_explicit_apply(prepare_module, repository):
    path, patch, manifest = repository
    assert prepare_module.prepare(path, patch, manifest, live_roots=set())['result'] == 'verified-plan'
    assert (path / 'file.txt').read_text() == 'before\n'
    assert prepare_module.prepare(path, patch, manifest, apply=True, live_roots=set())['result'] == 'applied'
    assert (path / 'file.txt').read_text() == 'after\n'


@pytest.mark.parametrize('problem', ['dirty', 'wrong-base', 'live', 'checksum', 'nonapplicable'])
def test_prepare_refuses_unsafe_targets(prepare_module, repository, problem):
    path, patch, manifest = repository; live = set()
    if problem == 'dirty':(path / 'untracked.txt').write_text('preserve')
    elif problem == 'wrong-base':manifest['base_commit'] = '0' * 40
    elif problem == 'live':live.add(path)
    elif problem == 'checksum':patch.write_text(patch.read_text() + '\n')
    else:
        patch.write_text(patch.read_text().replace('-before', '-nonexistent'))
        manifest['patch_sha256'] = hashlib.sha256(patch.read_bytes()).hexdigest()
    with pytest.raises(ValueError):prepare_module.prepare(path, patch, manifest, apply=True, live_roots=live)
    assert (path / 'file.txt').read_text() == 'before\n'


def test_published_patch_matches_manifest_and_has_no_private_launchers():
    manifest = json.loads((ROOT / 'integrations/kiro-crew/manifest.json').read_text())
    data = PATCH.read_bytes()
    assert hashlib.sha256(data).hexdigest() == manifest['patch_sha256']
    for private_path in (rb'/Users/[^/\s]+', rb'/Volumes/[^/\s]+'):
        assert re.search(private_path, data) is None
    assert b'/Applications/KiroCrew.app' not in data
    assert b'70A149BB-89E8' not in data
    assert b'scripts/run-unified-host.py' not in data


@pytest.fixture
def host_harness(monkeypatch, state_api, tmp_path):
    """Load the exact patched host strategy with synthetic lower-layer contracts."""
    packages = ['kiro_crew', 'kiro_crew.acp', 'kiro_crew.acp.harness', 'kiro_crew.config']
    for name in packages:
        module = types.ModuleType(name); module.__path__ = []
        monkeypatch.setitem(sys.modules, name, module)
    def stub(name, **attributes):
        module = types.ModuleType(name); module.__dict__.update(attributes)
        monkeypatch.setitem(sys.modules, name, module)
        return module
    stub('kiro_crew.acp.harness._common', MembershipHarness=object)
    stub('kiro_crew.acp.harness.base', **{name: SimpleNamespace for name in [
        'NotificationAliases', 'SessionExtras', 'SpawnContext', 'SpawnPlan', 'TeardownPolicy']})
    stub('kiro_crew.acp.types', ACP_BACKEND_UNIFIED='unified', METHOD_SESSION_CLOSE='session/close', METHOD_SESSION_UPDATE='session/update')
    monkeypatch.setitem(sys.modules, 'kiro_crew.acp.unified_state', state_api)
    config = SimpleNamespace(agent=SimpleNamespace(unified_models=[], reasoning_effort=''))
    sys.modules['kiro_crew.config'].KiroCrewConfig = SimpleNamespace(load=lambda: config)
    home = tmp_path / 'crew'; home.mkdir()
    stub('kiro_crew.config.paths', config_dir=lambda: home)
    stub('kiro_crew.acp.unified_inference', infer=lambda *args, **kwargs: None)
    return module_from_patch('synthetic_unified_harness', 'src/kiro_crew/acp/harness/unified.py').UnifiedHarness(), home


def test_oauth_client_secret_stays_in_host_not_runtime_env(host_harness):
    harness, _ = host_harness
    env = {'CREW_UNIFIED_GOOGLE_CLIENT_SECRET': 'SYNTHETIC-ONLY',
           'OPENAI_API_KEY': 'SYNTHETIC-ONLY', 'GOOGLE_API_KEY': 'SYNTHETIC-ONLY',
           'CREW_UNIFIED_GOOGLE_CLIENT_ID': 'public-registration', 'PATH': 'safe'}
    harness.apply_spawn_env(env)
    assert env == {'CREW_UNIFIED_GOOGLE_CLIENT_ID': 'public-registration', 'PATH': 'safe',
                   'KIRO_UNIFIED_REQUIRE_BROKER': '1', 'PYTHONDONTWRITEBYTECODE': '1'}


def test_oauth_state_roundtrip_uses_explicit_host_selected_gemini_model(state_api, tmp_path):
    state = trusted(tmp_path)
    state['model'] = 'antigravity-oauth/gemini-3.8-flash-low'
    value = state_api.validated_state(snapshot(state), SID, state)
    assert value['model'] == state['model']
    assert state_api.validated_state(value, SID, state, loading=True)['model'] == state['model']


@pytest.mark.parametrize('native', ['auto', 'claude-sonnet-4', 'gpt-5', 'models/gemini-2.5-pro'])
def test_oauth_saved_state_refuses_non_gemini_or_implicit_models(state_api, tmp_path, native):
    state = trusted(tmp_path)
    state['model'] = 'antigravity-oauth/' + native
    with pytest.raises(ValueError):
        state_api.validated_state(snapshot(state), SID, state)


@pytest.mark.asyncio
async def test_oauth_host_inference_returns_decision_without_tool_executor(monkeypatch, tmp_path):
    from kiro_unified import providers
    module = module_from_patch('synthetic_oauth_inference', 'src/kiro_crew/acp/unified_inference.py')
    monkeypatch.setattr(module, '_credentials', lambda: pytest.fail('Separate OAuth must not read API-key Vault entries'))
    calls = []
    class SyntheticProvider:
        async def generate(self, messages, tools, **kwargs):
            calls.append((messages, tools, kwargs))
            return providers.Action(text='Synthetic decision only')
    def factory(route, *, credentials):
        assert route == 'antigravity-oauth' and credentials == {}
        return SyntheticProvider()
    monkeypatch.setattr(providers, 'make_provider', factory)
    model = 'antigravity-oauth/gemini-3.8-flash-low'
    payload = {'model': model, 'cwd': str(tmp_path),
               'messages': [{'role': 'user', 'content': 'synthetic'}], 'tools': []}
    result = await module.infer(payload, model=model, cwd=str(tmp_path))
    assert result['text'] == 'Synthetic decision only' and len(calls) == 1
    assert calls[0][2] == {'model': 'gemini-3.8-flash-low', 'cwd': str(tmp_path)}


@pytest.mark.asyncio
async def test_oauth_host_rejects_implicit_model_before_credentials(monkeypatch, tmp_path):
    module = module_from_patch('synthetic_oauth_bad_model', 'src/kiro_crew/acp/unified_inference.py')
    monkeypatch.setattr(module, '_credentials', lambda: pytest.fail('Credentials must not be resolved'))
    model = 'antigravity-oauth/auto'
    payload = {'model': model, 'cwd': str(tmp_path),
               'messages': [{'role': 'user', 'content': 'synthetic'}], 'tools': []}
    with pytest.raises(ValueError):
        await module.infer(payload, model=model, cwd=str(tmp_path))


@pytest.mark.asyncio
async def test_host_early_save_then_eviction_and_explicit_side_restore(host_harness, tmp_path):
    harness, home = host_harness
    state = await harness.prepare_session(work_dir=tmp_path, agent='fixture', model='auto')
    await harness.adopt_session_spec(state, {'name': 'fixture', 'tools': ['fs_read']})
    binding = harness.session_meta(state, [])['kiro_unified']['state_binding']
    params = {'sessionId': SID, 'binding': binding, 'state': snapshot(state)}
    context = harness.host_request_context(params, method='_kiro_unified/state/save')
    assert await harness.answer_payload_request('_kiro_unified/state/save', params, request_context=context) == {'ok': True}
    await harness.after_session_start(state, SID, {})
    target = home / 'auth-store-staging/unified-sessions' / (SID + '.json')
    before = target.read_bytes()
    await harness.end_session(state)
    assert not harness._state_bindings.tokens and not harness._states
    restored = await harness.prepare_session(work_dir=tmp_path, agent='fixture', model='auto',
        options={'side_read_only': True}, restore_session_id=SID)
    await harness.adopt_session_spec(restored, {'name': 'new-host-spec', 'tools': ['fs_read']})
    token = harness.session_meta(restored, [])['kiro_unified']['state_binding']
    load = {'sessionId': SID, 'binding': token}
    context = harness.host_request_context(load, method='_kiro_unified/state/load')
    response = await harness.answer_payload_request('_kiro_unified/state/load', load, request_context=context)
    assert response['state']['read_only_ceiling'] is True
    assert restored['agent']['name'] == 'new-host-spec'
    assert target.read_bytes() == before
    # A resumed side save cannot rewrite history while dropping its ceiling.
    bad = dict(response['state'], read_only=False, read_only_ceiling=False)
    with pytest.raises(ValueError):
        await harness.answer_payload_request('_kiro_unified/state/save', dict(load, state=bad))
    assert target.read_bytes() == before
    await harness.end_session(restored)


@pytest.mark.asyncio
async def test_pending_save_cancel_and_bad_binding_never_persist(host_harness, tmp_path):
    harness, home = host_harness
    state = await harness.prepare_session(work_dir=tmp_path, agent='fixture', model='auto')
    await harness.adopt_session_spec(state, {'tools': []})
    token = harness.session_meta(state, [])['kiro_unified']['state_binding']
    params = {'sessionId': SID, 'binding': token, 'state': snapshot(state)}
    context = harness.host_request_context(params, method='_kiro_unified/state/save')
    assert harness.take_session_frame(None, SimpleNamespace(method='_kiro_unified/cancel', params={'sessionId': SID}))
    with pytest.raises(asyncio.CancelledError):
        await harness.answer_payload_request('_kiro_unified/state/save', params, request_context=context)
    bad = dict(params, binding='not-the-host-token')
    with pytest.raises(ValueError):
        await harness.answer_payload_request('_kiro_unified/state/save', bad)
    assert not list(home.rglob('*.json'))
    await harness.end_session(state)


@pytest.mark.asyncio
async def test_windows_host_refuses_missing_upstream_sandbox(host_harness, monkeypatch):
    harness, _home = host_harness
    client = types.ModuleType('kiro_crew.acp.client')
    launch = types.ModuleType('kiro_crew.acp.launch')
    def must_not_resolve(*args):
        raise AssertionError('unsafe host launch attempted')
    launch._resolve_self_served_bin = must_not_resolve
    errors = types.ModuleType('kiro_crew.acp.session_handle')
    errors.AcpRuntimeError = RuntimeError
    monkeypatch.setitem(sys.modules, client.__name__, client)
    monkeypatch.setitem(sys.modules, launch.__name__, launch)
    monkeypatch.setitem(sys.modules, errors.__name__, errors)
    monkeypatch.setitem(harness.resolve_spawn.__func__.__globals__, 'os', SimpleNamespace(name='nt'))
    with pytest.raises(RuntimeError, match='credential-isolation sandbox'):
        await harness.resolve_spawn(SimpleNamespace(sandbox_mode='off'))


def test_published_global_mcp_reader_respects_explicit_agent_home(tmp_path, monkeypatch):
    """Exercise the shipped reader expression with a real competing HOME file.

    Full patched-Crew import/source merge is additionally exercised by the fresh
    installation acceptance proof; this source-contract test needs no Crew deps.
    """
    import ast
    real_home = tmp_path / 'operator'
    operator_registry = real_home / '.kiro/settings/mcp.json'
    operator_registry.parent.mkdir(parents=True)
    operator_registry.write_text(json.dumps({'mcpServers': {'operator-only': {'command': 'unused'}}}))
    private_home = tmp_path / 'isolated/kiro'
    private_registry = private_home / 'settings/mcp.json'
    private_registry.parent.mkdir(parents=True)
    private_registry.write_text(json.dumps({'mcpServers': {'isolated-only': {'command': 'unused'}}}))
    monkeypatch.setenv('HOME', str(real_home))
    monkeypatch.setenv('KIRO_HOME', str(private_home))
    original = operator_registry.read_bytes()
    block = PATCH.read_text(encoding='utf-8').split('diff --git a/src/kiro_crew/agent.py b/src/kiro_crew/agent.py\n', 1)[1].split('\ndiff --git ', 1)[0]
    expression = next(line[1:] for line in block.splitlines() if line.startswith('+_KIRO_MCP_JSON = '))
    namespace = {'Path': Path, 'kiro_home': lambda: Path(os.environ['KIRO_HOME'])}
    exec(compile(ast.parse(expression), 'published-agent-registry-reader', 'exec'), namespace)
    assert namespace['_KIRO_MCP_JSON'] == private_registry
    assert set(json.loads(namespace['_KIRO_MCP_JSON'].read_text())['mcpServers']) == {'isolated-only'}
    assert operator_registry.read_bytes() == original
