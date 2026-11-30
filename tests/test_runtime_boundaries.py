import asyncio
import json
import os
from pathlib import Path
import shlex
import signal

import pytest

from kiro_unified.processes import shell_argv
from kiro_unified.engine import Engine
from kiro_unified.policy import AgentSpec
from kiro_unified.providers import Action, Provider
from kiro_unified.rpc import Peer
from kiro_unified.server import Server
from kiro_unified.server import BrokerProvider


class Host:
    def __init__(self):
        self.notifications = []
        self.saved = {}

    async def notify(self, method, params):
        self.notifications.append((method, params))

    async def request(self, method, params, **kwargs):
        if method == '_kiro_unified/state/save':
            self.saved[params['sessionId']] = json.loads(json.dumps(params['state']))
        if method == '_kiro_unified/state/load':
            return {'state': self.saved[params['sessionId']]}
        return {'ok': True}


def spec_params(root):
    return {'cwd': str(root), 'mcpServers': [], '_meta': {'kiro_unified': {
        'state_binding': 'synthetic-host-binding', 'agent': {'name': 'fixture', 'tools': ['fs_read', 'fs_write']}, 'agent_name': 'fixture'}}}


@pytest.mark.asyncio
async def test_current_readonly_state_persists_separately_from_side_ceiling(tmp_path):
    server = Server(state_dir=tmp_path / 'state')
    server.peer = Host()
    created = await server.create(spec_params(tmp_path))
    sid = created['sessionId']
    await server.dispatch('session/set_config_option', {'sessionId': sid, 'configId': 'mode', 'value': 'read-only'})
    await server.dispatch('session/close', {'sessionId': sid})
    saved = server.peer.saved[sid]
    assert not (tmp_path / 'state').exists()
    assert saved['read_only'] is True
    assert saved['read_only_ceiling'] is False
    await server.create({**spec_params(tmp_path), 'sessionId': sid}, load=True)
    assert 'fs_write' not in server.sessions[sid].tools
    await server.close()


@pytest.mark.asyncio
async def test_steering_invalidates_an_inflight_write_proposal(tmp_path):
    started, release = asyncio.Event(), asyncio.Event()
    class Waiting(Provider):
        async def generate(self, messages, tools, **kwargs):
            if len(messages) < 3:
                started.set()
                await release.wait()
                return Action(tool='fs_write', arguments={'path': str(tmp_path / 'never'), 'content': 'bad'})
            assert messages[-1]['content'] == 'STOP-WRITE'
            return Action(text='stopped')
    approvals = []
    async def approve(*args):
        approvals.append(args)
        return True
    async def emit(_):
        pass
    engine = Engine(AgentSpec('fixture', tools=['fs_write']), str(tmp_path), 'test/auto', Waiting(), approve, emit)
    await engine.start([])
    turn = asyncio.create_task(engine.turn('write'))
    await started.wait()
    engine.steering.append('STOP-WRITE')
    release.set()
    assert await turn == 'stopped'
    assert not approvals and not (tmp_path / 'never').exists()


@pytest.mark.asyncio
@pytest.mark.skipif(os.name != "posix", reason="POSIX ps assertion; Windows Job cleanup has a native test")
async def test_completed_shell_reaps_background_descendants(tmp_path):
    async def approve(*_):
        return True
    async def emit(_):
        pass
    engine = Engine(AgentSpec('fixture', tools=['execute_bash']), str(tmp_path), 'test/auto', Provider(), approve, emit)
    pidfile = tmp_path / 'child.pid'
    await engine._process(shell_argv('sleep 120 >/dev/null 2>&1 & echo $! > ' + shlex.quote(str(pidfile)), bash=True))
    pid = int(pidfile.read_text())
    for _ in range(25):
        child = await asyncio.create_subprocess_exec('/bin/ps', '-o', 'stat=', '-p', str(pid), stdout=asyncio.subprocess.PIPE)
        stdout, _ = await child.communicate()
        if not stdout.strip() or stdout.strip().startswith(b'Z'):
            break
        await asyncio.sleep(0.02)
    else:
        os.kill(pid, signal.SIGKILL)
        pytest.fail('A background descendant survived the completed tool call.')


@pytest.mark.asyncio
async def test_real_jsonrpc_transport_model_broker_roundtrip(tmp_path):
    runtime_reader, host_reader = asyncio.StreamReader(), asyncio.StreamReader()
    async def runtime_send(frame):
        host_reader.feed_data(frame)
    async def host_send(frame):
        runtime_reader.feed_data(frame)
    calls = []
    async def host_handler(method, params):
        calls.append(method)
        if method == '_kiro_unified/infer':
            assert 'KIRO-WIRE-PROMPT' in params['messages'][0]['content']
            return {'text': 'WIRE-OK', 'tool': None, 'arguments': {}}
        if method == '_kiro_unified/hook':
            return {'ok': True}
        if method == '_kiro_unified/state/save':
            return {'ok': True}
        return {}
    server = Server(state_dir=tmp_path / 'state')
    runtime = Peer(runtime_reader, runtime_send, server.dispatch)
    host = Peer(host_reader, host_send, host_handler)
    server.peer = runtime
    tasks = [asyncio.create_task(runtime.run()), asyncio.create_task(host.run())]
    try:
        init = await host.request('initialize', {'protocolVersion': 1})
        assert init['agentCapabilities']['loadSession']
        request = spec_params(tmp_path)
        request['_meta']['kiro_unified']['agent']['prompt'] = 'KIRO-WIRE-PROMPT'
        created = await host.request('session/new', request)
        result = await host.request('session/prompt', {'sessionId': created['sessionId'], 'prompt': [{'type': 'text', 'text': 'hi'}]})
        assert result['stopReason'] == 'end_turn'
        assert '_kiro_unified/infer' in calls and '_kiro_unified/hook' in calls
        await host.request('session/close', {'sessionId': created['sessionId']})
        assert '_kiro_unified/cancel' in calls
    finally:
        runtime_reader.feed_eof()
        host_reader.feed_eof()
        await asyncio.gather(*tasks)
        await server.close()


@pytest.mark.asyncio
async def test_expired_hook_request_cancels_host_work(tmp_path):
    class Expired(Host):
        async def request(self, *args, **kwargs):
            raise TimeoutError('simulated hook deadline')
    server = Server(state_dir=tmp_path / 'state')
    server.peer = Expired()
    with pytest.raises(TimeoutError):
        await server._hook('sid', 'preToolUse', 'fs_write', {}, '')
    assert ('_kiro_unified/cancel', {'sessionId': 'sid'}) in server.peer.notifications


@pytest.mark.asyncio
async def test_expired_inference_request_cancels_host_work(tmp_path):
    class Expired(Host):
        async def request(self, *args, **kwargs):
            raise TimeoutError('simulated inference deadline')
    peer = Expired()
    with pytest.raises(TimeoutError):
        await BrokerProvider(peer, 'sid').generate([], [], model='codex-login/auto', cwd=str(tmp_path))
    assert ('_kiro_unified/cancel', {'sessionId': 'sid'}) in peer.notifications
