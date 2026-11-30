"""Owned profile lifecycle with mocked external processes; never starts OpenCodex."""
import json
import os
from types import SimpleNamespace

import pytest

from kiro_unified import opencodex_runtime as runtime
from kiro_unified.opencodex_config import OpenCodexConfigError, connection_path, load_connection


def npm_shim(directory):
    """A standard npm wrapper with real fixture targets; none are executed."""
    binary = directory / 'ocx.cmd'
    (directory / 'node.exe').write_text('synthetic node executable, never run')
    (directory / 'ocx.mjs').write_text('// synthetic Node entrypoint, never run')
    binary.write_text('@ECHO off\n"%~dp0\\node.exe" "%~dp0\\ocx.mjs" %*\n')
    binary.chmod(0o700)
    return binary


@pytest.fixture
def profile(tmp_path):
    home=tmp_path/'crew'
    if os.name == 'nt':
        binary = npm_shim(tmp_path)
    else:
        binary = tmp_path / 'ocx'
        binary.write_text('synthetic executable, never run');binary.chmod(0o700)
    cache=tmp_path/'approved-ssd-cache'
    report=runtime.prepare_profile(home=home,port=18199,ocx_bin=binary,cache_home=cache)
    return home,binary,cache,report


def test_fresh_profile_disables_global_integrations_and_persists_cache(profile):
    home,binary,cache,report=profile
    root=connection_path(home).parent/'runtime'
    value=json.loads((root/'opencodex/config.json').read_text())
    assert value['clientIntegrations']=={'codex':False,'grok':False,'claude-desktop':False}
    assert all(value[key] is False for key in ('codexAutoStart','codexShimAutoRestore','syncResumeHistory','preferModelAliasIds','defaultModelAliases'))
    assert value['claudeCode']=={'enabled':False,'injectAgents':False,'systemEnv':False}
    assert value['tokenGuardian']['enabled'] is False
    assert value['telemetry']['decision']=='declined'
    assert value['providers']==value['combos']==value['routingProfiles']=={}
    assert value['fallback']['model'] is False and value['fallback']['provider'] is False
    assert report['cache_home']==str(cache) and not report['account_imports']
    assert load_connection(home)['api_key'] not in json.dumps(report)
    again=runtime.prepare_profile(home=home,port=18199)
    assert again['cache_home']==str(cache)
    with pytest.raises(OpenCodexConfigError,match='preserved'):
        runtime.prepare_profile(home=home,port=18200)


def test_environment_is_private_and_preserves_every_inherited_agent_marker(profile):
    home,binary,cache,_=profile
    original={'PATH':'synthetic-path','HOME':'/real-user-home','CODEX_HOME':'/real-codex',
              'OPENCODEX_HOME':'/real-opencodex','CLAUDE_CONFIG_DIR':'/real-claude',
              'GEMINI_API_KEY':'DO-NOT-INHERIT','OPENAI_API_KEY':'DO-NOT-INHERIT',
              'OPENCODEX_API_AUTH_TOKEN':'OLD-GLOBAL-KEY','NODE_OPTIONS':'unsafe-preload',
              'OCX_SERVICE':'1','HTTP_PROXY':'unsafe-proxy'}
    original.update({name:'inherited-'+name for name in runtime.AGENT_MARKERS})
    snapshot=dict(original)
    child=runtime.build_environment(home,inherited=original)
    assert all(child[name]==original[name] for name in runtime.AGENT_MARKERS)
    assert child['HOME']!=original['HOME'] and child['CODEX_HOME']!=original['CODEX_HOME']
    assert child['OCX_OWNER_REGISTRY_DIR'].startswith(str(connection_path(home).parent/'runtime'))
    assert child['XDG_CACHE_HOME']==str(cache)
    assert all(name not in child for name in ('GEMINI_API_KEY','OPENAI_API_KEY','CLAUDE_CONFIG_DIR','NODE_OPTIONS','OCX_SERVICE','HTTP_PROXY'))
    assert child['OPENCODEX_API_AUTH_TOKEN']==load_connection(home)['api_key']
    assert child['OPENCODEX_API_AUTH_TOKEN']!='OLD-GLOBAL-KEY'
    assert child['DO_NOT_TRACK']=='1' and child['OCX_TELEMETRY']=='0'
    assert original==snapshot


