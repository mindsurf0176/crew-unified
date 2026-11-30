"""A human approval outlives an RPC deadline but never cancel/disconnect."""
import asyncio
import json

import pytest

from kiro_unified.engine import Tool
from kiro_unified.rpc import Peer, RpcError
from kiro_unified.server import Server


TOOL = Tool('@crew/session_create', '@crew/session_create', 'other', 'Synthetic', {})


class ImmediatePeer(Peer):
    """Expose a zero default deadline without sleeping or changing the clock."""
    async def request(self, method, params, timeout=0):
        return await super().request(method, params, timeout=timeout)


@pytest.mark.asyncio
@pytest.mark.parametrize('allowed', [True, False])
async def test_human_answer_is_not_expired_by_default_rpc_deadline(allowed):
    reader = asyncio.StreamReader()
    sent = asyncio.Event()
    frames = []

    async def send(raw):
        frames.append(json.loads(raw))
        sent.set()

    peer = ImmediatePeer(reader, send, None)
    server = Server()
    server.peer = peer
    reading = asyncio.create_task(peer.run())
    approving = asyncio.create_task(server.approve('synthetic', TOOL, {}, 'call'))
    try:
        await asyncio.wait_for(sent.wait(), 2)
        assert not approving.done(), 'an unanswered approval remains pending'
        request, = frames
        assert request['method'] == 'session/request_permission'
        reader.feed_data((json.dumps({'jsonrpc': '2.0', 'id': request['id'], 'result': {
            'outcome': {'outcome': 'selected', 'optionId': 'allow_once' if allowed else 'reject_once'}
        }}) + '\n').encode())
        assert await asyncio.wait_for(approving, 2) is allowed
        assert peer.pending == {}
    finally:
        approving.cancel()
        await asyncio.gather(approving, return_exceptions=True)
        reader.feed_eof()
        await reading


@pytest.mark.asyncio
@pytest.mark.parametrize('ending', ['cancel', 'disconnect'])
async def test_pending_human_approval_remains_cancelable_and_fails_closed(ending):
    reader = asyncio.StreamReader()
    sent = asyncio.Event()

    async def send(raw):
        sent.set()

    peer = ImmediatePeer(reader, send, None)
    server = Server()
    server.peer = peer
    reading = asyncio.create_task(peer.run())
    approving = asyncio.create_task(server.approve('synthetic', TOOL, {}, 'call'))
    await asyncio.wait_for(sent.wait(), 2)
    if ending == 'cancel':
        approving.cancel()
        with pytest.raises(asyncio.CancelledError):
            await approving
        reader.feed_eof()
    else:
        reader.feed_eof()
        with pytest.raises(PermissionError, match='connection failed'):
            await asyncio.wait_for(approving, 2)
    await reading
    assert peer.pending == {}


@pytest.mark.asyncio
@pytest.mark.parametrize('reply,reason', [
    (None, 'invalid'),
    ({}, 'invalid'),
    ({'outcome': 'selected'}, 'invalid'),
    ({'outcome': {'outcome': 'selected', 'optionId': []}}, 'invalid'),
    ({'outcome': {'outcome': 'selected', 'optionId': 'allow_always'}}, 'invalid'),
    ({'outcome': {'outcome': 'cancelled'}}, 'cancelled'),
    (TimeoutError(), 'expired'),
    (RpcError('synthetic transport detail'), 'connection failed'),
])
async def test_unavailable_or_invalid_consent_is_not_reported_as_owner_denial(reply, reason):
    class Host:
        async def request(self, method, params, **kwargs):
            assert kwargs == {'timeout': None}
            if isinstance(reply, Exception):
                raise reply
            return reply

    server = Server()
    server.peer = Host()
    with pytest.raises(PermissionError, match=reason) as error:
        await server.approve('synthetic', TOOL, {}, 'call')
    assert 'synthetic transport detail' not in str(error.value)
