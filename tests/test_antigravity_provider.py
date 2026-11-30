import asyncio
import base64
import json

import httpx
import pytest

from kiro_unified.antigravity_provider import AntigravityProvider, PROJECT_URL, INFERENCE_URL, MODELS_URL, ONBOARD_URL
from kiro_unified.providers import ProviderError


class OwnTokens:
    def __init__(self): self.calls = 0
    async def access_token(self):
        self.calls += 1
        return 'synthetic-crew-token'


TOOL = {'name': 'fs_read', 'description': 'Common runtime file reader.',
        'inputSchema': {'type': 'object', 'properties': {'path': {'type': 'string'}},
                        'required': ['path'], 'additionalProperties': False}}
MESSAGES = [{'role': 'system', 'content': 'Use common tool decisions.'},
            {'role': 'user', 'content': 'Synthetic prompt.'}]


def completed(parts=None, **extra):
    return {'response': {'candidates': [{'finishReason': 'STOP', 'content': {
        'parts': parts if parts is not None else [{'text': 'Synthetic answer.'}]}}], **extra}}


@pytest.mark.asyncio
@pytest.mark.parametrize('status,payload,expected', [
    (400, {'error': {'status': 'INVALID_ARGUMENT', 'message': 'PRIVATE-TEXT'}}, {'stage': 'http', 'reason': 'http_error', 'http_status': 400, 'error_status': 'INVALID_ARGUMENT'}),
    (400, {'error': {'status': 'PRIVATE-UNKNOWN', 'message': 'PRIVATE-TEXT'}}, {'stage': 'http', 'reason': 'http_error', 'http_status': 400}),
    (200, completed([{'functionCall': {'name': 'tool_0', 'args': {'path': 'x'}}}] * 2), {'stage': 'decision', 'reason': 'multiple_calls', 'http_status': 200, 'finish_reason': 'STOP', 'function_count': 2}),
    (200, {'response': {'candidates': [{'finishReason': 'MALFORMED_FUNCTION_CALL'}]}}, {'stage': 'decision', 'reason': 'non_stop', 'http_status': 200, 'finish_reason': 'MALFORMED_FUNCTION_CALL'}),
    (200, completed([{'functionCall': {'name': 'PRIVATE-NAME', 'args': {'private': 'PRIVATE-TEXT'}}}]), {'stage': 'decision', 'reason': 'unknown_function', 'http_status': 200, 'finish_reason': 'STOP', 'function_count': 1}),
    (200, completed([{'functionCall': {'name': 'tool_0', 'args': {'path': 7}}}]), {'stage': 'decision', 'reason': 'invalid_arguments', 'http_status': 200, 'finish_reason': 'STOP', 'function_count': 1}),
    (200, completed([]), {'stage': 'decision', 'reason': 'empty_text', 'http_status': 200, 'finish_reason': 'STOP', 'function_count': 0}),
    (200, {'response': {}}, {'stage': 'decision', 'reason': 'invalid_candidates', 'http_status': 200}),
])
async def test_safe_diagnostics_distinguish_http_from_completed_decision_failures(status, payload, expected):
    def transport(request):
        return httpx.Response(200, json={'cloudaicompanionProject': 'existing'}) if str(request.url) == PROJECT_URL else httpx.Response(status, json=payload)
    async with httpx.AsyncClient(transport=httpx.MockTransport(transport)) as client:
        with pytest.raises(ProviderError) as failed:
            await AntigravityProvider(OwnTokens(), client=client).generate(MESSAGES, [TOOL], model='gemini-3-test', cwd='/unused')
    assert failed.value.diagnostics == expected
    assert 'PRIVATE' not in json.dumps(failed.value.diagnostics)
    assert failed.value.code == ('provider_error' if expected['reason'] in {'http_error', 'multiple_calls', 'non_stop', 'invalid_candidates'} else '')


@pytest.mark.asyncio
async def test_input_diagnostic_precedes_auth_and_network():
    manager = OwnTokens()
    with pytest.raises(ProviderError) as failure:
        await AntigravityProvider(manager).generate([{'role': 'user', 'content': 'PRIVATE', 'extra': 'PRIVATE'}], [], model='gemini-3-test', cwd='/unused')
    assert failure.value.diagnostics == {'stage': 'input', 'reason': 'invalid_input'}
    assert failure.value.code == '' and manager.calls == 0


