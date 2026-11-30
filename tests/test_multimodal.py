import base64
import json
from pathlib import Path
import os

import httpx
import pytest

from kiro_unified import providers as p
from kiro_unified.messages import canonical_messages, image_payload, MAX_IMAGE_BYTES
from kiro_unified.permission_catalog import expand_policies, project_agent, CATALOG_NAME
from kiro_unified.policy import Policy, PolicyError, spec_from_dict
from kiro_unified.private_storage import create_private, private_directory
from kiro_unified.server import Server

PNG = 'iVBORw0KGgoAAAANSUhEUgAAAAEAAAABCAQAAAC1HAwCAAAAC0lEQVR42mP8/x8AAwMCAO+aX1sAAAAASUVORK5CYII='
IMAGE = {'mimeType': 'image/png', 'data': PNG}
MESSAGES = [{'role': 'system', 'content': 'Keep Crew settings.'}, {'role': 'user', 'content': 'Describe this pixel.', 'images': [IMAGE]}]
FINAL = {'text': 'A pixel.', 'tool': None, 'arguments_json': '{}'}


@pytest.mark.parametrize('route,key,response', [
    ('openai-api', 'OPENAI_API_KEY', {'output': [{'type': 'message', 'content': [{'type': 'output_text', 'text': 'A pixel.'}]}], 'usage': {'input_tokens': 7, 'output_tokens': 3, 'total_tokens': 10}}),
    ('anthropic-api', 'ANTHROPIC_API_KEY', {'content': [{'type': 'text', 'text': 'A pixel.'}], 'usage': {'input_tokens': 7, 'output_tokens': 3}}),
    ('gemini-api', 'GEMINI_API_KEY', {'candidates': [{'content': {'parts': [{'text': 'A pixel.'}]}, 'finishReason': 'STOP'}], 'usageMetadata': {'promptTokenCount': 7, 'candidatesTokenCount': 3, 'totalTokenCount': 10}}),
])
@pytest.mark.asyncio
async def test_api_images_use_native_parts_and_real_usage(route, key, response):
    bodies = []
    def handle(request):
        bodies.append(json.loads(request.content))
        return httpx.Response(200, json=response)
    async with httpx.AsyncClient(transport=httpx.MockTransport(handle)) as client:
        provider = p.APIProvider(route, client=client, credentials={key: 'synthetic-key'})
        assert (await provider.generate(MESSAGES, [], model='image-model', cwd='/')).text == 'A pixel.'
        assert provider.latest_usage['input_tokens'] == 7
        assert provider.latest_usage['output_tokens'] == 3
    body = bodies[0]
    if route == 'openai-api':
        assert body['input'][1]['content'][1] == {'type': 'input_image', 'image_url': 'data:image/png;base64,' + PNG}
        assert body['store'] is False
    elif route == 'anthropic-api':
        assert body['messages'][0]['content'][0]['source'] == {'type': 'base64', 'media_type': 'image/png', 'data': PNG}
    else:
        assert body['contents'][0]['parts'][0] == {'inlineData': IMAGE}


@pytest.mark.parametrize('image', [
    {'mimeType': 'image/png', 'data': '!invalid!'},
    {'mimeType': 'image/svg+xml', 'data': PNG},
    {'mimeType': 'image/jpeg', 'data': PNG},
    {'mimeType': 'image/png', 'data': PNG, 'url': 'https://example.invalid/private'},
])
def test_bad_images_are_refused_without_loading_urls(image):
    with pytest.raises(ValueError):
        image_payload(image)


def test_images_cannot_hide_in_system_tool_or_unbounded_history():
    for role in ('system', 'tool', 'assistant'):
        with pytest.raises(ValueError):
            canonical_messages([{'role': role, 'content': '', 'images': [IMAGE]}])
    with pytest.raises(ValueError):
        canonical_messages([{'role': 'user', 'content': '', 'images': [IMAGE] * 5}])
    with pytest.raises(ValueError):
        image_payload({'mimeType': 'image/png', 'data': base64.b64encode(b'\x89PNG\r\n\x1a\n' + b'x' * MAX_IMAGE_BYTES).decode()})


