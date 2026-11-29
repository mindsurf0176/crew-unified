"""MCP transports belong to the common runtime, never to a model provider."""
from __future__ import annotations

import asyncio
import json
import os
from typing import Any

import httpx

from .rpc import MAX_FRAME, Peer, RpcError
from .sandbox import tool_env


class McpClient:
    def __init__(self, entry: dict, cwd: str):
        self.entry, self.cwd = entry, cwd
        self.process: asyncio.subprocess.Process | None = None
        self.peer: Peer | None = None
        self.reader_task: asyncio.Task | None = None
        self.stderr_task: asyncio.Task | None = None
        self.http: httpx.AsyncClient | None = None
        self.http_session: str | None = None
        self.sequence = 0
        self.stderr_tail = bytearray()

    async def _server_request(self, method: str, params: dict) -> Any:
        if method == 'ping':
            return {}
        raise RpcError(f'MCP server request is not supported: {method}')

    async def start(self) -> None:
        if self.entry.get('url') and not self.entry.get('command'):
            headers = self.entry.get('headers', [])
            if isinstance(headers, list):
                headers = {item['name']: item['value'] for item in headers}
            self.http = httpx.AsyncClient(headers=headers, timeout=45, follow_redirects=False)
        else:
            env = self.entry.get('env', [])
            if isinstance(env, list):
                env = {item['name']: item['value'] for item in env}
            self.process = await asyncio.create_subprocess_exec(
                self.entry['command'], *self.entry.get('args', []), cwd=self.cwd,
                env={**tool_env(), **env}, stdin=asyncio.subprocess.PIPE,
                stdout=asyncio.subprocess.PIPE, stderr=asyncio.subprocess.PIPE, limit=MAX_FRAME,
                start_new_session=True,
            )
            async def send(frame: bytes) -> None:
                assert self.process and self.process.stdin
                self.process.stdin.write(frame)
                await self.process.stdin.drain()
            assert self.process.stdout and self.process.stderr
            self.peer = Peer(self.process.stdout, send, self._server_request)
            self.reader_task = asyncio.create_task(self.peer.run())
            async def drain_stderr() -> None:
                # Server logs can contain credentials. Drain without forwarding them.
                assert self.process and self.process.stderr
                while chunk := await self.process.stderr.read(16384):
                    self.stderr_tail.extend(chunk)
                    del self.stderr_tail[:-4096]
            self.stderr_task = asyncio.create_task(drain_stderr())
        try:
            await self.request('initialize', {'protocolVersion': '2025-03-26',
                'capabilities': {}, 'clientInfo': {'name': 'kiro-unified', 'version': '0.1.0'}})
        except RpcError as error:
            # Expose a fixed failure category, never the server's raw stderr or credentials.
            detail = 'transport disconnected'
            diagnostic = bytes(self.stderr_tail)
            for marker, label in [(b'ModuleNotFoundError', 'Python module unavailable'),
                                  (b'PermissionError', 'OS sandbox denied server startup'),
                                  (b'internal_secret_missing', 'managed server needs a session-bound gateway route'),
                                  (b'FileNotFoundError', 'server startup file unavailable')]:
                if marker in diagnostic:
                    detail = label
                    break
            raise RpcError('MCP ' + str(self.entry.get('name', 'server')) + ': ' + detail) from error
        await self.notify('notifications/initialized', {})

    async def _http_message(self, message: dict) -> Any:
        assert self.http
        headers = {'Accept': 'application/json, text/event-stream',
                   'MCP-Protocol-Version': '2025-03-26'}
        if self.http_session:
            headers['Mcp-Session-Id'] = self.http_session
        async with self.http.stream('POST', self.entry['url'], json=message, headers=headers) as response:
            if not response.is_success:
                raise RpcError(f'MCP server returned HTTP {response.status_code}.')
            self.http_session = response.headers.get('mcp-session-id', self.http_session)
            if response.status_code == 202 or 'id' not in message:
                return {}
            if 'text/event-stream' in response.headers.get('content-type', ''):
                async for line in response.aiter_lines():
                    if not line.startswith('data: '):
                        continue
                    if len(line) > MAX_FRAME:
                        raise RpcError('MCP response exceeds size limit.')
                    item = json.loads(line[6:])
                    if item.get('id') == message['id']:
                        if 'error' in item:
                            raise RpcError(str(item['error'].get('message', 'MCP call failed.')))
                        return item.get('result')
                raise RpcError('MCP stream ended without a matching response.')
            data = await response.aread()
            if len(data) > MAX_FRAME:
                raise RpcError('MCP response exceeds size limit.')
            item = json.loads(data)
            if 'error' in item:
                raise RpcError(str(item['error'].get('message', 'MCP call failed.')))
            return item.get('result')

    async def request(self, method: str, params: dict) -> Any:
        if self.peer:
            return await self.peer.request(method, params, timeout=90)
        self.sequence += 1
        return await self._http_message({'jsonrpc': '2.0', 'id': self.sequence, 'method': method, 'params': params})

    async def notify(self, method: str, params: dict) -> None:
        if self.peer:
            await self.peer.notify(method, params)
        else:
            await self._http_message({'jsonrpc': '2.0', 'method': method, 'params': params})

    async def tools(self) -> list[dict]:
        result: list[dict] = []
        cursor: str | None = None
        for _ in range(100):
            page = await self.request('tools/list', {'cursor': cursor} if cursor else {})
            result.extend(page.get('tools', []))
            cursor = page.get('nextCursor')
            if not cursor:
                return result
        raise RpcError('MCP tool listing exceeded pagination limit.')

    async def close(self) -> None:
        if self.http:
            await self.http.aclose()
        if self.process:
            import signal
            try:
                os.killpg(self.process.pid, signal.SIGTERM)
            except ProcessLookupError:
                pass
            try:
                await asyncio.wait_for(self.process.wait(), 3)
            except TimeoutError:
                try:
                    os.killpg(self.process.pid, signal.SIGKILL)
                except ProcessLookupError:
                    pass
                await self.process.wait()
            finally:
                # A launcher may exit while its child still owns the process group.
                try:
                    os.killpg(self.process.pid, signal.SIGKILL)
                except (ProcessLookupError, PermissionError):
                    # macOS can report EPERM for a group of already-dead orphans.
                    # The initial TERM above is still required to succeed.
                    pass
        for task in [self.reader_task, self.stderr_task]:
            if task:
                task.cancel()
        await asyncio.gather(*(t for t in [self.reader_task, self.stderr_task] if t), return_exceptions=True)