@pytest.mark.asyncio
async def test_own_token_fixed_origins_compatibility_identity_images_and_function_decision():
    seen = []
    def transport(request):
        seen.append(request)
        if str(request.url) == PROJECT_URL:
            return httpx.Response(200, json={'cloudaicompanionProject': {'id': 'existing-project'}})
        assert str(request.url) == INFERENCE_URL
        return httpx.Response(200, json=completed([{'functionCall': {'name': 'tool_0', 'args': {'path': 'synthetic.txt'}}}],
            usageMetadata={'promptTokenCount': 10, 'candidatesTokenCount': 3, 'totalTokenCount': 13}))
    tokens = OwnTokens()
    async with httpx.AsyncClient(transport=httpx.MockTransport(transport)) as client:
        provider = AntigravityProvider(tokens, client=client)
        png = base64.b64encode(b'\x89PNG\r\n\x1a\n' + b'synthetic').decode()
        messages = MESSAGES + [{'role': 'user', 'content': 'Image', 'images': [{'mimeType': 'image/png', 'data': png}]}]
        action = await provider.generate(messages, [TOOL], model='gemini-3.8-flash', cwd='/unused')
    assert action.tool == 'fs_read' and action.arguments == {'path': 'synthetic.txt'}
    assert tokens.calls == 1 and len(seen) == 2
    for request in seen:
        assert request.headers['authorization'] == 'Bearer synthetic-crew-token'
        assert request.headers['user-agent'] == 'antigravity/ide/2.5.5 (os_type=windows; arch=amd64; aidev_client; auth_method=oauth)'
    body = json.loads(seen[1].content)
    assert body['project'] == 'existing-project' and body['model'] == 'gemini-3.8-flash'
    assert body['userAgent'] == 'antigravity'
    assert body['requestId'].startswith('agent-')
    assert body['request']['contents'][-1]['parts'][0]['inlineData']['data'] == png
    assert body['request']['tools'][0]['functionDeclarations'][0]['name'] == 'tool_0'
    assert provider.latest_usage == {'input_tokens': 10, 'output_tokens': 3, 'total_tokens': 13}
    assert provider.experimental and not provider.ready


@pytest.mark.asyncio
@pytest.mark.parametrize('model,effort', [('auto',''), ('claude-sonnet',''), ('gemini-x/evil',''), ('gemini-3-test','high')])
async def test_invalid_selection_refused_before_auth_or_network(model, effort):
    tokens = OwnTokens()
    def forbidden(request): raise AssertionError('No request expected')
    async with httpx.AsyncClient(transport=httpx.MockTransport(forbidden)) as client:
        with pytest.raises(ProviderError):
            await AntigravityProvider(tokens, client=client).generate(MESSAGES, [], model=model, cwd='/unused', effort=effort)
    assert tokens.calls == 0


@pytest.mark.asyncio
async def test_missing_existing_project_does_not_onboard_or_generate():
    seen = []
    def transport(request):
        seen.append(str(request.url))
        return httpx.Response(200, json={'allowedTiers': [{'id': 'free-tier', 'isDefault': True}]})
    async with httpx.AsyncClient(transport=httpx.MockTransport(transport)) as client:
        with pytest.raises(ProviderError) as error:
            await AntigravityProvider(OwnTokens(), client=client).generate(MESSAGES, [], model='gemini-3-test', cwd='/unused')
    assert error.value.code == 'project_required'
    assert seen == [PROJECT_URL]


@pytest.mark.asyncio
async def test_crew_oauth_setup_failure_preserves_safe_typed_error():
    from kiro_unified.google_oauth import OAuthError
    class MissingRegistration:
        async def access_token(self): raise OAuthError('setup_required')
    def forbidden(request): raise AssertionError('No service request expected')
    async with httpx.AsyncClient(transport=httpx.MockTransport(forbidden)) as client:
        with pytest.raises(ProviderError) as caught:
            await AntigravityProvider(MissingRegistration(),client=client).generate(MESSAGES,[],model='gemini-3-test',cwd='/unused')
    assert caught.value.code == 'setup_required'