@pytest.mark.asyncio
async def test_codex_image_is_private_native_attachment_not_base64_prompt(tmp_path, monkeypatch):
    monkeypatch.setenv('KIRO_CODEX_INFERENCE_BIN', str(tmp_path / 'codex'))
    (tmp_path / 'codex').touch()
    monkeypatch.setenv('KIRO_UNIFIED_SCRATCH', str(tmp_path))
    attached = []
    async def run(argv, *, prompt='', **kwargs):
        if '--help' in argv:
            return '--kiro-inference-only --image'
        image = Path(argv[argv.index('--image') + 1])
        attached.append(image)
        assert image.read_bytes() == base64.b64decode(PNG)
        assert PNG not in prompt and '--tools' not in argv
        assert '--kiro-inference-only' in argv
        Path(argv[argv.index('--output-last-message') + 1]).write_text(json.dumps({'text':'A pixel.','tool':None,'arguments_tree':[]}))
        return json.dumps({'type': 'turn.completed', 'usage': {'input_tokens': 10, 'output_tokens': 2}})
    monkeypatch.setattr(p, '_run_cli', run)
    provider = p.LoginProvider('codex-login')
    assert (await provider.generate(MESSAGES, [], model='auto', cwd='/')).text == 'A pixel.'
    assert provider.latest_usage == {'input_tokens': 10, 'output_tokens': 2}
    assert not attached[0].exists()


@pytest.mark.asyncio
async def test_claude_inline_image_uses_stream_json_with_native_tools_disabled(tmp_path, monkeypatch):
    monkeypatch.setenv('KIRO_UNIFIED_SCRATCH', str(tmp_path))
    monkeypatch.setattr(p.shutil, 'which', lambda name: '/trusted/' + name)
    async def run(argv, *, prompt='', **kwargs):
        if '--help' in argv:
            return '--safe-mode --tools --strict-mcp-config --json-schema --no-session-persistence --input-format --output-format'
        assert argv[argv.index('--tools') + 1] == ''
        assert argv[argv.index('--input-format') + 1] == 'stream-json'
        assert argv[argv.index('--output-format') + 1] == 'stream-json'
        wire = json.loads(prompt)
        assert wire['type'] == 'user'
        assert wire['message']['content'][0] == {'type': 'image', 'source': {'type': 'base64', 'media_type': 'image/png', 'data': PNG}}
        assert PNG not in wire['message']['content'][1]['text']
        return json.dumps({'type': 'result', 'is_error': False, 'structured_output': FINAL}) + '\n'
    monkeypatch.setattr(p, '_run_cli', run)
    assert (await p.LoginProvider('claude-login').generate(MESSAGES, [], model='auto', cwd='/')).text == 'A pixel.'


@pytest.mark.asyncio
async def test_gemini_cli_refuses_images_before_any_cli_request(monkeypatch):
    async def unexpected(*args, **kwargs):
        pytest.fail('An unsupported image request must never launch the CLI')
    monkeypatch.setattr(p, '_run_cli', unexpected)
    with pytest.raises(p.ProviderError, match='image input contract'):
        await p.LoginProvider('gemini-login').generate(MESSAGES, [], model='auto', cwd='/')


@pytest.mark.parametrize('status,enum,code', [(400, 'API_KEY_INVALID', 'auth_required'), (429, 'RESOURCE_EXHAUSTED', 'quota_exceeded'), (404, 'MODEL_NOT_FOUND', 'model_unavailable')])
@pytest.mark.asyncio
async def test_safe_provider_machine_codes_never_echo_raw_error(status, enum, code):
    def handle(request):
        return httpx.Response(status, json={'error': {'message': 'PRIVATE-SECRET-IN-ERROR', 'details': [{'reason': enum}]}})
    async with httpx.AsyncClient(transport=httpx.MockTransport(handle)) as client:
        provider = p.APIProvider('gemini-api', client=client, credentials={'GEMINI_API_KEY': 'test-key'})
        with pytest.raises(p.ProviderError) as error:
            await provider.generate([{'role': 'user', 'content': 'test'}], [], model='model', cwd='/')
        assert error.value.code == code
        assert 'PRIVATE-SECRET' not in str(error.value)


def test_named_bundle_expansion_keeps_deny_and_never_expands_tools(tmp_path):
    agent = {'name': 'fixture', 'tools': ['fs_read'], 'permissions': {'policies': ['guard'], 'rules': [{'capability': 'filesystem', 'effect': 'allow'}]}}
    catalog = {'schema': 1, 'policies': {'guard': {'rules': [{'capability': 'fs_write', 'effect': 'deny'}]}}}
    projected = expand_policies(agent, catalog)
    policy = Policy(spec_from_dict(projected, name='fixture', cwd=str(tmp_path)), str(tmp_path))
    with pytest.raises(PolicyError):
        policy.check('fs_write', {'path': 'file'})
    assert agent['permissions']['policies'] == ['guard']
    with pytest.raises(PolicyError, match='not defined'):
        expand_policies(agent, {'schema': 1, 'policies': {}})


