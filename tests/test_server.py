import asyncio
import json
from pathlib import Path

import pytest

from kiro_unified.providers import Action
from kiro_unified.rpc import RpcError
from kiro_unified.server import Server


class Host:
    def __init__(self, actions=()):
        self.actions = list(actions)
        self.notifications = []
        self.requests = []
        self.saved = {}

    async def notify(self, method, params):
        self.notifications.append((method, params))

    async def request(self, method, params, **kwargs):
        self.requests.append((method, params))
        if method == '_kiro_unified/state/save':
            self.saved[params['sessionId']] = json.loads(json.dumps(params['state']))
            return {'ok': True}
        if method == '_kiro_unified/state/load':
            return {'state': self.saved[params['sessionId']]}
        if method == '_kiro_unified/infer':
            return self.actions.pop(0)
        if method == '_kiro_unified/hook':
            return {'ok': True}
        return {'outcome': {'outcome': 'selected', 'optionId': 'reject_once'}}


def params(tmp_path, **metadata):
    return {'cwd': str(tmp_path), 'mcpServers': [], '_meta': {'kiro_unified': {
        'state_binding': 'synthetic-host-binding', 'agent_name': 'fixture', 'agent': {'name': 'fixture', 'prompt': 'KEEP-KIRO',
            'tools': ['fs_read', 'fs_write', 'execute_bash']}, **metadata}}}


@pytest.mark.asyncio
async def test_host_settings_required(tmp_path):
    server = Server(state_dir=tmp_path / 'state')
    server.peer = Host()
    with pytest.raises(RpcError, match='projected'):
        await server.create({'cwd': str(tmp_path), 'mcpServers': []})


@pytest.mark.asyncio
async def test_broker_owns_inference_and_preserves_config_after_model_change(tmp_path):
    server = Server(state_dir=tmp_path / 'state')
    server.peer = Host([{'text': 'first', 'tool': None, 'arguments': {}},
                        {'text': 'second', 'tool': None, 'arguments': {}}])
    result = await server.create(params(tmp_path))
    sid = result['sessionId']
    await server.dispatch('session/prompt', {'sessionId': sid, 'prompt': [{'type': 'text', 'text': 'hi'}]})
    await server.dispatch('session/set_config_option', {'sessionId': sid, 'configId': 'model', 'value': 'claude-login/auto'})
    await server.dispatch('session/prompt', {'sessionId': sid, 'prompt': [{'type': 'text', 'text': 'next'}]})
    calls = [body for method, body in server.peer.requests if method == '_kiro_unified/infer']
    assert [c['model'] for c in calls] == ['codex-login/auto', 'claude-login/auto']
    assert all('KEEP-KIRO' in c['messages'][0]['content'] for c in calls)
    assert any(update['update']['sessionUpdate'] == 'config_option_update' for _, update in server.peer.notifications)
    await server.close()


@pytest.mark.asyncio
async def test_side_ceiling_survives_reload_and_mode_change(tmp_path):
    server = Server(state_dir=tmp_path / 'state')
    server.peer = Host()
    result = await server.create(params(tmp_path, read_only=True))
    sid = result['sessionId']
    with pytest.raises(RpcError, match='immutable'):
        await server.dispatch('session/set_config_option', {'sessionId': sid, 'configId': 'mode', 'value': 'standard'})
    assert 'fs_write' not in server.sessions[sid].tools
    assert 'execute_bash' not in server.sessions[sid].tools
    await server.dispatch('session/close', {'sessionId': sid})
    loaded = await server.create({**params(tmp_path, read_only=False), 'sessionId': sid}, load=True)
    assert loaded['modes']['currentModeId'] == 'read-only'
    await server.close()


@pytest.mark.asyncio
async def test_unknown_approval_cannot_execute(tmp_path):
    target = tmp_path / 'never.txt'
    server = Server(state_dir=tmp_path / 'state')
    server.peer = Host([{'text': '', 'tool': 'fs_write', 'arguments': {'path': str(target), 'content': 'bad'}},
                        {'text': 'stopped', 'tool': None, 'arguments': {}}])
    result = await server.create(params(tmp_path))
    await server.dispatch('session/prompt', {'sessionId': result['sessionId'], 'prompt': [{'type': 'text', 'text': 'write'}]})
    assert not target.exists()
    assert any(method == 'session/request_permission' for method, _ in server.peer.requests)
    await server.close()


