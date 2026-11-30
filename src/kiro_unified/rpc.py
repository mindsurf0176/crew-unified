"""Bounded newline JSON-RPC with concurrent requests and fail-closed disconnects."""
from __future__ import annotations

import asyncio
import json
from typing import Any, Awaitable, Callable

MAX_FRAME = 8 * 1024 * 1024


class RpcError(RuntimeError):
    pass


class Peer:
    def __init__(self, reader: asyncio.StreamReader, send: Callable[[bytes], Awaitable[None]],
                 handler: Callable[[str, dict], Awaitable[Any]]):
        self.reader, self.send, self.handler = reader, send, handler
        self.pending: dict[int, asyncio.Future] = {}
        self.sequence = 0
        self.tasks: set[asyncio.Task] = set()
        self.closed = False
        self.write_lock = asyncio.Lock()

    async def write(self, message: dict) -> None:
        frame = (json.dumps(message, ensure_ascii=True) + '\n').encode()
        if len(frame) > MAX_FRAME:
            raise RpcError('JSON-RPC frame exceeds the size limit.')
        async with self.write_lock:
            await self.send(frame)

    async def request(self, method: str, params: dict, timeout: float | None = 300) -> Any:
        if self.closed:
            raise RpcError('Peer disconnected.')
        self.sequence += 1
        request_id = self.sequence
        future = asyncio.get_running_loop().create_future()
        self.pending[request_id] = future
        try:
            await self.write({'jsonrpc': '2.0', 'id': request_id, 'method': method, 'params': params})
            return await asyncio.wait_for(future, timeout)
        finally:
            self.pending.pop(request_id, None)

    async def notify(self, method: str, params: dict) -> None:
        await self.write({'jsonrpc': '2.0', 'method': method, 'params': params})

    async def _dispatch(self, message: dict) -> None:
        response = {'jsonrpc': '2.0', 'id': message.get('id')}
        try:
            params = message.get('params') or {}
            if not isinstance(params, dict):
                raise RpcError('Request params must be an object.')
            response['result'] = await self.handler(message['method'], params)
        except asyncio.CancelledError:
            response['error'] = {'code': -32800, 'message': 'Request cancelled.'}
        except Exception as error:
            response['error'] = {'code': -32603, 'message': str(error)[:2000]}
        if 'id' in message and not self.closed:
            await self.write(response)

    async def run(self) -> None:
        try:
            while line := await self.reader.readline():
                if len(line) > MAX_FRAME:
                    raise RpcError('Incoming JSON-RPC frame exceeds the size limit.')
                message = json.loads(line)
                if not isinstance(message, dict) or message.get('jsonrpc') != '2.0':
                    raise RpcError('Invalid JSON-RPC envelope.')
                if 'method' in message:
                    task = asyncio.create_task(self._dispatch(message))
                    self.tasks.add(task)
                    task.add_done_callback(self.tasks.discard)
                    continue
                future = self.pending.get(message.get('id'))
                if future is None or future.done():
                    continue
                if 'error' in message:
                    future.set_exception(RpcError(str(message['error'].get('message', 'RPC request failed.'))))
                else:
                    future.set_result(message.get('result'))
        finally:
            self.closed = True
            for future in list(self.pending.values()):
                if not future.done():
                    future.set_exception(RpcError('Peer disconnected.'))
            for task in list(self.tasks):
                task.cancel()
            if self.tasks:
                await asyncio.gather(*self.tasks, return_exceptions=True)
