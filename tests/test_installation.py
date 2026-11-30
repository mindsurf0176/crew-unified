"""Isolated setup/rollback tests: never touch an installed Crew or provider account."""
import copy
import json
import os
from pathlib import Path
from types import SimpleNamespace
import zipfile
import tempfile

import pytest

from kiro_unified import installer
from kiro_unified.installer_host import change_fields, restore_fields
from kiro_unified.private_storage import private_directory, read_private, write_private, create_private


@pytest.fixture
def tmp_path(tmp_path):
    # Unix sockets are real bounded paths; use short isolated fixture homes.
    if os.name == 'nt':
        yield tmp_path
        return
    base = Path(os.environ.get('CREW_UNIFIED_TEST_TMPDIR', '/tmp'))
    with tempfile.TemporaryDirectory(prefix='cui-', dir=base) as directory:
        yield Path(directory).resolve()


def test_plan_is_read_only_and_names_exact_pin(tmp_path):
    root = tmp_path / 'new-install'
    plan = installer.installation_plan(root, model='openai-api/example-model')
    assert not root.exists()
    assert plan['installed'] is False
    assert len(plan['base_commit']) == 40
    assert len(plan['patch_sha256']) == 64
    assert plan['home'] == str(root / 'home')


def test_existing_files_and_symlinks_are_never_adopted(tmp_path):
    root = tmp_path / 'existing'; root.mkdir(); (root / 'work.txt').write_text('keep')
    with pytest.raises(installer.InstallError, match='absent or empty'):
        installer.installation_plan(root)
    link = tmp_path / 'redirect'
    try:
        link.symlink_to(root, target_is_directory=True)
    except OSError:
        pytest.skip('This Windows user cannot create symbolic links')
    with pytest.raises(installer.InstallError, match='real directories'):
        installer.installation_plan(link)
    assert (root / 'work.txt').read_text() == 'keep'


def test_changed_root_after_plan_is_refused_before_commands(tmp_path, monkeypatch):
    if os.name == 'nt':
        pytest.skip('Full native Windows host is refused separately')
    root = tmp_path / 'new'
    plan = installer.installation_plan(root, model='anthropic-api/example')
    root.mkdir(); (root / 'new-file').write_text('keep')
    with pytest.raises(installer.InstallError, match='changed after planning'):
        installer.install(plan, run=lambda *a, **kw: pytest.fail('No commands before refusal'))


def test_config_rollback_preserves_other_fields_and_user_changes():
    original = {'theme': 'dark', 'agent': {'acp_backend': 'old', 'model': 'old-model', 'prompt': 'user'}}
    current, before = change_fields(copy.deepcopy(original), {'acp_backend': 'unified', 'model': 'openai-api/example'})
    current['agent']['model'] = 'user-chosen-model'
    current['agent']['temperature'] = 0.5
    current['theme'] = 'light'
    restored, fields, kept = restore_fields(current, before, {'acp_backend': 'unified', 'model': 'openai-api/example'})
    assert fields == ['acp_backend'] and kept == ['model']
    assert restored['agent'] == {'acp_backend': 'old', 'model': 'user-chosen-model', 'prompt': 'user', 'temperature': 0.5}
    assert restored['theme'] == 'light'


def test_config_rollback_removes_only_fields_that_setup_introduced():
    config, before = change_fields({'agent': {'custom': True}}, {'model': 'gemini-api/example'})
    result, fields, kept = restore_fields(config, before, {'model': 'gemini-api/example'})
    assert result == {'agent': {'custom': True}}
    assert fields == ['model'] and not kept


def test_native_windows_install_refuses_before_any_files(tmp_path, monkeypatch):
    plan = installer.installation_plan(tmp_path / 'new', model='openai-api/example')
    monkeypatch.setattr(installer, 'os', SimpleNamespace(name='nt'))
    with pytest.raises(installer.InstallError, match='setup --wsl'):
        installer.install(plan)
    assert not (tmp_path / 'new').exists()


