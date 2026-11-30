"""Only synthetic Crew-owned proxy connections; upstream accounts are never read."""
import io
import json
import os

import httpx
import pytest

from kiro_unified import cli, diagnostics
from kiro_unified.catalog import parse_route
from kiro_unified.dashboard_store import DashboardStore
from kiro_unified.opencodex_config import (OpenCodexConfigError, base_url, configure_connection,
    connection_path, connection_status, fetch_models, load_connection)


@pytest.mark.parametrize('model',['google-antigravity/gemini-4-pro','openai/gpt-6.2-sol'])
def test_explicit_opencodex_models_keep_qualified_names(model):
    assert parse_route('opencodex/'+model)==('opencodex',model)


@pytest.mark.parametrize('value',['opencodex','opencodex/combo/test','opencodex/policy/test','opencodex/bare-alias','opencodex/auto','opencodex/provider/auto','opencodex/ Auto','opencodex/-option','opencodex/one//two','opencodex/../model','opencodex/model\n','opencodex/model?token=secret','opencodex/'+('m'*181)])
def test_explicit_route_refuses_auto_controls_and_unsafe_or_unbounded_models(value):
    with pytest.raises(ValueError):parse_route(value)


@pytest.mark.parametrize('url',['https://example.com/v1','http://example.com:10100/v1','http://127.0.0.1/v1','http://127.0.0.1:0/v1','http://127.0.0.1:10100/private','http://user:secret@127.0.0.1:10100/v1','http://127.0.0.1:10100/v1?token=secret','http://127.0.0.1:10100/v1#fragment','http://127.0.0.1:10100/v1\n','http://127.0.0.1:10100/v1?'])
def test_proxy_target_is_explicit_loopback_only(url):
    with pytest.raises(OpenCodexConfigError):base_url(url)


def test_localhost_canonicalizes_without_dns_and_ipv6_is_supported():
    assert base_url('http://localhost:10100/v1/')=='http://127.0.0.1:10100/v1'
    assert base_url('http://[::1]:10100/v1')=='http://[::1]:10100/v1'


def test_configure_is_private_idempotent_and_requires_explicit_replace(tmp_path):
    home=tmp_path/'crew';key='SYNTHETIC-LOCAL-PROXY-KEY'
    result=configure_connection('http://localhost:10100/v1',api_key=key,home=home)
    assert result['configured'] and result['api_key_present']
    assert key not in json.dumps(result) and 'api_key' not in result
    before=connection_path(home).read_bytes()
    assert configure_connection('http://127.0.0.1:10100/v1',home=home)['configured']
    assert connection_path(home).read_bytes()==before
    with pytest.raises(OpenCodexConfigError,match='--replace'):
        configure_connection('http://127.0.0.1:10101/v1',home=home)
    assert connection_path(home).read_bytes()==before
    configure_connection('http://127.0.0.1:10101/v1',replace=True,home=home)
    assert 'api_key' not in load_connection(home)  # Never silently copy a key to a different port.
    if os.name=='posix':
        assert connection_path(home).stat().st_mode&0o077==0
        assert connection_path(home).parent.stat().st_mode&0o077==0


def test_status_missing_store_is_read_only_and_never_creates_or_discovers(tmp_path,monkeypatch):
    home=tmp_path/'absent'
    monkeypatch.setattr(httpx.AsyncClient,'stream',lambda *a,**k:pytest.fail('No network for local status'))
    assert connection_status(home)['configured'] is False
    assert not home.exists()


def test_linked_or_unsafe_proxy_config_is_never_loaded_or_overwritten(tmp_path):
    home=tmp_path/'crew';configure_connection('http://127.0.0.1:10100/v1',home=home)
    path=connection_path(home);outside=tmp_path/'outside.json'
    outside.write_bytes(path.read_bytes());before=outside.read_bytes();path.unlink();path.symlink_to(outside)
    with pytest.raises(OpenCodexConfigError):load_connection(home)
    with pytest.raises(OpenCodexConfigError):configure_connection('http://127.0.0.1:10101/v1',replace=True,home=home)
    assert outside.read_bytes()==before


@pytest.mark.asyncio
async def test_models_request_uses_proxy_specific_key_and_safe_explicit_ids(tmp_path):
    home=tmp_path/'crew';key='SYNTHETIC-LOCAL-KEY'
    configure_connection('http://localhost:10100/v1',api_key=key,home=home)
    requests=[]
    def response(request):
        requests.append(request)
        assert request.method=='GET' and str(request.url)=='http://127.0.0.1:10100/v1/models'
        assert request.headers['X-OpenCodex-API-Key']==key
        assert 'Authorization' not in request.headers
        return httpx.Response(200,json={'data':[{'id':'antigravity/gemini-4-flash','account':'DO-NOT-RETURN'},{'id':'auto'},{'id':'bad model'},{'id':'alias'},{'id':'alias'}],'secret':'DO-NOT-RETURN'})
    async with httpx.AsyncClient(transport=httpx.MockTransport(response)) as client:
        result=await fetch_models(home,client=client)
    assert result['models']==['antigravity/gemini-4-flash']
    assert result['inference_requests']==0 and len(requests)==1
    assert key not in json.dumps(result) and 'DO-NOT-RETURN' not in json.dumps(result)


