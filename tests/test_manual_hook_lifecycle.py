"""Manual hooks share cancellation, exclusivity and teardown with normal turns."""
import asyncio
import uuid

import pytest

from kiro_unified.rpc import RpcError
from kiro_unified.server import Server


class Peer:
    async def notify(self, *args):
        pass


@pytest.mark.asyncio
@pytest.mark.parametrize('ending', ['session/cancel', 'session/close'])
async def test_manual_hook_is_exclusive_and_cancelled_before_session_teardown(tmp_path, ending):
    started, exited = asyncio.Event(), asyncio.Event()
    closed = []
    class Engine:
        cwd = str(tmp_path)
        model = 'codex-login/auto'
        history = []
        effort = ''
        read_only = active = False
        async def run_hook(self, *args):
            started.set()
            try:
                await asyncio.Event().wait()
            finally:
                exited.set()
        async def close(self):
            assert exited.is_set(), 'A hook survived teardown'
            closed.append(True)
    server = Server(standalone=True, state_dir=tmp_path / 'state')
    server.peer = Peer()
    sid = str(uuid.uuid4())
    server.sessions[sid] = Engine()
    server.ceilings[sid] = False
    manual = asyncio.create_task(server.dispatch('session/run_hook', {'sessionId': sid}))
    await started.wait()
    for method, extra in [('session/prompt', {'prompt': []}), ('session/run_hook', {}),
                          ('session/compact', {}), ('session/set_model', {'modelId': 'codex-login/auto'})]:
        with pytest.raises(RpcError):
            await server.dispatch(method, {'sessionId': sid, **extra})
    await server.dispatch(ending, {'sessionId': sid})
    assert await manual == {'cancelled': True}
    assert exited.is_set() and sid not in server.active
    if ending == 'session/close':
        assert closed == [True] and sid not in server.sessions
    else:
        await server.dispatch('session/close', {'sessionId': sid})