def test_wsl_plan_is_read_only_and_refuses_shell_syntax_or_windows_mount():
    plan = installer.wsl_setup(distro='Ubuntu-24.04', linux_root='/home/user/crew', model='gemini-api/example', install_requested=False)
    assert plan['platform'] == 'WSL2' and plan['installed'] is False
    for distro, root in [('Ubuntu; echo BAD', '/home/user/crew'), ('Ubuntu', '/mnt/c/crew'), ('Ubuntu', 'C:\\crew')]:
        with pytest.raises(installer.InstallError):
            installer.wsl_setup(distro=distro, linux_root=root, model='gemini-api/example', install_requested=False)


def test_local_wheel_carries_entrypoints_patch_and_notices(tmp_path):
    wheel = installer._own_wheel(tmp_path)
    with zipfile.ZipFile(wheel) as archive:
        names = archive.namelist()
        assert 'kiro_unified/installer.py' in names
        assert 'kiro_unified/_integration/kiro-crew.patch' in names
        assert any(name.endswith('/licenses/LICENSE') for name in names)
        assert any(name.endswith('/licenses/third_party/codex/LICENSE') for name in names)
        assert any(name.endswith('/entry_points.txt') for name in names)
        assert all(not name.startswith('/') and '..' not in Path(name).parts for name in names)


@pytest.mark.skipif(os.name == 'nt', reason='Complete native Windows host is intentionally refused')
def test_isolated_install_executes_pinned_steps_and_writes_launchers(tmp_path, monkeypatch):
    root = tmp_path / 'new'; home = tmp_path / 'separate-home'
    plan = installer.installation_plan(root, home=home, model='openai-api/example')
    calls = []
    monkeypatch.setattr(installer.shutil, 'which', lambda value: '/tools/' + value)
    monkeypatch.setattr(installer, '_own_wheel', lambda path: path / 'product.whl')
    for name in ('OPENAI_API_KEY', 'GITHUB_TOKEN', 'NODE_OPTIONS', 'PYTHONHOME', 'PIP_EXTRA_INDEX_URL'):
        monkeypatch.setenv(name, 'synthetic-never-embed')
    def run(argv, **kwargs):
        calls.append(argv)
        assert all(name not in kwargs['env'] for name in ('OPENAI_API_KEY', 'GITHUB_TOKEN', 'NODE_OPTIONS', 'PYTHONHOME', 'PIP_EXTRA_INDEX_URL'))
        assert kwargs['env']['HOME'] == str(root / 'build-home')
        if argv == ['node', '--version']:
            return SimpleNamespace(stdout='v22.12.0\n', returncode=0)
        if argv[-2:] == ['rev-parse', 'HEAD']:
            return SimpleNamespace(stdout=plan['base_commit'] + '\n', returncode=0)
        return SimpleNamespace(stdout='', returncode=0)
    def json_call(python, operation, request, **kwargs):
        calls.append([operation])
        assert kwargs['env']['KIROCREW_HOME'] == str(home)
        assert all(name not in kwargs['env'] for name in ('OPENAI_API_KEY', 'GITHUB_TOKEN', 'NODE_OPTIONS', 'PYTHONHOME', 'PIP_EXTRA_INDEX_URL'))
        if operation == 'configure':
            private_directory(home / 'auth-store-staging/crew-unified-setup')
            return {'ok': True, 'rollback_record': request['rollback_record']}
        return {'ok': True}
    result = installer.install(plan, run=run, json_call=json_call)
    assert result['installed'] is True
    assert any('fetch' in argv and plan['base_commit'] in argv for argv in calls)
    assert calls.index(['preflight']) < calls.index(['configure'])
    assert any(argv[-2:] == ['run', 'build'] for argv in calls)
    script = (root / 'bin/start-crew').read_text()
    dashboard = (root / 'bin/dashboard').read_text()
    assert 'synthetic-never-embed' not in script + dashboard
    assert '--no-tunnel' in script and '--port auto' in script and 'KIRO_UNIFIED_CREW_PYTHON' in dashboard
    state = json.loads(read_private(root / 'installation.json'))
    assert state['phase'] == 'installed'