def test_agent_owned_child_always_remains_agent_driven(profile):
    home,*_=profile
    assert runtime.build_environment(home,inherited={})['CODEX_CI']=='1'
    assert runtime.build_environment(home,inherited={'CODEX_CI':'original'})['CODEX_CI']=='original'


def test_official_foreground_start_stop_use_same_private_identity_and_key_only_env(profile,monkeypatch):
    home,binary,cache,_=profile
    calls=[]
    monkeypatch.setattr(runtime.subprocess,'run',lambda argv,**kw:calls.append((argv,kw)) or SimpleNamespace(returncode=0))
    assert runtime.run_profile('start',home=home)==0
    assert runtime.run_profile('stop',home=home)==0
    start,stop=calls
    assert start[0][-3:]==['start','--port','18199'] and stop[0][-2:]==['stop','--json']
    assert start[1]['env']['HOME']==stop[1]['env']['HOME']
    assert start[1]['env']['OCX_OWNER_REGISTRY_DIR']==stop[1]['env']['OCX_OWNER_REGISTRY_DIR']
    key=load_connection(home)['api_key']
    assert start[1]['env']['OPENCODEX_API_AUTH_TOKEN']==key
    assert key not in str(start[0]) and key not in str(stop[0])
    assert 'input' not in start[1] and not start[1]['check']


@pytest.mark.parametrize('marker',runtime.AGENT_MARKERS)
def test_every_agent_marker_refuses_google_login_without_process(profile,monkeypatch,marker):
    home,*_=profile
    monkeypatch.setattr(runtime.os,'environ',{marker:'inherited-agent'})
    monkeypatch.setattr(runtime.sys,'stdin',SimpleNamespace(isatty=lambda:True))
    monkeypatch.setattr(runtime.sys,'stdout',SimpleNamespace(isatty=lambda:True))
    monkeypatch.setattr(runtime.subprocess,'run',lambda *a,**kw:pytest.fail('No agent login process'))
    with pytest.raises(OpenCodexConfigError,match='person in a terminal') as error:
        runtime.run_profile('login',home=home,provider='google-antigravity')
    assert error.value.code=='human_action_required'


def test_human_login_preserves_isolation_and_supplies_no_consent_flags(profile,monkeypatch):
    home,*_=profile
    monkeypatch.setattr(runtime.os,'environ',{'PATH':'synthetic-path'})
    monkeypatch.setattr(runtime.sys,'stdin',SimpleNamespace(isatty=lambda:True))
    monkeypatch.setattr(runtime.sys,'stdout',SimpleNamespace(isatty=lambda:True))
    calls=[]
    monkeypatch.setattr(runtime.subprocess,'run',lambda argv,**kw:calls.append((argv,kw)) or SimpleNamespace(returncode=0))
    assert runtime.run_profile('login',home=home,provider='google-antigravity')==0
    argv,kwargs=calls[0]
    assert argv[-2:]==['login','google-antigravity']
    assert '--accept-antigravity-risk' not in argv and 'input' not in kwargs
    assert 'CODEX_CI' not in kwargs['env']
    assert kwargs['env']['HOME'].startswith(str(connection_path(home).parent))


def test_noninteractive_login_and_open_never_start_a_proxy(profile,monkeypatch):
    home,*_=profile
    monkeypatch.setattr(runtime.os,'environ',{})
    monkeypatch.setattr(runtime.sys,'stdin',SimpleNamespace(isatty=lambda:False))
    monkeypatch.setattr(runtime.subprocess,'run',lambda *a,**kw:pytest.fail('No process'))
    with pytest.raises(OpenCodexConfigError):runtime.run_profile('login',home=home,provider='google-antigravity')
    urls=[]
    monkeypatch.setattr(runtime.webbrowser,'open',lambda url,**kw:urls.append(url) or True)
    assert runtime.open_profile(home)=={'opened':True,'started':False,'owned_profile':True}
    assert urls==['http://127.0.0.1:18199/'] and '?' not in urls[0]