@pytest.mark.asyncio
async def test_native_and_alias_catalog_shapes_preserve_explicit_upstream_identity(tmp_path):
    configure_connection('http://127.0.0.1:10100/v1', home=tmp_path)
    rows = [{'id': 'gpt-6.2-sol', 'owned_by': 'openai'},
            {'id': 'pretty-alias', 'native_id': 'google-antigravity/gemini-3.1-pro', 'owned_by': 'google-antigravity'},
            {'id': 'openai/gpt-6.2-sol', 'owned_by': 'openai'},
            {'id': 'arbitrary-alias', 'owned_by': 'opencodex'},
            {'id': 'google/model', 'owned_by': 'opencodex'},
            {'id': 'combo/pool', 'owned_by': 'openai', 'is_combo': True},
            {'id': 'pool', 'owned_by': 'openai', 'is_combo': True},
            {'id': 'policy/route', 'owned_by': 'openai'},
            {'id': 'bare', 'owned_by': 'google-antigravity'},
            {'id': 'bare'}, {'id': 'auto', 'owned_by': 'openai'},
            {'id': 'display-alias', 'alias_of': 'openai/gpt-6.2-sol', 'owned_by': 'openai'},
            {'id': 'openai/alias', 'native_id': 'invalid native', 'owned_by': 'openai'},
            {'id': 'https://external.invalid/model', 'owned_by': 'openai'},
            {'id': 'gpt-6.2-sol', 'owned_by': ['openai']}]
    async with httpx.AsyncClient(transport=httpx.MockTransport(lambda r: httpx.Response(200, json={'data': rows}))) as client:
        result = await fetch_models(tmp_path, client=client)
    assert result['models'] == ['google-antigravity/gemini-3.1-pro', 'openai/gpt-6.2-sol']


@pytest.mark.asyncio
@pytest.mark.parametrize('status',[301,401,403,500])
async def test_models_never_redirect_or_expose_raw_errors(tmp_path,status):
    home=tmp_path/'crew';configure_connection('http://127.0.0.1:10100/v1',home=home)
    requests=[]
    def response(request):
        requests.append(request);return httpx.Response(status,headers={'Location':'https://outside.example/private'},json={'error':'PRIVATE-PROVIDER-TEXT'})
    async with httpx.AsyncClient(transport=httpx.MockTransport(response),follow_redirects=True) as client:
        with pytest.raises(OpenCodexConfigError) as error:await fetch_models(home,client=client)
    assert len(requests)==1 and 'PRIVATE-PROVIDER-TEXT' not in str(error.value)
    assert error.value.code==('auth_required' if status in {401,403} else 'network_error' if status>=500 else 'provider_error')


@pytest.mark.asyncio
async def test_catalog_body_bound_and_invalid_shapes_are_refused(tmp_path,monkeypatch):
    home=tmp_path/'crew';configure_connection('http://127.0.0.1:10100/v1',home=home)
    monkeypatch.setattr('kiro_unified.opencodex_config.MAX_RESPONSE_BYTES',50)
    async with httpx.AsyncClient(transport=httpx.MockTransport(lambda r:httpx.Response(200,content=b' '*51))) as client:
        with pytest.raises(OpenCodexConfigError,match='size limit'):await fetch_models(home,client=client)
    async with httpx.AsyncClient(transport=httpx.MockTransport(lambda r:httpx.Response(200,json={'data':'PRIVATE'}))) as client:
        with pytest.raises(OpenCodexConfigError,match='invalid model catalog'):await fetch_models(home,client=client)


def test_cli_proxy_setup_never_prints_key_and_explicit_google_dispatch_stays(tmp_path,monkeypatch,capsys):
    home=tmp_path/'crew';key='SYNTHETIC-CLI-KEY'
    monkeypatch.setattr('sys.stdin',io.StringIO(key+'\n'))
    assert cli.main(['opencodex','configure','--home',str(home),'--base-url','http://127.0.0.1:10100/v1','--api-key-stdin','--json'])==0
    output=capsys.readouterr().out
    assert key not in output and json.loads(output)['configured']
    assert cli.main(['opencodex','status','--home',str(home),'--json'])==0
    assert key not in capsys.readouterr().out
    seen=[]
    monkeypatch.setattr('kiro_unified.antigravity.main',lambda args:seen.append(args) or 0)
    assert cli.main(['antigravity','status'])==0 and seen==[['status']]
    proxy_seen=[]
    monkeypatch.setattr('kiro_unified.opencodex_cli.main',lambda args:proxy_seen.append(args) or 0)
    assert cli.main(['status'])==0 and proxy_seen==[['status']]
    assert cli.main(['login'])==0 and proxy_seen[-1]==['open']


def test_proxy_diagnostics_and_dashboard_model_profile_never_store_proxy_or_upstream_key(tmp_path):
    home=tmp_path/'crew';key='SYNTHETIC-LOCAL-KEY'
    configure_connection('http://127.0.0.1:10100/v1',api_key=key,home=home)
    item={'route':'opencodex'}
    status=diagnostics.provider_status(item,home=home)
    assert status['ready'] and not status['network_requests'] and key not in json.dumps(status)
    store=DashboardStore(home)
    save_key=lambda *args:pytest.fail('Proxy profiles must not import upstream keys')
    profile=store.save({'route':'opencodex','model':'antigravity/gemini-4-flash'},save_key)
    assert profile['model']=='antigravity/gemini-4-flash' and 'vault_ref' not in profile
    with pytest.raises(ValueError,match='local OpenCodex proxy credential'):
        store.save({'route':'opencodex','model':'provider/model','api_key':'DO-NOT-IMPORT'},save_key)