def test_rollback_retains_source_and_uses_recorded_home(tmp_path):
    root = private_directory(tmp_path / 'install')
    home = tmp_path / 'home'
    (root / 'crew-source').mkdir()
    sentinel = root / 'crew-source/user-file'; sentinel.write_text('keep')
    write_private(root / 'installation.json', json.dumps({'root': str(root), 'home': str(home), 'phase': 'installed',
                                                       'rollback_record': str(home / 'private-record')}).encode())
    def call(python, operation, request, **kwargs):
        assert operation == 'rollback' and request['home'] == str(home)
        return {'ok': True, 'restored_fields': ['model'], 'preserved_changed_fields': ['sandbox']}
    result = installer.rollback(root, json_call=call)
    assert result['rolled_back'] and sentinel.read_text() == 'keep'
    assert json.loads(read_private(root / 'installation.json'))['phase'] == 'rolled-back'


def test_uninstall_removes_only_unchanged_owned_launchers(tmp_path):
    import hashlib
    root = private_directory(tmp_path / 'install')
    private_directory(root / 'bin')
    old = root / 'bin/start-crew'; old.write_bytes(b'owned')
    changed = root / 'bin/dashboard'; changed.write_bytes(b'user modified')
    state = {'root': str(root), 'phase': 'rolled-back', 'launcher_hashes': {
        str(old): hashlib.sha256(b'owned').hexdigest(), str(changed): hashlib.sha256(b'original').hexdigest()}}
    write_private(root / 'installation.json', json.dumps(state).encode())
    result = installer.uninstall(root)
    assert result['uninstalled'] and not old.exists()
    assert changed.read_bytes() == b'user modified'
    assert result['preserved_modified_launchers'] == [str(changed)]


def test_crash_after_config_commit_is_recoverable_and_keeps_later_user_edits(tmp_path, monkeypatch):
    import sys
    from kiro_unified import installer_host
    root = private_directory(tmp_path / 'install')
    home = private_directory(tmp_path / 'home')
    config_path = home / 'config.json'
    config_path.write_text(json.dumps({'agent': {'acp_backend': 'old', 'model': 'old'}, 'theme': 'dark'}))
    def locked_update(path, *, mutate, **kwargs):
        value = mutate(json.loads(path.read_text()))
        path.write_text(json.dumps(value))
        return value
    monkeypatch.setitem(sys.modules, 'kiro_crew.config.loader_document', SimpleNamespace(update_config_locked=locked_update))
    harness = SimpleNamespace(_runtime_paths=lambda: (root / 'source', root / 'venv'))
    monkeypatch.setitem(sys.modules, 'kiro_crew.acp.harness.unified', SimpleNamespace(UnifiedHarness=harness))
    record = home / 'auth-store-staging/crew-unified-setup' / ('rollback-' + 'a'*32 + '.json')
    write_private(root / 'installation.json', json.dumps({'root': str(root), 'home': str(home),
                                                       'phase': 'configuring', 'rollback_record': str(record)}).encode())
    real_create = installer_host.create_private
    def fail_after_commit(path, data, **kwargs):
        if path.name == 'live_target.json':
            raise OSError('Synthetic crash after config commit')
        return real_create(path, data, **kwargs)
    monkeypatch.setattr(installer_host, 'create_private', fail_after_commit)
    with pytest.raises(OSError, match='after config commit'):
        installer_host.configure(home, root, 'openai-api/example', None, record_path=record)
    assert json.loads(config_path.read_text())['agent']['acp_backend'] == 'unified'
    assert record.is_file()
    user_change = json.loads(config_path.read_text())
    user_change['theme'] = 'light'
    user_change['agent']['model'] = 'user-selected-model'
    config_path.write_text(json.dumps(user_change))
    def recovery(python, operation, request, **kwargs):
        assert operation == 'rollback'
        return installer_host.rollback(home, Path(request['rollback_record']))
    result = installer.rollback(root, json_call=recovery)
    restored = json.loads(config_path.read_text())
    assert result['rolled_back'] and 'model' in result['preserved_changed_fields']
    assert restored['agent']['acp_backend'] == 'old'
    assert restored['agent']['model'] == 'user-selected-model' and restored['theme'] == 'light'


