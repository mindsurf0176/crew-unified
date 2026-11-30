import copy
import json
import os

import pytest

from kiro_unified.rpc import RpcError
from kiro_unified.server import Server


class Host:
    def __init__(self):
        self.saved = {}
        self.calls = []

    async def notify(self, method, params):
        self.calls.append((method, copy.deepcopy(params)))

    async def request(self, method, params, **kwargs):
        self.calls.append((method, copy.deepcopy(params)))
        if method == '_kiro_unified/state/save':
            self.saved[params['sessionId']] = copy.deepcopy(params['state'])
            return {'ok': True}
        if method == '_kiro_unified/state/load':
            return {'state': copy.deepcopy(self.saved[params['sessionId']])}
        return {'ok': True}


def params(root):
    return {'cwd': str(root), 'mcpServers': [], '_meta': {'kiro_unified': {
        'agent': {'name': 'synthetic', 'prompt': 'shared settings', 'tools': ['fs_read']},
        'state_binding': 'synthetic-host-owned-binding', 'read_only': True,
    }}}


@pytest.mark.asyncio
async def test_broker_state_survives_runtime_replacement_without_local_files(tmp_path):
    host = Host()
    first = Server(state_dir=tmp_path / 'must-not-exist')
    first.peer = host
    created = await first.create(params(tmp_path))
    sid = created['sessionId']
    await first.dispatch('session/close', {'sessionId': sid})
    second = Server(state_dir=tmp_path / 'must-not-exist')
    second.peer = host
    loaded = await second.create({**params(tmp_path), 'sessionId': sid}, load=True)
    assert loaded['modes']['currentModeId'] == 'read-only'
    assert not second.state_dir.exists()
    assert 'binding' not in json.dumps(host.saved)
    assert any(m == '_kiro_unified/state/load' for m, _ in host.calls)
    await second.close()


@pytest.mark.asyncio
async def test_missing_host_binding_never_reads_a_local_snapshot(tmp_path):
    server = Server(state_dir=tmp_path / 'state')
    server.peer = Host()
    request = params(tmp_path)
    del request['_meta']['kiro_unified']['state_binding']
    with pytest.raises(RpcError, match='binding'):
        await server.create(request)
    assert not server.peer.calls and not server.state_dir.exists()


@pytest.mark.asyncio
async def test_refused_broker_save_has_no_filesystem_fallback(tmp_path):
    class Refusing(Host):
        async def request(self, method, params, **kwargs):
            if method == '_kiro_unified/state/save':
                return {'ok': False}
            return await super().request(method, params, **kwargs)
    server = Server(state_dir=tmp_path / 'state')
    server.peer = Refusing()
    with pytest.raises(RpcError, match='persistence'):
        await server.create(params(tmp_path))
    assert not server.state_dir.exists() and not server.sessions and not server.bindings


@pytest.mark.asyncio
async def test_standalone_local_storage_requires_explicit_mode_and_is_private(tmp_path):
    server = Server(standalone=True, state_dir=tmp_path / 'standalone')
    server.peer = Host()
    result = await server.create(params(tmp_path))
    state = server._path(result['sessionId'])
    assert state.is_file()
    if os.name == 'posix':
        assert state.stat().st_mode & 0o777 == 0o600
    else:
        from kiro_unified.private_storage import read_private
        assert read_private(state)
    assert 'binding' not in state.read_text()
    await server.close()