def test_existing_or_partial_profile_and_changed_isolation_settings_fail_closed(tmp_path,profile):
    home,*_=profile
    root=connection_path(home).parent/'runtime'
    path=root/'opencodex/config.json';config=json.loads(path.read_text());config['clientIntegrations']['codex']=True
    path.write_text(json.dumps(config));path.chmod(0o600)
    with pytest.raises(OpenCodexConfigError):runtime.load_profile(home)
    separate=tmp_path/'partial-crew';partial=connection_path(separate).parent/'runtime'
    partial.mkdir(parents=True)
    before=list(partial.iterdir())
    with pytest.raises(OpenCodexConfigError,match='preserved'):
        runtime.prepare_profile(home=separate,port=18199)
    assert list(partial.iterdir())==before


def test_cli_prepare_status_and_login_handoff_keep_secret_out_of_output(tmp_path,monkeypatch,capsys):
    from kiro_unified.cli import main
    home=tmp_path/'crew-cli';binary=tmp_path/('ocx.cmd' if os.name=='nt' else 'ocx')
    binary.write_text('synthetic');binary.chmod(0o700)
    assert main(['opencodex','prepare','--home',str(home),'--port','18201','--ocx-bin',str(binary),'--cache-home',str(tmp_path/'ssd-cache'),'--json'])==0
    result=json.loads(capsys.readouterr().out)
    assert result['owned_profile'] and result['network_requests'] is False
    key=load_connection(home)['api_key']
    assert key not in json.dumps(result)
    assert main(['opencodex','status','--home',str(home),'--json'])==0
    text=capsys.readouterr().out
    assert key not in text and json.loads(text)['runtime']['owned_profile']
    monkeypatch.setenv('CODEX_CI','1')
    monkeypatch.setattr(runtime.subprocess,'run',lambda *a,**kw:pytest.fail('No agent login'))
    assert main(['opencodex','login','google-antigravity','--home',str(home)])==1
    text=capsys.readouterr().out
    assert key not in text and json.loads(text)['code']=='human_action_required'


def test_windows_npm_runtime_shim_runs_node_directly_without_batch_parser(tmp_path, monkeypatch):
    from kiro_unified import processes
    binary = npm_shim(tmp_path)
    home = tmp_path / 'crew-windows-branch'
    runtime.prepare_profile(home=home, port=18203, ocx_bin=binary, cache_home=tmp_path/'cache')
    # Isolate only the adapter's OS branch. Do not replace global os.name,
    # which would make pathlib choose unsupported WindowsPath on POSIX.
    monkeypatch.setattr(processes, 'os', SimpleNamespace(name='nt'))
    calls=[]
    monkeypatch.setattr(runtime.subprocess, 'run', lambda argv, **kwargs:
                        calls.append((argv, kwargs)) or SimpleNamespace(returncode=0))
    assert runtime.run_profile('start', home=home) == 0
    assert runtime.run_profile('stop', home=home) == 0
    prefix = [str(tmp_path/'node.exe'), str((tmp_path/'ocx.mjs').resolve())]
    assert calls[0][0] == [*prefix, 'start', '--port', '18203']
    assert calls[1][0] == [*prefix, 'stop', '--json']
    assert all('cmd.exe' not in argument.lower() for call, _ in calls for argument in call)
    key = load_connection(home)['api_key']
    assert key not in repr([call for call, _ in calls])
    assert all(kwargs['env']['OPENCODEX_API_AUTH_TOKEN'] == key for _, kwargs in calls)


def test_existing_proxy_open_uses_configured_connection_not_old_owned_port(profile,monkeypatch):
    from kiro_unified.opencodex_config import configure_connection
    home,*_=profile
    configure_connection('http://127.0.0.1:18207/v1',api_key='synthetic-proxy-key',home=home,replace=True)
    urls=[]
    monkeypatch.setattr(runtime.webbrowser,'open',lambda url,**kw:urls.append(url) or True)
    result=runtime.open_profile(home)
    assert urls==['http://127.0.0.1:18207/']
    assert result=={'opened':True,'started':False,'owned_profile':False}
    with pytest.raises(OpenCodexConfigError):
        runtime.load_profile(home)