@pytest.mark.asyncio
@pytest.mark.parametrize('where,status,error,code', [
    ('project',403,{'status':'PERMISSION_DENIED','message':'This service has been disabled in this account for violation of Terms of Service. PRIVATE'},'account_disabled'),
    ('inference',403,{'status':'PERMISSION_DENIED','message':'This service has been disabled in this account for violation of Terms of Service. PRIVATE'},'account_disabled'),
    ('project',401,{'status':'UNAUTHENTICATED','message':'PRIVATE'},'auth_required'),
    ('inference',429,{'status':'RESOURCE_EXHAUSTED','message':'PRIVATE'},'quota_exceeded'),
    ('inference',404,{'status':'NOT_FOUND','message':'PRIVATE'},'model_unavailable'),
])
async def test_typed_errors_never_echo_or_retry(where,status,error,code):
    seen = []
    def transport(request):
        seen.append(str(request.url))
        if str(request.url) == PROJECT_URL and where != 'project':
            return httpx.Response(200,json={'cloudaicompanionProject':'existing'})
        return httpx.Response(status,json={'error':error})
    async with httpx.AsyncClient(transport=httpx.MockTransport(transport)) as client:
        with pytest.raises(ProviderError) as caught:
            await AntigravityProvider(OwnTokens(),client=client).generate(MESSAGES,[],model='gemini-3-test',cwd='/unused')
    assert caught.value.code == code
    assert 'PRIVATE' not in str(caught.value) and 'synthetic-crew-token' not in str(caught.value)
    assert len(seen) == (1 if where == 'project' else 2)


@pytest.mark.asyncio
async def test_injected_redirect_following_client_cannot_forward_token():
    seen=[]
    def transport(request):
        seen.append(str(request.url))
        return httpx.Response(307,headers={'location':'https://untrusted.invalid/collect'},json={})
    async with httpx.AsyncClient(transport=httpx.MockTransport(transport),follow_redirects=True) as client:
        with pytest.raises(ProviderError):
            await AntigravityProvider(OwnTokens(),client=client).generate(MESSAGES,[],model='gemini-3-test',cwd='/unused')
    assert seen == [PROJECT_URL]


@pytest.mark.asyncio
@pytest.mark.parametrize('result', [
    completed([{'functionCall':{'name':'not-offered','args':{}}}]),
    completed([{'functionCall':{'name':'tool_0','args':{'path':42}}}]),
    completed([{'functionCall':{'name':'tool_0','args':{'path':'a'}}}]*2),
    {'response': {'candidates':[{'finishReason':'MAX_TOKENS','content':{'parts':[{'text':'partial'}]}}]}},
    {'candidates':[]},
])
async def test_invalid_or_unoffered_decisions_never_become_actions(result):
    def transport(request):
        return httpx.Response(200,json={'cloudaicompanionProject':'existing'} if str(request.url)==PROJECT_URL else result)
    async with httpx.AsyncClient(transport=httpx.MockTransport(transport)) as client:
        with pytest.raises(ProviderError):
            await AntigravityProvider(OwnTokens(),client=client).generate(MESSAGES,[TOOL],model='gemini-3-test',cwd='/unused')


@pytest.mark.asyncio
@pytest.mark.parametrize('stage',['project','inference'])
async def test_cancellation_propagates_without_retry(stage):
    started=asyncio.Event();cancelled=asyncio.Event();seen=[]
    async def transport(request):
        seen.append(str(request.url))
        if stage=='inference' and str(request.url)==PROJECT_URL:
            return httpx.Response(200,json={'cloudaicompanionProject':'existing'})
        started.set()
        try: await asyncio.Future()
        except asyncio.CancelledError: cancelled.set();raise
    async with httpx.AsyncClient(transport=httpx.MockTransport(transport)) as client:
        task=asyncio.create_task(AntigravityProvider(OwnTokens(),client=client).generate(MESSAGES,[],model='gemini-3-test',cwd='/unused'))
        await started.wait();task.cancel()
        with pytest.raises(asyncio.CancelledError): await task
    assert cancelled.is_set() and seen==([PROJECT_URL] if stage=='project' else [PROJECT_URL,INFERENCE_URL])


@pytest.mark.asyncio
async def test_output_bound_and_no_invented_usage(monkeypatch):
    import kiro_unified.antigravity_provider as module
    def transport(request):
        return httpx.Response(200,json={'cloudaicompanionProject':'existing'} if str(request.url)==PROJECT_URL else completed())
    async with httpx.AsyncClient(transport=httpx.MockTransport(transport)) as client:
        provider=AntigravityProvider(OwnTokens(),client=client)
        assert (await provider.generate(MESSAGES,[],model='gemini-3-test',cwd='/unused')).text=='Synthetic answer.'
        assert provider.latest_usage is None
        monkeypatch.setattr(module,'MAX_OUTPUT_BYTES',10)
        with pytest.raises(ProviderError,match='size limit'):
            await provider.generate(MESSAGES,[],model='gemini-3-test',cwd='/unused')
        assert provider.latest_usage is None


