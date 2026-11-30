import asyncio
import json

import httpx
import pytest

from kiro_unified.opencodex_config import configure_connection
from kiro_unified.opencodex_provider import OpenCodexProvider
from kiro_unified.providers import ProviderError, make_provider


TOOLS = [{'name': '@crew/read', 'inputSchema': {'type': 'object', 'properties': {'path': {'type': 'string'}}, 'required': ['path'], 'additionalProperties': False}}]
MESSAGES = [{'role': 'user', 'content': 'synthetic prompt'}]
PNG = 'iVBORw0KGgoAAAANSUhEUgAAAAEAAAABCAQAAAC1HAwCAAAAC0lEQVR42mP8/x8AAwMCAO+aX1sAAAAASUVORK5CYII='


def response(output=None, **extra):
    return {'status': 'completed', 'output': output if output is not None else [
        {'type': 'message', 'role': 'assistant', 'content': [{'type': 'output_text', 'text': 'Done'}]}], **extra}


@pytest.fixture
def home(tmp_path):
    configure_connection('http://localhost:10100/v1', api_key='synthetic-local-key', home=tmp_path)
    return tmp_path


async def call(home, handler, *, tools=TOOLS, messages=MESSAGES, effort=''):
    async with httpx.AsyncClient(transport=httpx.MockTransport(handler)) as client:
        provider = OpenCodexProvider(home, client=client)
        action = await provider.generate(messages, tools, model='google/gemini-3.1-pro', cwd='/unused', effort=effort)
        return provider, action


async def test_native_call_images_and_exact_local_auth_boundary(home, monkeypatch):
    monkeypatch.setenv('OPENAI_API_KEY', 'forbidden-environment-key')
    monkeypatch.setenv('HTTP_PROXY', 'http://untrusted.invalid:1234')
    captured = []
    def handler(request):
        captured.append(request)
        return httpx.Response(200, json=response([{'type': 'function_call', 'name': 'tool_0', 'arguments': '{"path":"README"}'}],
                                               usage={'input_tokens': 10, 'output_tokens': 2, 'total_tokens': 12}))
    provider, action = await call(home, handler, messages=[{'role': 'user', 'content': '', 'images': [{'mimeType': 'image/png', 'data': PNG}]}])
    assert action.tool == '@crew/read' and action.arguments == {'path': 'README'}
    assert provider.latest_usage == {'input_tokens': 10, 'output_tokens': 2, 'total_tokens': 12}
    request, = captured
    assert str(request.url) == 'http://127.0.0.1:10100/v1/responses'
    assert request.headers['X-OpenCodex-API-Key'] == 'synthetic-local-key'
    assert 'authorization' not in request.headers and 'x-api-key' not in request.headers
    body = json.loads(request.content)
    assert body['model'] == 'google/gemini-3.1-pro'
    assert body['stream'] is False and body['store'] is False and body['parallel_tool_calls'] is False
    assert body['tools'][0]['type'] == 'function' and body['tools'][0]['parameters'] == TOOLS[0]['inputSchema']
    assert body['input'][0]['content'] == [{'type': 'input_image', 'image_url': 'data:image/png;base64,' + PNG}]
    assert 'forbidden' not in request.content.decode()


@pytest.mark.parametrize('usage', [None, {}, {'input_tokens': 0, 'output_tokens': 0, 'total_tokens': 0}])
async def test_missing_and_proxy_placeholder_usage_remain_unknown(home, usage):
    provider, action = await call(home, lambda r: httpx.Response(200, json=response(usage=usage)))
    assert action.text == 'Done' and provider.latest_usage is None


@pytest.mark.parametrize('payload', [
    response([{'type': 'local_shell_call', 'action': {'command': 'do not execute'}}]),
    response([{'type': 'mcp_call'}]),
    response([{'type': 'function_call', 'name': 'not-offered', 'arguments': '{}'}]),
    response([{'type': 'function_call', 'name': {'malformed': 'name'}, 'arguments': '{}'}]),
    response([{'type': 'function_call', 'name': 'tool_0', 'arguments': '{"path":7}'}]),
    response([{'type': 'function_call', 'name': 'tool_0', 'arguments': '{}'}] * 2),
    response(status='incomplete'), response(status='failed'), response(status='in_progress'),
    response([{'type': 'message', 'role': 'assistant', 'content': [{'type': 'tool_use'}]}]),
])
async def test_refuses_hosted_unknown_parallel_and_incomplete_decisions(home, payload):
    with pytest.raises(ProviderError):
        await call(home, lambda r: httpx.Response(200, json=payload))


@pytest.mark.parametrize('status,code', [(401, 'auth_required'), (403, 'organization_denied'), (429, 'quota_exceeded'), (404, 'model_unavailable'), (302, 'provider_error')])
async def test_http_failures_are_sanitized_never_retried_or_redirected(home, status, code):
    requests = []
    def handler(request):
        requests.append(request)
        return httpx.Response(status, headers={'location': 'https://forbidden.invalid'}, json={'error': {'message': 'secret prompt token raw URL'}})
    with pytest.raises(ProviderError) as failed:
        await call(home, handler)
    assert failed.value.code == code and 'secret' not in str(failed.value)
    assert len(requests) == 1