@pytest.mark.asyncio
async def test_sessions_store_no_spec_secrets(tmp_path):
    server = Server(state_dir=tmp_path / 'state')
    server.peer = Host()
    fixture = params(tmp_path)
    fixture['_meta']['kiro_unified']['agent']['mcpServers'] = {'disabled': {'env': {'TOKEN': 'synthetic-secret'}}}
    result = await server.create(fixture)
    persisted = json.dumps(server.peer.saved[result['sessionId']])
    assert 'synthetic-secret' not in persisted
    assert 'mcpServers' not in persisted
    assert not (tmp_path / 'state').exists()
    assert 'synthetic-host-binding' not in persisted
    await server.close()


@pytest.mark.parametrize('bad', ['../../escape', '/tmp/path', 'bad', 'codex-login/\nmodel'])
def test_invalid_identifiers(bad, tmp_path):
    server = Server(state_dir=tmp_path / 'state')
    with pytest.raises((RpcError, ValueError)):
        server._path(bad)


@pytest.mark.asyncio
async def test_cancel_stops_model_request(tmp_path):
    class Waiting(Host):
        async def request(self, method, params, **kwargs):
            if method == '_kiro_unified/infer':
                await asyncio.Event().wait()
            return await super().request(method, params, **kwargs)
    server = Server(state_dir=tmp_path / 'state')
    server.peer = Waiting()
    result = await server.create(params(tmp_path))
    sid = result['sessionId']
    request = asyncio.create_task(server.dispatch('session/prompt', {'sessionId': sid, 'prompt': [{'type': 'text', 'text': 'wait'}]}))
    await asyncio.sleep(0)
    await server.dispatch('session/cancel', {'sessionId': sid})
    assert (await asyncio.wait_for(request, 2))['stopReason'] == 'cancelled'
    await server.close()


@pytest.mark.asyncio
async def test_threaded_stdio_reader_and_error_do_not_block_event_loop():
    import io
    import threading
    from kiro_unified.server import _ThreadedReader, _daemon_io
    assert await _ThreadedReader(io.BytesIO(b'{"fixture":true}\n')).readline() == b'{"fixture":true}\n'
    entered, release = threading.Event(), threading.Event()
    def blocking():
        entered.set()
        release.wait(3)
    task = asyncio.create_task(_daemon_io(blocking))
    while not entered.is_set():
        await asyncio.sleep(0.001)
    task.cancel()
    with pytest.raises(asyncio.CancelledError):
        await asyncio.wait_for(task, 0.5)
    release.set()
    def failure():
        raise OSError('synthetic IO failure')
    with pytest.raises(OSError, match='synthetic IO failure'):
        await _daemon_io(failure)


def test_installed_module_stdio_initialize_and_eof():
    import os
    import subprocess
    import sys
    message = json.dumps({'jsonrpc': '2.0', 'id': 1, 'method': 'initialize', 'params': {}}) + '\n'
    # Keep stdin open long enough for the concurrent Peer dispatcher to answer;
    # communicate() would close it before the response task gets a turn.
    process = subprocess.Popen([sys.executable, '-m', 'kiro_unified.server'],
                               stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.PIPE,
                               env={**os.environ, 'PYTHONUNBUFFERED': '1'})
    try:
        process.stdin.write(message.encode()); process.stdin.flush()
        import concurrent.futures
        executor = concurrent.futures.ThreadPoolExecutor(max_workers=1)
        try:
            response = json.loads(executor.submit(process.stdout.readline).result(timeout=10))
        finally:
            executor.shutdown(wait=False)
        assert response['id'] == 1 and response['result']['protocolVersion'] == 1
        process.stdin.close()
        assert process.wait(timeout=10) == 0
        assert process.stderr.read() == b''
    finally:
        if process.poll() is None:
            process.kill(); process.wait(timeout=5)