def test_pending_transaction_without_journal_does_not_touch_config(tmp_path, monkeypatch):
    import sys
    from kiro_unified import installer_host
    home = private_directory(tmp_path / 'home')
    monkeypatch.setitem(sys.modules, 'kiro_crew.config.loader_document', SimpleNamespace(update_config_locked=lambda *a, **kw: pytest.fail('No mutation without journal')))
    record = home / 'auth-store-staging/crew-unified-setup/rollback-missing.json'
    result = installer_host.rollback(home, record)
    assert result['ok'] and result['restored_fields'] == []
    assert not (home / 'config.json').exists()


def test_wsl_bootstrap_uses_fixed_argv_and_scrubbed_environment(tmp_path, monkeypatch):
    import ast
    monkeypatch.setattr(installer, 'os', SimpleNamespace(name='nt'))
    monkeypatch.setenv('OPENAI_API_KEY', 'synthetic-no-inherit')
    monkeypatch.setenv('WSLENV', 'OPENAI_API_KEY/u')
    monkeypatch.setenv('KIRO_UNIFIED_SCRATCH', str(tmp_path))
    monkeypatch.setattr(installer, 'os', SimpleNamespace(name='nt', environ=os.environ))
    # Simulate import from an installed site-packages, with no source pyproject.
    monkeypatch.setattr(installer, '__file__', str(tmp_path / 'site-packages/kiro_unified/installer.py'))
    def own_wheel(staging):
        wheel = staging / 'crew_unified-test-py3-none-any.whl'
        create_private(wheel, b'synthetic-wheel')
        return wheel
    monkeypatch.setattr(installer, '_own_wheel', own_wheel)
    calls = []
    def output(argv, **kwargs):
        assert 'OPENAI_API_KEY' not in kwargs['env'] and 'WSLENV' not in kwargs['env']
        return '6.6.1-microsoft-standard-WSL2\n' if 'uname' in argv else '/mnt/c/crew_unified-test-py3-none-any.whl\n'
    def run(argv, **kwargs):
        calls.append(argv)
        assert 'OPENAI_API_KEY' not in kwargs['env'] and 'WSLENV' not in kwargs['env']
        script = argv[argv.index('-c') + 1]
        ast.parse(script)
        assert "'--isolated'" in script and 'env=build_env' in script and 'env=launch_env' in script
        assert "'--build-codex'" in script
        return SimpleNamespace(returncode=0)
    monkeypatch.setattr(installer.subprocess, 'check_output', output)
    monkeypatch.setattr(installer.subprocess, 'run', run)
    result = installer.wsl_setup(distro='Ubuntu', linux_root='/home/user/crew', model='codex-login/auto',
                                 build_codex=True, install_requested=True)
    assert result['installed'] and calls[0][-2:] == ['1', '0']
    assert result['bootstrap_input'] == 'packaged-wheel'
    assert not list(tmp_path.glob('crew-unified-wsl-*'))