@pytest.mark.parametrize('error', [httpx.ConnectError, httpx.ReadError, httpx.WriteError, httpx.ReadTimeout])
async def test_ambiguous_transport_failures_never_replay_inference(home, error):
    count = 0
    def handler(request):
        nonlocal count
        count += 1
        raise error('sensitive raw error', request=request)
    with pytest.raises(ProviderError) as failed:
        await call(home, handler)
    assert count == 1 and 'sensitive' not in str(failed.value)


async def test_cancellation_propagates_without_retry(home):
    entered = asyncio.Event()
    async def handler(request):
        entered.set()
        await asyncio.Event().wait()
    task = asyncio.create_task(call(home, handler))
    await entered.wait()
    task.cancel()
    with pytest.raises(asyncio.CancelledError):
        await task


async def test_explicit_effort_requires_exact_advertised_model_and_level(home):
    requests = []
    def handler(request):
        requests.append(request)
        if request.method == 'GET':
            return httpx.Response(200, json={'data': [{'id': 'google/gemini-3.1-pro', 'supports_reasoning_effort': True,
                                                     'reasoning_efforts': [{'value': 'high'}]}]})
        assert json.loads(request.content)['reasoning'] == {'effort': 'high'}
        return httpx.Response(200, json=response())
    await call(home, handler, effort='high')
    assert [r.method for r in requests] == ['GET', 'POST']
    requests.clear()
    with pytest.raises(ProviderError) as failed:
        await call(home, handler, effort='low')
    assert failed.value.code == 'cli_incompatible' and [r.method for r in requests] == ['GET']


@pytest.mark.parametrize('row,model', [
    ({'id': 'gpt-6.2-sol', 'owned_by': 'openai'}, 'openai/gpt-6.2-sol'),
    ({'id': 'display-alias', 'native_id': 'google/gemini-3.1-pro', 'owned_by': 'google'}, 'google/gemini-3.1-pro'),
])
async def test_effort_catalog_uses_canonical_native_identity(home, row, model):
    requests = []
    def handler(request):
        requests.append(request)
        if request.method == 'GET':
            return httpx.Response(200, json={'data': [{**row, 'supports_reasoning_effort': True, 'reasoning_efforts': [{'value': 'high'}]}]})
        assert json.loads(request.content)['model'] == model
        return httpx.Response(200, json=response())
    async with httpx.AsyncClient(transport=httpx.MockTransport(handler)) as client:
        await OpenCodexProvider(home, client=client).generate(MESSAGES, [], model=model, cwd='/unused', effort='high')
    assert [r.method for r in requests] == ['GET', 'POST']


async def test_private_configuration_changed_midrequest_withholds_result(home):
    def handler(request):
        configure_connection('http://127.0.0.1:10101/v1', home=home, replace=True)
        return httpx.Response(200, json=response())
    with pytest.raises(ProviderError) as failed:
        await call(home, handler)
    assert failed.value.code == 'setup_required'


async def test_response_size_is_bounded(home):
    from kiro_unified.providers import MAX_OUTPUT_BYTES
    with pytest.raises(ProviderError, match='size limit'):
        await call(home, lambda r: httpx.Response(200, content=b'x' * (MAX_OUTPUT_BYTES + 1)))


@pytest.mark.parametrize('code', ['account_disabled', 'context_length_exceeded'])
async def test_machine_errors_are_actionable_without_exposing_message(home, code):
    with pytest.raises(ProviderError) as failed:
        await call(home, lambda r: httpx.Response(400, json={'error': {'code': code, 'message': 'private upstream content'}}))
    assert failed.value.code == ('context_limit' if code == 'context_length_exceeded' else code)
    assert 'private upstream' not in str(failed.value)


async def test_reuse_clears_prior_usage_on_failure(home):
    results = [httpx.Response(200, json=response(usage={'input_tokens': 7})), httpx.Response(503)]
    async with httpx.AsyncClient(transport=httpx.MockTransport(lambda r: results.pop(0))) as client:
        provider = OpenCodexProvider(home, client=client)
        await provider.generate(MESSAGES, [], model='google/gemini-3.1-pro', cwd='/unused')
        assert provider.latest_usage == {'input_tokens': 7}
        with pytest.raises(ProviderError):
            await provider.generate(MESSAGES, [], model='google/gemini-3.1-pro', cwd='/unused')
        assert provider.latest_usage is None


async def test_missing_connection_never_uses_generic_credentials(tmp_path, monkeypatch):
    monkeypatch.setenv('KIROCREW_HOME', str(tmp_path))
    monkeypatch.setenv('OPENAI_API_KEY', 'forbidden')
    provider = make_provider('opencodex', credentials={'OPENAI_API_KEY': 'also-forbidden'})
    assert isinstance(provider.provider, OpenCodexProvider)
    with pytest.raises(ProviderError) as failed:
        await provider.generate(MESSAGES, [], model='google/gemini-3.1-pro', cwd='/unused')
    assert failed.value.code == 'setup_required'