class OwnProject(OwnTokens):
    def __init__(self, project=None):
        super().__init__(); self.project=project;self.saved=[]
    def project_id(self): return self.project
    async def set_project(self, project): self.project=project;self.saved.append(project)


@pytest.mark.asyncio
async def test_explicit_existing_project_is_consumed_without_provisioning():
    seen=[];tokens=OwnProject('explicit-existing')
    def transport(request):
        seen.append(str(request.url))
        assert json.loads(request.content)['project']=='explicit-existing'
        return httpx.Response(200,json=completed())
    async with httpx.AsyncClient(transport=httpx.MockTransport(transport)) as client:
        await AntigravityProvider(tokens,client=client).generate(MESSAGES,[],model='gemini-3-test',cwd='/unused')
    assert seen==[INFERENCE_URL] and tokens.saved==[]


@pytest.mark.asyncio
async def test_catalog_uses_existing_project_and_exposes_only_gemini_ids():
    seen=[];tokens=OwnProject()
    def transport(request):
        seen.append(request)
        if str(request.url)==PROJECT_URL:
            assert json.loads(request.content)=={'metadata':{'ideType':'ANTIGRAVITY'}}
            return httpx.Response(200,json={'cloudaicompanionProject':'existing'})
        assert str(request.url)==MODELS_URL
        assert json.loads(request.content)=={'project':'existing'}
        return httpx.Response(200,json={'models':{
            'gemini-3.8-flash':{'quotaInfo':{'remainingFraction':0.8},'PRIVATE':'ACCOUNT'},
            'claude-sonnet':{},'gpt-oss':{},'auto':{},'gemini-3/invalid':{},
            'gemini-4-hydrogen':{},'gemini-4-invalid':None},'PRIVATE':'ACCOUNT'})
    async with httpx.AsyncClient(transport=httpx.MockTransport(transport),follow_redirects=True) as client:
        provider=AntigravityProvider(tokens,client=client)
        result=await provider.available_models()
        assert result['models']==['gemini-3.8-flash','gemini-4-hydrogen']
        assert result['catalog_access']=='available' and result['inference_requests']==0 and not result['ready']
        assert 'PRIVATE' not in json.dumps(result) and 'quotaInfo' not in json.dumps(result)
        assert tokens.saved==['existing']
        await provider.available_models()
    assert [str(r.url) for r in seen]==[PROJECT_URL,MODELS_URL,MODELS_URL]
    assert seen[0].headers['user-agent'].startswith('antigravity/ide/2.5.5 ')
    assert all(r.headers['user-agent'].startswith('antigravity/cli/1.3.4 ') for r in seen[1:])


@pytest.mark.asyncio
@pytest.mark.parametrize('operation',['read','write'])
async def test_project_store_binding_failure_is_safe_and_typed(operation):
    from kiro_unified.google_oauth import OAuthError
    class InvalidStore(OwnProject):
        def project_id(self):
            if operation=='read': raise OAuthError('auth_required')
            return None
        async def set_project(self,project): raise OAuthError('auth_required')
    seen=[]
    def transport(request):
        seen.append(str(request.url))
        return httpx.Response(200,json={'cloudaicompanionProject':'existing'})
    async with httpx.AsyncClient(transport=httpx.MockTransport(transport)) as client:
        with pytest.raises(ProviderError) as caught:
            await AntigravityProvider(InvalidStore(),client=client).available_models()
    assert caught.value.code=='auth_required'
    assert seen==([] if operation=='read' else [PROJECT_URL])


@pytest.mark.asyncio
async def test_catalog_disabled_account_does_not_fallback_or_generate():
    seen=[]
    def transport(request):
        seen.append(str(request.url))
        return httpx.Response(403,json={'error':{'status':'ACCOUNT_DISABLED','message':'PRIVATE'}})
    async with httpx.AsyncClient(transport=httpx.MockTransport(transport)) as client:
        with pytest.raises(ProviderError) as caught:
            await AntigravityProvider(OwnProject('existing'),client=client).available_models()
    assert caught.value.code=='account_disabled' and 'PRIVATE' not in str(caught.value)
    assert seen==[MODELS_URL]


