"""One explicit no-tool request, mocked transports, sanitized verdicts."""
import asyncio
import json
import pytest
from kiro_unified.activity import ActivityStore
from kiro_unified.connection_tests import main, run_connection_test
from kiro_unified.providers import Action, ProviderError

TRANSPORT = {'operation':'inference','phase':'tls','error_class':'connect_timeout',
             'attempt':2,'retried':True,'recovered':False,'pre_send_failure':True}


@pytest.mark.asyncio
async def test_probe_one_request_and_usage_without_tool_or_response_leak(tmp_path):
    calls = []
    class Provider:
        latest_usage = {'input_tokens': 4, 'output_tokens': 1, 'total_tokens': 5}
        async def generate(self, messages, tools, **kwargs):
            calls.append((messages, tools, kwargs))
            return Action(text='PRIVATE-RESPONSE')
    result = await run_connection_test({'id': 'fixture', 'route': 'openai-api', 'model': 'model-a'},
                                       provider_factory=lambda *a, **kw: Provider(), home=tmp_path / 'home')
    assert result['status'] == 'success' and result['usage']['total_tokens'] == 5
    assert result['activity_saved'] is True
    assert len(calls) == 1 and calls[0][1] == []
    assert 'PRIVATE' not in json.dumps(result)
    assert ActivityStore(tmp_path / 'home').snapshot()['summary']['requests'] == 1


@pytest.mark.asyncio
async def test_probe_timeout_and_failure_never_expose_exceptions(tmp_path):
    class Slow:
        async def generate(self, *args, **kwargs):
            await asyncio.sleep(10)
    result = await run_connection_test({'route': 'claude-login', 'model': 'auto'},
                                       provider_factory=lambda *a, **kw: Slow(), timeout=.01)
    assert result['code'] == 'timeout' and result['status'] == 'error'
    class Denied:
        async def generate(self, *args, **kwargs):
            raise RuntimeError('oauth_not_allowed_for_organization PRIVATE-TOKEN')
    result = await run_connection_test({'route': 'claude-login', 'model': 'auto'},
                                       provider_factory=lambda *a, **kw: Denied())
    assert result['code'] == 'organization_denied' and 'PRIVATE' not in json.dumps(result)


def test_cli_requires_explicit_confirmation_before_any_request(monkeypatch):
    import kiro_unified.connection_tests as probes
    monkeypatch.setattr(probes.asyncio, 'run', lambda *_: pytest.fail('No request without confirmation'))
    with pytest.raises(SystemExit) as error:
        main(['--route', 'openai-api/model-a'])
    assert error.value.code == 2


@pytest.mark.asyncio
async def test_invalid_profile_is_refused_before_provider_creation():
    with pytest.raises(ValueError):
        await run_connection_test({'route': 'openai-api', 'model': 'sk-THIS-IS-NOT-A-MODEL'},
                                  provider_factory=lambda *a, **kw: pytest.fail('Invalid model must not run'))


@pytest.mark.asyncio
async def test_probe_persists_safe_transport_phase_and_exception_class_only(tmp_path):
    class Failed:
        async def generate(self,*args,**kwargs):
            error=ProviderError('PRIVATE raw URL/token response',code='network_error')
            error.transport_diagnostics=dict(TRANSPORT,url='PRIVATE',trace={'headers':'PRIVATE'})
            raise error
    home=tmp_path/'home'
    result=await run_connection_test({'route':'antigravity-oauth','model':'gemini-3-test'},
                                    provider_factory=lambda *a,**kw:Failed(),home=home)
    assert result['code']=='network_error' and result['transport_diagnostics']==TRANSPORT
    assert ActivityStore(home).snapshot()['records'][0]['transport_diagnostics']==TRANSPORT
    assert 'PRIVATE' not in json.dumps(result)


@pytest.mark.asyncio
async def test_probe_success_keeps_safe_recovery_metadata(tmp_path):
    recovered=dict(TRANSPORT,recovered=True)
    class Recovered:
        latest_transport=dict(recovered,raw_error='PRIVATE')
        async def generate(self,*args,**kwargs):return Action(text='PRIVATE response')
    result=await run_connection_test({'route':'antigravity-oauth','model':'gemini-3-test'},
                                    provider_factory=lambda *a,**kw:Recovered())
    assert result['status']=='success' and result['transport_diagnostics']==recovered
    assert result['usage'] is None and 'PRIVATE' not in json.dumps(result)