@pytest.mark.skipif(os.name == 'nt', reason='Complete host builds run inside Linux on Windows')
def test_codex_auto_build_result_is_bound_to_setup_and_launchers(tmp_path, monkeypatch):
    import sys
    root = tmp_path / 'install'
    plan = installer.installation_plan(root, build_codex=True)
    monkeypatch.setattr(installer.shutil, 'which', lambda name: '/tools/' + name)
    monkeypatch.setattr(installer, '_own_wheel', lambda folder: folder / 'product.whl')
    binary = root / 'codex-artifact/codex-inference'
    def build(actual_root, *, env, log):
        assert actual_root == root and 'OPENAI_API_KEY' not in env
        binary.parent.mkdir(); binary.write_bytes(b'synthetic')
        return binary
    monkeypatch.setitem(sys.modules, 'kiro_unified.build_codex', SimpleNamespace(build=build))
    def run(argv, **kwargs):
        if argv == ['node', '--version']:
            return SimpleNamespace(stdout='v22.12.0', returncode=0)
        return SimpleNamespace(stdout=plan['base_commit'] if argv[-2:] == ['rev-parse', 'HEAD'] else '', returncode=0)
    def call(python, operation, request, **kwargs):
        assert kwargs['env']['KIRO_CODEX_INFERENCE_BIN'] == str(binary)
        return {'ok': True, 'rollback_record': request.get('rollback_record', '')}
    result = installer.install(plan, run=run, json_call=call)
    assert result['codex_bin'] == str(binary)
    assert str(binary) in (root / 'bin/start-crew').read_text()


def test_fresh_setup_profile_is_selected_without_credentials_or_live_claim(tmp_path):
    from kiro_unified.installer_host import _seed_initial_profile
    home = private_directory(tmp_path / 'home')
    assert _seed_initial_profile(home, 'gemini-api/example-model') is True
    value = json.loads(read_private(home / 'auth-store-staging/crew-unified-dashboard/profiles.json'))
    entry = value['connections'][0]
    assert value['selected_id'] == entry['id']
    assert entry['route'] == 'gemini-api' and entry['model'] == 'example-model'
    assert 'vault_ref' not in entry and 'api_key' not in entry and 'verified' not in entry


@pytest.mark.parametrize('connections', [[], [{'id': 'owner-choice', 'route': 'claude-login', 'model': 'auto'}]])
def test_setup_keeps_existing_empty_or_nonempty_profile_bytes(tmp_path, connections):
    from kiro_unified.installer_host import _seed_initial_profile
    home = private_directory(tmp_path / 'home')
    folder = private_directory(home / 'auth-store-staging/crew-unified-dashboard')
    original = ('  ' + json.dumps({'connections': connections, 'selected_id': None}) + '\n').encode()
    create_private(folder / 'profiles.json', original)
    assert _seed_initial_profile(home, 'openai-api/example') is False
    assert (folder / 'profiles.json').read_bytes() == original


def test_host_helper_uses_isolated_python_and_protected_cwd(tmp_path, monkeypatch):
    python = tmp_path / 'venv/bin/python'
    seen = []
    def run(argv, **kwargs):
        seen.append(argv)
        assert argv == [str(python), '-I', '-m', 'kiro_unified.installer_host', 'preflight']
        assert kwargs['cwd'] == python.parent
        return SimpleNamespace(returncode=0, stdout='{"ok":true}')
    monkeypatch.setattr(installer.subprocess, 'run', run)
    assert installer._json_call(python, 'preflight', {'home': str(tmp_path / 'home')}, env={})['ok']
    assert len(seen) == 1


def test_new_runtime_kiro_settings_are_private_without_changing_parent_environment(tmp_path, monkeypatch):
    global_kiro = tmp_path / 'existing-kiro'; global_kiro.mkdir()
    (global_kiro / 'agents').mkdir(); (global_kiro / 'agents/owner.json').write_text('owner-agent')
    monkeypatch.setenv('KIRO_HOME', str(global_kiro))
    monkeypatch.setenv('KIRO_UNIFIED_GLOBAL_KIRO_HOME', '/injected/source')
    root, home = tmp_path / 'new-root', tmp_path / 'new-home'
    env = installer.setup_environment(root, home)
    assert env['KIRO_HOME'] == str(home / 'kiro')
    assert 'KIRO_UNIFIED_GLOBAL_KIRO_HOME' not in env
    assert os.environ['KIRO_HOME'] == str(global_kiro)
    assert (global_kiro / 'agents/owner.json').read_text() == 'owner-agent'
    assert not home.exists()