@pytest.mark.asyncio
@pytest.mark.parametrize('tier', ['free-tier', 'standard-tier'])
async def test_explicit_setup_polls_only_returned_default_with_compatibility_metadata_without_billing(monkeypatch, tier):
    import kiro_unified.antigravity_provider as module
    monkeypatch.setattr(module, 'SETUP_POLL_SECONDS', 0)
    seen=[]; tokens=OwnProject(); attempts=0
    def transport(request):
        nonlocal attempts
        seen.append(request)
        if str(request.url)==PROJECT_URL:
            return httpx.Response(200,json={'allowedTiers':[{'id':tier,'isDefault':True}]})
        assert str(request.url)==ONBOARD_URL and json.loads(request.content)=={'tier_id':tier,'metadata':{'ide_type':'ANTIGRAVITY','ide_name':'antigravity','ide_version':'2.5.5'}}
        attempts+=1
        return httpx.Response(200,json={'done':False} if attempts==1 else
                              {'done':True,'response':{'cloudaicompanionProject':{'id':'existing-assigned'}}})
    async with httpx.AsyncClient(transport=httpx.MockTransport(transport)) as client:
        result=await AntigravityProvider(tokens,client=client).setup_project()
    assert tokens.saved==['existing-assigned'] and attempts==2
    assert result['configured'] and result['project_source']=='onboarding'
    assert not result['billing_api_called'] and result['inference_requests']==0 and not result['ready']
    assert 'existing-assigned' not in json.dumps(result)
    assert [str(r.url) for r in seen]==[PROJECT_URL,ONBOARD_URL,ONBOARD_URL]
    assert all(r.headers['user-agent'].startswith('antigravity/ide/2.5.5 ') for r in seen)


@pytest.mark.asyncio
@pytest.mark.parametrize('key',['cloudaicompanionProject','projectId','project'])
@pytest.mark.parametrize('wrapped',[False,True])
async def test_explicit_setup_accepts_only_valid_documented_project_shapes(key, wrapped):
    tokens=OwnProject();seen=[]
    def transport(request):
        seen.append(str(request.url))
        return httpx.Response(200,json={key:{'id':'already-existing'} if wrapped else 'already-existing'})
    async with httpx.AsyncClient(transport=httpx.MockTransport(transport)) as client:
        result=await AntigravityProvider(tokens,client=client).setup_project()
    assert tokens.saved==['already-existing'] and result['project_source']=='existing'
    assert seen==[PROJECT_URL]


@pytest.mark.asyncio
@pytest.mark.parametrize('tiers',[
    [], [{'id':'free-tier','isDefault':False}], [{'id':'paid-tier','isDefault':True}],
    [{'id':'unknown','isDefault':True}], [{'id':'free-tier','isDefault':'true'}],
    [{'id':'free-tier','isDefault':True},{'id':'standard-tier','isDefault':True}], None,
])
async def test_setup_never_falls_back_or_enrolls_unknown_nondefault_tier(tiers):
    seen=[];tokens=OwnProject()
    def transport(request):
        seen.append(str(request.url));return httpx.Response(200,json={'allowedTiers':tiers})
    async with httpx.AsyncClient(transport=httpx.MockTransport(transport)) as client:
        with pytest.raises(ProviderError) as error:
            await AntigravityProvider(tokens,client=client).setup_project()
    assert error.value.code=='project_required' and seen==[PROJECT_URL] and tokens.saved==[]


@pytest.mark.asyncio
@pytest.mark.parametrize('status,error,code',[
    (403,{'status':'ACCOUNT_DISABLED','message':'PRIVATE'},'account_disabled'),
    (401,{'status':'UNAUTHENTICATED','message':'PRIVATE'},'auth_required'),
    (429,{'status':'RESOURCE_EXHAUSTED','message':'PRIVATE'},'quota_exceeded'),
    (500,{'status':'INTERNAL','message':'PRIVATE'},'provider_error'),
])
async def test_setup_hard_errors_stop_without_retry_or_inference(status,error,code):
    seen=[];tokens=OwnProject()
    def transport(request):
        seen.append(str(request.url))
        if str(request.url)==PROJECT_URL:
            return httpx.Response(200,json={'allowedTiers':[{'id':'free-tier','isDefault':True}]})
        return httpx.Response(status,json={'error':error})
    async with httpx.AsyncClient(transport=httpx.MockTransport(transport)) as client:
        with pytest.raises(ProviderError) as caught:
            await AntigravityProvider(tokens,client=client).setup_project()
    assert caught.value.code==code and 'PRIVATE' not in str(caught.value)
    assert seen==[PROJECT_URL,ONBOARD_URL] and tokens.saved==[]