def test_host_named_catalog_must_be_private_and_explicit(tmp_path):
    home = tmp_path / 'crew'
    folder = private_directory(home / 'auth-store-staging')
    path = folder / CATALOG_NAME
    agent = {'tools': ['fs_read'], 'permissions': {'policies': ['guard']}}
    with pytest.raises(ValueError, match='owner-only'):
        project_agent(agent, home)
    create_private(path, json.dumps({'schema': 1, 'policies': {'guard': {'rules': [{'capability': 'shell', 'effect': 'deny'}]}}}).encode())
    assert project_agent(agent, home)['permissions']['rules'][0]['effect'] == 'deny'


@pytest.mark.asyncio
async def test_acp_image_history_survives_host_save_and_restore(tmp_path):
    class Host:
        def __init__(self):
            self.saved, self.inferred = {}, []
        async def notify(self, *args):
            pass
        async def request(self, method, params, **kwargs):
            if method == '_kiro_unified/state/save':
                self.saved[params['sessionId']] = json.loads(json.dumps(params['state']))
                return {'ok': True}
            if method == '_kiro_unified/state/load':
                return {'state': self.saved[params['sessionId']]}
            if method == '_kiro_unified/infer':
                self.inferred.append(params)
                return {'text': 'A pixel.', 'tool': None, 'arguments': {}}
            return {'ok': True}
    home = Host()
    server = Server();server.peer = home
    metadata = {'state_binding': 'trusted-fixture', 'agent': {'name': 'fixture', 'tools': ['fs_read']}, 'model': 'openai-api/image-model'}
    request = {'cwd': str(tmp_path), 'mcpServers': [], '_meta': {'kiro_unified': metadata}}
    sid = (await server.create(request))['sessionId']
    await server.dispatch('session/prompt', {'sessionId': sid, 'prompt': [{'type': 'text', 'text': 'Look'}, {'type': 'image', **IMAGE}]})
    assert home.inferred[0]['messages'][-1]['images'] == [IMAGE]
    assert home.saved[sid]['history'][0]['images'] == [IMAGE]
    await server.close()
    restored = Server();restored.peer = home
    await restored.create({**request, 'sessionId': sid}, load=True)
    assert restored.sessions[sid].history[0]['images'] == [IMAGE]
    await restored.close()


@pytest.mark.asyncio
async def test_extended_command_hook_events_run_in_common_engine(tmp_path):
    from kiro_unified.engine import Engine
    from kiro_unified.policy import spec_from_dict
    import shlex
    command = lambda name: 'printf ' + shlex.quote(name + '\n') + ' >> events.txt'
    docs = [{'trigger': trigger, 'action': {'type': 'command', 'command': command(label)}} for trigger, label in [
        ('PreTaskExec', 'pre-task'), ('PostTaskExec', 'post-task'), ('PostFileCreate', 'create'), ('PostFileSave', 'save'), ('SessionEnd', 'end'), ('Manual', 'manual')]]
    spec = spec_from_dict({'tools': ['fs_write', 'execute_bash'], 'hooks': docs}, name='fixture', cwd=str(tmp_path))
    class Provider:
        async def generate(self, *args, **kwargs):return p.Action(text='Done')
    async def approve(*args):return True
    async def emit(*args):pass
    engine = Engine(spec, str(tmp_path), 'openai-api/model', Provider(), approve, emit)
    await engine.start([])
    await engine.execute('execute_bash', {'command': 'printf safe'})
    await engine.execute('fs_write', {'path': 'note.txt', 'content': 'one'})
    await engine.execute('fs_write', {'path': 'note.txt', 'content': 'two'})
    await engine.run_hook('manual', '', {})
    await engine.turn('finish')
    await engine.close()
    assert (tmp_path / 'events.txt').read_text().splitlines() == ['pre-task', 'post-task', 'create', 'save', 'manual', 'end']