def test_global_mcp_reuse_is_explicit_read_reference_with_private_agent_mirror(tmp_path, monkeypatch):
    global_kiro = tmp_path / 'existing-kiro'; (global_kiro / 'settings').mkdir(parents=True)
    original = b'{"mcpServers":{"owner-server":{"command":"owner-command"}}}\n'
    (global_kiro / 'settings/mcp.json').write_bytes(original)
    monkeypatch.setenv('KIRO_HOME', str(global_kiro))
    root, home = tmp_path / 'new-root', tmp_path / 'new-home'
    default = installer.installation_plan(root, home=home, model='openai-api/example')
    assert default['global_kiro_home'] is None and default['reuse_global_mcp_settings'] is False
    chosen = installer.installation_plan(root, home=home, model='openai-api/example', reuse_global_mcp_settings=True)
    assert chosen['global_kiro_home'] == str(global_kiro.resolve()) and chosen['reuse_global_mcp_settings'] is True
    env = installer.setup_environment(root, home, global_kiro_home=chosen['global_kiro_home'])
    assert env['KIRO_HOME'] == str(home / 'kiro')
    assert env['KIRO_UNIFIED_GLOBAL_KIRO_HOME'] == str(global_kiro.resolve())
    private_directory(root / 'bin')
    scripts = installer._launch_scripts(root, home, codex_bin=None, global_kiro_home=chosen['global_kiro_home'])
    assert all('export KIRO_HOME=' in p.read_text() and 'export KIRO_UNIFIED_GLOBAL_KIRO_HOME=' in p.read_text() for p in scripts)
    assert (global_kiro / 'settings/mcp.json').read_bytes() == original
    assert os.environ['KIRO_HOME'] == str(global_kiro)
    assert not (home / 'kiro/settings/mcp.json').exists()


def test_managed_broker_defaults_are_leaf_owned_and_sharing_stays_off():
    from kiro_unified.installer_host import change_broker_fields, restore_broker_fields, MANAGED_STUBS
    config, before, applied, present = change_broker_fields({'agent': {'model': 'test'}})
    assert config['mcp_gateway'] == {'stub_servers': list(MANAGED_STUBS), 'enabled': False}
    config['mcp_gateway']['apps_enabled'] = False
    config['mcp_gateway']['custom_timeout'] = 123
    restored, fields, preserved = restore_broker_fields(config, before, applied, present)
    assert restored['mcp_gateway'] == {'apps_enabled': False, 'custom_timeout': 123}
    assert set(fields) == {'mcp_gateway.stub_servers', 'mcp_gateway.enabled'} and not preserved


def test_broker_rollback_keeps_user_changed_roster_and_sharing():
    from kiro_unified.installer_host import change_broker_fields, restore_broker_fields
    config, before, applied, present = change_broker_fields({})
    config['mcp_gateway']['stub_servers'].append('owner-added-server')
    config['mcp_gateway']['enabled'] = True
    restored, fields, preserved = restore_broker_fields(config, before, applied, present)
    assert restored['mcp_gateway']['enabled'] is True
    assert 'owner-added-server' in restored['mcp_gateway']['stub_servers']
    assert not fields and set(preserved) == {'mcp_gateway.stub_servers', 'mcp_gateway.enabled'}