def test_probe_cli_emits_sanitized_transport_without_raw_error(monkeypatch,tmp_path,capsys):
    from kiro_unified import providers
    class Failed:
        async def generate(self,*args,**kwargs):
            error=ProviderError('PRIVATE response body',code='network_error')
            error.transport_diagnostics=dict(TRANSPORT,url='PRIVATE')
            raise error
    monkeypatch.setattr(providers,'make_provider',lambda *a,**kw:Failed())
    assert main(['--route','openai-api/synthetic','--confirm','--home',str(tmp_path/'home')])==1
    output=capsys.readouterr().out
    result=json.loads(output)
    assert result['transport_diagnostics']==TRANSPORT and 'PRIVATE' not in output


def test_antigravity_cli_error_uses_fixed_message_and_transport_projection(monkeypatch,tmp_path,capsys):
    from kiro_unified import antigravity
    async def failed(home):
        error=ProviderError('PRIVATE https://PRIVATE token response',code='network_error')
        error.transport_diagnostics=dict(TRANSPORT,request='PRIVATE',raw_error='PRIVATE')
        raise error
    monkeypatch.setattr(antigravity,'direct_available_models',failed)
    assert antigravity.main(['models','--home',str(tmp_path/'home')])==1
    output=capsys.readouterr().out
    result=json.loads(output)
    assert result['code']=='network_error' and result['transport_diagnostics']==TRANSPORT
    assert 'PRIVATE' not in output


def test_antigravity_cli_callback_metadata_remains_bounded_and_allowlisted(monkeypatch,tmp_path,capsys):
    from kiro_unified import antigravity,google_oauth
    async def failed(self,**kwargs):
        raise google_oauth.OAuthError('timeout',diagnostics={'requests':1,'accepted':0,'rejected':1,
            'reasons':{'state_mismatch':1,'PRIVATE':100},'token':'PRIVATE'})
    monkeypatch.setattr(google_oauth.GoogleOAuthManager,'login',failed)
    assert antigravity.main(['login','--no-browser','--home',str(tmp_path/'home')])==1
    output=capsys.readouterr().out
    result=json.loads(output)
    assert result['callback_diagnostics']=={'requests':1,'accepted':0,'rejected':1,'reasons':{'state_mismatch':1}}
    assert result['code']=='timeout' and 'PRIVATE' not in output


@pytest.mark.asyncio
async def test_default_oauth_probe_preserves_explicit_home_and_auth_binding(monkeypatch,tmp_path):
    from kiro_unified import antigravity_provider,google_oauth
    selected=tmp_path/'selected-home';seen=[]
    class Manager:
        def __init__(self,home):seen.append(home)
        async def credential_snapshot(self):return {'binding':'a'*64}
        async def validate_snapshot(self,binding):assert binding=='a'*64
    class Recovered:
        latest_transport=dict(TRANSPORT,recovered=True)
        def __init__(self,manager):assert isinstance(manager,Manager)
        async def generate(self,*args,**kwargs):return Action(text='synthetic')
    monkeypatch.setattr(google_oauth,'GoogleOAuthManager',Manager)
    monkeypatch.setattr(antigravity_provider,'AntigravityProvider',Recovered)
    result=await run_connection_test({'route':'antigravity-oauth','model':'gemini-3-test'},home=selected)
    saved=ActivityStore(selected).snapshot()['records'][0]
    assert seen==[selected] and result['auth_binding']==saved['auth_binding']=='a'*64
    assert saved['transport_diagnostics']==dict(TRANSPORT,recovered=True)


@pytest.mark.asyncio
async def test_default_proxy_probe_uses_selected_home(monkeypatch,tmp_path):
    from kiro_unified import opencodex_provider
    selected=tmp_path/'selected-home';seen=[]
    class Probe:
        def __init__(self,home):seen.append(home)
        async def generate(self,*args,**kwargs):return Action(text='synthetic')
    monkeypatch.setattr(opencodex_provider,'OpenCodexProvider',Probe)
    result=await run_connection_test({'route':'opencodex','model':'openai/synthetic'},home=selected)
    assert seen==[selected] and result['status']=='success'


@pytest.mark.asyncio
async def test_probe_timeout_includes_credential_preparation(monkeypatch,tmp_path):
    import asyncio
    from kiro_unified import google_oauth
    class SlowManager:
        def __init__(self,home):pass
        async def credential_snapshot(self):await asyncio.sleep(1)
    monkeypatch.setattr(google_oauth,'GoogleOAuthManager',SlowManager)
    result=await run_connection_test({'route':'antigravity-oauth','model':'gemini-3-test'},timeout=.01)
    assert result['code']=='timeout'