@pytest.mark.asyncio
async def test_setup_pending_operations_have_bounded_poll_count(monkeypatch):
    import kiro_unified.antigravity_provider as module
    monkeypatch.setattr(module,'SETUP_ATTEMPTS',3);monkeypatch.setattr(module,'SETUP_POLL_SECONDS',0)
    seen=[];tokens=OwnProject()
    def transport(request):
        seen.append(str(request.url))
        return httpx.Response(200,json={'allowedTiers':[{'id':'free-tier','isDefault':True}]} if str(request.url)==PROJECT_URL else {'done':False})
    async with httpx.AsyncClient(transport=httpx.MockTransport(transport)) as client:
        with pytest.raises(ProviderError) as caught:
            await AntigravityProvider(tokens,client=client).setup_project()
    assert caught.value.code=='timeout' and seen==[PROJECT_URL]+[ONBOARD_URL]*3 and tokens.saved==[]


class BoundProject(OwnProject):
    def __init__(self,project=None):
        super().__init__(project);self.binding='a'*64
    async def credential_snapshot(self):
        return {'access_token':'synthetic-bound-token','binding':self.binding,'project_id':self.project}
    async def validate_snapshot(self,binding):
        from kiro_unified.google_oauth import OAuthError
        if binding!=self.binding:raise OAuthError('auth_required')
    def project_id(self):raise AssertionError('Do not reread a bare project after taking the snapshot')
    async def set_project(self,project,*,binding=None):
        await self.validate_snapshot(binding)
        self.project=project;self.saved.append(project)


@pytest.mark.asyncio
async def test_snapshot_project_and_token_remain_one_account_for_generation():
    tokens=BoundProject('account-a-project');seen=[]
    def transport(request):
        seen.append(request)
        assert json.loads(request.content)['project']=='account-a-project'
        assert request.headers['authorization']=='Bearer synthetic-bound-token'
        return httpx.Response(200,json=completed())
    async with httpx.AsyncClient(transport=httpx.MockTransport(transport)) as client:
        await AntigravityProvider(tokens,client=client).generate(MESSAGES,[],model='gemini-3-test',cwd='/unused')
    assert [str(r.url) for r in seen]==[INFERENCE_URL] and tokens.calls==0


@pytest.mark.asyncio
@pytest.mark.parametrize('operation',['generate','catalog','setup'])
async def test_account_switch_during_project_discovery_cannot_publish_or_store_old_project(operation):
    tokens=BoundProject();seen=[]
    def transport(request):
        seen.append(str(request.url));tokens.binding='b'*64;tokens.project='account-b-project'
        return httpx.Response(200,json={'project':'account-a-project'})
    async with httpx.AsyncClient(transport=httpx.MockTransport(transport)) as client:
        provider=AntigravityProvider(tokens,client=client)
        with pytest.raises(ProviderError) as caught:
            if operation=='generate':await provider.generate(MESSAGES,[],model='gemini-3-test',cwd='/unused')
            elif operation=='catalog':await provider.available_models()
            else:await provider.setup_project()
    assert caught.value.code=='auth_required' and seen==[PROJECT_URL]
    assert tokens.saved==[] and tokens.project=='account-b-project'


@pytest.mark.asyncio
async def test_account_switch_during_inference_prevents_publication():
    tokens=BoundProject('account-a-project')
    def transport(request):
        tokens.binding='b'*64
        return httpx.Response(200,json=completed())
    async with httpx.AsyncClient(transport=httpx.MockTransport(transport)) as client:
        with pytest.raises(ProviderError) as caught:
            await AntigravityProvider(tokens,client=client).generate(MESSAGES,[],model='gemini-3-test',cwd='/unused')
    assert caught.value.code=='auth_required'


@pytest.mark.asyncio
@pytest.mark.parametrize('model,family', [('gemini-4-carbon-medium','cli/1.3.4'), ('gemini-4-hydrogen-sonar','ide/2.5.5'), ('gemini-3.8-flash-low','ide/2.5.5')])
async def test_generation_uses_reference_model_specific_client_family(model, family):
    seen=[]
    def transport(request):
        seen.append(request)
        return httpx.Response(200,json=completed())
    async with httpx.AsyncClient(transport=httpx.MockTransport(transport)) as client:
        await AntigravityProvider(OwnProject('existing'),client=client).generate(MESSAGES,[],model=model,cwd='/unused')
    assert len(seen)==1 and seen[0].headers['user-agent'].startswith('antigravity/'+family+' ')