def test_existing_broker_choices_and_legacy_roster_remain_effective():
    from kiro_unified.installer_host import change_broker_fields, restore_broker_fields
    original = {'mcp_gateway': {'enabled': True, 'poolable_servers': ['owner-legacy'],
                               'stub_overrides': {'owner-disabled': False}, 'apps_enabled': False}}
    config, before, applied, present = change_broker_fields(copy.deepcopy(original))
    assert 'owner-legacy' in config['mcp_gateway']['stub_servers']
    assert config['mcp_gateway']['enabled'] is True and 'enabled' not in applied
    restored, _, _ = restore_broker_fields(config, before, applied, present)
    assert restored == original


@pytest.mark.parametrize('server', ['kirocrew-core', 'kirocrew-cron', 'kirocrew-guide', 'kirocrew-mate'])
def test_managed_broker_explicit_opt_out_is_not_overwritten(server):
    from kiro_unified.installer_host import change_broker_fields, ManagedBrokerOptOut
    config = {'mcp_gateway': {'stub_servers': [], 'stub_overrides': {server: False}, 'enabled': False}}
    before = copy.deepcopy(config)
    with pytest.raises(ManagedBrokerOptOut):
        change_broker_fields(config)
    assert config == before


def test_empty_new_broker_section_removed_only_when_setup_created_it():
    from kiro_unified.installer_host import change_broker_fields, restore_broker_fields
    config, before, applied, present = change_broker_fields({})
    restored, _, _ = restore_broker_fields(config, before, applied, present)
    assert restored == {}
    config, before, applied, present = change_broker_fields({'mcp_gateway': {}})
    restored, _, _ = restore_broker_fields(config, before, applied, present)
    assert restored == {'mcp_gateway': {}}


def test_local_overlay_managed_broker_opt_out_is_preserved(tmp_path):
    from kiro_unified.installer_host import _safe_config, ManagedBrokerOptOut
    overlay = tmp_path / 'config.local.json'
    original = b'{"mcp_gateway":{"stub_overrides":{"kirocrew-core":false,"user-mcp":true}}}'
    overlay.write_bytes(original)
    with pytest.raises(ManagedBrokerOptOut):
        _safe_config(tmp_path)
    assert overlay.read_bytes() == original
    assert not (tmp_path / 'config.json').exists()


def test_unrelated_local_broker_override_remains_allowed(tmp_path):
    from kiro_unified.installer_host import _safe_config
    overlay = tmp_path / 'config.local.json'
    original = b'{"mcp_gateway":{"stub_overrides":{"user-mcp":false}}}'
    overlay.write_bytes(original)
    _safe_config(tmp_path)
    assert overlay.read_bytes() == original


def test_broker_socket_path_uses_utf8_byte_limit(monkeypatch):
    monkeypatch.setattr(installer.sys, 'platform', 'darwin')
    if os.name == 'nt':
        pytest.skip('Unix broker is executed in WSL on Windows')
    assert installer.broker_socket_path(Path('/short')) == Path('/short/m.sock')
    with pytest.raises(installer.InstallError, match='shorter absolute --home'):
        installer.broker_socket_path(Path('/' + '가' * 40))


def test_socket_leaf_rollback_preserves_owner_edits():
    from kiro_unified.installer_host import change_broker_fields, restore_broker_fields
    config, before, applied, present = change_broker_fields({}, socket_path='/private/new/m.sock')
    assert config['mcp_gateway']['socket_path'] == '/private/new/m.sock'
    config['mcp_gateway']['socket_path'] = '/owner/new.sock'
    restored, _, kept = restore_broker_fields(config, before, applied, present)
    assert restored['mcp_gateway']['socket_path'] == '/owner/new.sock'
    assert 'mcp_gateway.socket_path' in kept


def test_existing_socket_path_is_not_overwritten():
    from kiro_unified.installer_host import change_broker_fields
    config, before, applied, _ = change_broker_fields({'mcp_gateway': {'socket_path': '/owner/existing.sock'}}, socket_path='/private/new/m.sock')
    assert config['mcp_gateway']['socket_path'] == '/owner/existing.sock'
    assert 'socket_path' not in before and 'socket_path' not in applied