@pytest.mark.skipif(os.name != 'nt', reason='Native Windows case-insensitive filesystem policy')
def test_windows_path_permission_and_tool_settings_resist_case_aliases(tmp_path):
    (tmp_path / 'private').mkdir()
    (tmp_path / 'private/secret.txt').write_text('unchanged')
    data = {'tools': ['fs_read', 'fs_write'], 'permissions': {'rules': [
        {'capability': 'filesystem', 'effect': 'allow'},
        {'capability': 'fs_read', 'effect': 'deny', 'match': ['private/**']},
        {'capability': 'fs_write', 'effect': 'deny', 'match': ['private/**']} ]}}
    policy = Policy(spec_from_dict(data, name='fixture', cwd=str(tmp_path)), str(tmp_path))
    for tool in ('fs_read', 'fs_write'):
        with pytest.raises(PolicyError, match='denied'):
            policy.check(tool, {'path': 'PRIVATE/SECRET.TXT'})
    for tool in ('fs_read', 'fs_write'):
        data = {'tools': [tool], 'toolsSettings': {tool: {'deniedPaths': ['private/**']}}}
        policy = Policy(spec_from_dict(data, name='fixture', cwd=str(tmp_path)), str(tmp_path))
        with pytest.raises(PolicyError):
            policy.check(tool, {'path': 'PRIVATE/secret.txt'})
    data = {'tools': ['fs_write'], 'toolsSettings': {'fs_write': {'allowedPaths': ['PRIVATE/**'], 'fallbackAction': 'deny'}}}
    Policy(spec_from_dict(data, name='fixture', cwd=str(tmp_path)), str(tmp_path)).check('fs_write', {'path': 'private/secret.txt'})
    from kiro_unified.policy import _permission_glob
    assert not _permission_glob('server/UpperTool', 'server/uppertool')


@pytest.mark.asyncio
async def test_catalog_allow_does_not_skip_crew_approval(tmp_path):
    from kiro_unified.engine import Engine
    data = expand_policies({'tools': ['fs_write'], 'permissions': {'policies': ['grant']}},
        {'schema': 1, 'policies': {'grant': {'rules': [{'capability': 'all', 'effect': 'allow'}]}}})
    spec = spec_from_dict(data, name='fixture', cwd=str(tmp_path))
    calls = []
    async def refuse(*args):calls.append(args);return False
    async def emit(*args):pass
    engine = Engine(spec, str(tmp_path), 'openai-api/model', object(), refuse, emit)
    await engine.start([])
    with pytest.raises(PermissionError):
        await engine.execute('fs_write', {'path': 'must-not-exist', 'content': 'denied'})
    assert calls and not (tmp_path / 'must-not-exist').exists()
    await engine.close()


@pytest.mark.skipif(os.name != 'nt' and __import__('sys').platform != 'darwin', reason='Windows or Darwin filesystem case aliases')
def test_case_alias_deny_never_widens_excluded_path(tmp_path):
    (tmp_path / 'private').mkdir()
    (tmp_path / 'private/note.txt').write_text('unchanged')
    data = {'tools': ['fs_read'], 'permissions': {'rules': [{'capability': 'fs_read', 'effect': 'deny', 'match': ['private/**'], 'exclude': ['private/public/**']}]}}
    policy = Policy(spec_from_dict(data, name='fixture', cwd=str(tmp_path)), str(tmp_path))
    with pytest.raises(PolicyError, match='denied'):
        policy.check('fs_read', {'path': 'PRIVATE/note.txt'})


@pytest.mark.parametrize('vendor', ['openai', 'anthropic', 'gemini'])
def test_image_only_message_does_not_emit_empty_native_text_blocks(vendor):
    content = p._content({'role': 'user', 'content': '', 'images': [IMAGE]}, vendor)
    assert len(content) == 1
    assert content[0].get('text') != ''


@pytest.mark.asyncio
async def test_injected_client_cannot_redirect_provider_keys_to_another_origin():
    requests = []
    def handle(request):
        requests.append(request)
        return httpx.Response(302, headers={'Location': 'https://elsewhere.invalid/collect'})
    async with httpx.AsyncClient(transport=httpx.MockTransport(handle), follow_redirects=True) as client:
        provider = p.APIProvider('anthropic-api', client=client, credentials={'ANTHROPIC_API_KEY': 'synthetic-secret'})
        with pytest.raises(p.ProviderError, match='HTTP 302'):
            await provider.generate([{'role': 'user', 'content': 'test'}], [], model='model', cwd='/')
    assert len(requests) == 1 and requests[0].url.host == 'api.anthropic.com'
