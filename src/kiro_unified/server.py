"""ACP server for a shared Kiro executor and a credential-separated model broker."""
from __future__ import annotations

import argparse
import asyncio
from dataclasses import asdict
import json
import os
from pathlib import Path
import sys
import threading
from typing import Any
import uuid

from .engine import Engine, Tool, McpStartupError
from .messages import canonical_messages, image_payload
from . import __version__
from .policy import load_spec, spec_from_dict
from .providers import Provider, make_provider, parse_action, supported_efforts
from .rpc import MAX_FRAME, Peer, RpcError
from .private_storage import private_directory, read_private, write_private

ROUTES = ('codex-login', 'claude-login', 'gemini-login', 'openai-api', 'anthropic-api', 'gemini-api', 'antigravity-oauth', 'opencodex')


class BrokerProvider(Provider):
    def __init__(self, peer: Peer, session_id: str):
        self.peer, self.session_id = peer, session_id

    async def generate(self, messages: list[dict], tools: list[dict], *, model: str, cwd: str, effort: str = ''):
        try:
            result = await self.peer.request('_kiro_unified/infer', {
                'sessionId': self.session_id, 'model': model, 'cwd': cwd, 'messages': messages, 'tools': tools,
                'effort': effort,
            }, timeout=240)
        except (TimeoutError, asyncio.CancelledError):
            try:
                await asyncio.shield(self.peer.notify('_kiro_unified/cancel', {'sessionId': self.session_id}))
            except (BrokenPipeError, ConnectionError, RpcError):
                pass
            raise
        return parse_action(result, tools)


class StandaloneProvider(Provider):
    async def generate(self, messages: list[dict], tools: list[dict], *, model: str, cwd: str, effort: str = ''):
        route, native_model = model.split('/', 1)
        tuning = {'effort': effort} if effort else {}
        return await make_provider(route).generate(messages, tools, model=native_model, cwd=cwd, **tuning)


class Server:
    def __init__(self, *, standalone: bool = False, state_dir: Path | None = None):
        self.standalone = standalone
        crew_home = Path(os.environ.get('KIROCREW_HOME', str(Path.home() / '.kiro' / 'crew')))
        self.state_dir = state_dir or Path(os.environ.get('KIRO_UNIFIED_STATE_DIR',
            str(crew_home / 'unified' / 'sessions')))
        self.peer: Peer | None = None
        self.sessions: dict[str, Engine] = {}
        self.active: dict[str, asyncio.Task] = {}
        self.ceilings: dict[str, bool] = {}
        self.catalogs: dict[str, list[str]] = {}
        self.bindings: dict[str, str] = {}

    def _path(self, session_id: str) -> Path:
        # Session ids are opaque, not paths supplied by a model or remote caller.
        try:
            uuid.UUID(session_id)
        except (ValueError, TypeError, AttributeError):
            raise RpcError('Invalid session identifier.') from None
        return self.state_dir / (session_id + '.json')

    async def save(self, session_id: str) -> None:
        engine = self.sessions[session_id]
        payload = {'session_id': session_id, 'cwd': engine.cwd, 'model': engine.model,
                   'read_only': engine.read_only, 'read_only_ceiling': self.ceilings[session_id],
                   'history': engine.history, 'reasoning_effort': engine.effort}
        if not self.standalone:
            assert self.peer
            result = await self.peer.request('_kiro_unified/state/save', {
                'sessionId': session_id, 'binding': self.bindings[session_id], 'state': payload,
            }, timeout=30)
            if not isinstance(result, dict) or result.get('ok') is not True:
                raise RpcError('Crew did not confirm host-owned session persistence.')
            return
        private_directory(self.state_dir)
        write_private(self._path(session_id), json.dumps(payload, ensure_ascii=True).encode(),
                      max_bytes=MAX_FRAME)

    async def update(self, session_id: str, update: dict) -> None:
        assert self.peer
        await self.peer.notify('session/update', {'sessionId': session_id, 'update': update})

    async def approve(self, session_id: str, tool: Tool, args: dict, call_id: str) -> bool:
        assert self.peer
        call = {'toolCallId': call_id, 'title': tool.policy_name, 'kind': tool.kind,
            'rawInput': args, 'status': 'pending', '_meta': {'kiro_unified': {
                'tool': tool.policy_name, 'mcp_server': tool.server_name, 'tool_name': tool.remote_name,
                'read_only': tool.kind in {'read', 'fetch'},
            }}}
        try:
            result = await self.peer.request('session/request_permission', {'sessionId': session_id,
                'toolCall': call, 'options': [
                    {'optionId': 'allow_once', 'kind': 'allow_once', 'name': 'Allow once'},
                    {'optionId': 'reject_once', 'kind': 'reject_once', 'name': 'Reject'},
                ]}, timeout=None)
        except TimeoutError:
            raise PermissionError('Crew approval wait expired. No tool was executed.') from None
        except RpcError:
            raise PermissionError('Crew approval connection failed. No tool was executed.') from None
        # Human approval is not an inference RPC. Wait for the owner's answer,
        # session cancellation or disconnect, rather than expiring a still-visible
        # host approval after the generic five-minute transport deadline.
        outcome = result.get('outcome') if isinstance(result, dict) else None
        if not isinstance(outcome, dict):
            raise PermissionError('Crew approval response was invalid. No tool was executed.')
        if outcome.get('outcome') == 'cancelled':
            raise PermissionError('Crew approval was cancelled. No tool was executed.')
        if outcome.get('outcome') != 'selected' or outcome.get('optionId') not in ('allow_once', 'reject_once'):
            raise PermissionError('Crew approval response was invalid. No tool was executed.')
        return outcome['optionId'] == 'allow_once'

    @staticmethod
    def model(value: Any) -> str:
        if value in (None, '', 'auto'):
            return 'codex-login/auto'
        if not isinstance(value, str) or '/' not in value or value.split('/', 1)[0] not in ROUTES:
            raise RpcError('Select provider/model, for example codex-login/auto or gemini-api/<model>.')
        if len(value) > 200 or any(ord(c) < 32 for c in value):
            raise RpcError('Invalid model identifier.')
        if value.startswith(('antigravity-oauth/', 'opencodex/')):
            from .catalog import parse_route
            try:
                parse_route(value)
            except ValueError:
                raise RpcError('Select an explicit qualified model ID for this connection.') from None
        return value

    def config(self, engine: Engine) -> list[dict]:
        values = [route + '/auto' for route in ROUTES if route.endswith('-login')]
        for candidate in self.catalogs.get(str(id(engine)), []):
            if candidate not in values:
                values.append(candidate)
        if engine.model not in values:
            values.append(engine.model)
        options = [
            {'id': 'mode', 'name': 'Kiro permissions', 'category': 'mode', 'type': 'select',
             'currentValue': 'read-only' if engine.read_only else 'standard', 'options': [
                {'value': 'read-only', 'name': 'Read only'}, {'value': 'standard', 'name': 'Kiro settings'}]},
            {'id': 'model', 'name': 'Model connection', 'category': 'model', 'type': 'select',
             'currentValue': engine.model,
             'options': [{'value': value, 'name': value} for value in values]},
        ]
        route, native_model = engine.model.split('/', 1)
        efforts = supported_efforts(route, native_model)
        if efforts:
            options.append({'id': 'thought_level', 'name': 'Reasoning effort', 'category': 'thought_level',
                'type': 'select', 'currentValue': engine.effort or 'auto',
                'options': [{'value': 'auto', 'name': 'Automatic'},
                            *[{'value': level, 'name': level.title()} for level in efforts]]})
        return options

    @staticmethod
    def effort(model: str, value: Any) -> str:
        if value in (None, '', 'auto'):
            return ''
        route, native_model = model.split('/', 1)
        if not isinstance(value, str) or value not in supported_efforts(route, native_model):
            raise RpcError('This model connection does not support the requested reasoning effort. Select Automatic first.')
        return value

    async def create(self, params: dict, *, load: bool = False) -> dict:
        cwd = params.get('cwd')
        if not isinstance(cwd, str) or not Path(cwd).is_dir():
            raise RpcError('Session cwd must be an existing directory.')
        session_id = params.get('sessionId') if load else str(uuid.uuid4())
        self._path(session_id)
        if session_id in self.sessions:
            raise RpcError('Session is already open.')
        metadata = (params.get('_meta') or {}).get('kiro_unified')
        if not isinstance(metadata, dict) and not self.standalone:
            raise RpcError('Crew-projected agent settings are required; refusing implicit project configuration.')
        metadata = metadata or {}
        binding = metadata.get('state_binding')
        if not self.standalone and (not isinstance(binding, str) or not binding or len(binding) > 256):
            raise RpcError('A host-owned session state binding is required.')
        restored = {}
        if load:
            if self.standalone:
                restored = json.loads(read_private(self._path(session_id), max_bytes=MAX_FRAME))
            else:
                assert self.peer
                response = await self.peer.request('_kiro_unified/state/load', {
                    'sessionId': session_id, 'binding': binding,
                }, timeout=30)
                restored = response.get('state') if isinstance(response, dict) else None
            if not isinstance(restored, dict) or restored.get('session_id') != session_id:
                raise RpcError('Host session state is missing or has a different identity.')
            if restored.get('cwd') != cwd:
                raise RpcError('Saved session belongs to a different workspace.')
        agent = metadata.get('agent')
        if isinstance(agent, dict):
            spec = spec_from_dict(agent, name=metadata.get('agent_name', agent.get('name', 'default')),
                cwd=cwd, source_path=metadata.get('source_path') or '')
        elif self.standalone:
            spec = load_spec(metadata.get('agent_name', ''), cwd)
        else:
            raise RpcError('The trusted Crew agent spec is missing.')
        ceiling = bool(metadata.get('read_only') or restored.get('read_only_ceiling', restored.get('read_only', False)))
        mode_read_only = ceiling or restored.get('read_only') is True
        model = self.model(restored.get('model', metadata.get('model')))
        effort = self.effort(model, restored.get('reasoning_effort', metadata.get('reasoning_effort')))
        assert self.peer
        provider = StandaloneProvider() if self.standalone else BrokerProvider(self.peer, session_id)
        engine = Engine(spec, cwd, model, provider,
            lambda tool, args, call_id: self.approve(session_id, tool, args, call_id),
            lambda update: self.update(session_id, update), read_only=mode_read_only,
            hook=None if self.standalone else lambda event, tool, arguments, result:
                self._hook(session_id, event, tool, arguments, result), effort=effort,
            confirm_hook=lambda event, index: self.confirm_hook(session_id, event, index),
            hook_entry=None if self.standalone else lambda event, index, tool, arguments, result:
                self.run_hook_entry(session_id, event, index, tool, arguments, result))
        catalog = metadata.get('models', [])
        if not isinstance(catalog, list) or len(catalog) > 200:
            raise RpcError('The configured model catalog must be a bounded list.')
        self.catalogs[str(id(engine))] = [self.model(value) for value in catalog]
        if load:
            history = restored.get('history', [])
            if not isinstance(history, list) or any(not isinstance(m, dict) for m in history):
                raise RpcError('Saved session history is malformed.')
            engine.history = history
        try:
            await engine.start(params.get('mcpServers') or [])
        except McpStartupError as error:
            raise RpcError(str(error)) from None
        self.sessions[session_id], self.ceilings[session_id] = engine, ceiling
        if not self.standalone:
            self.bindings[session_id] = binding
        try:
            # Adopt selected settings in the host before persisting their snapshot.
            await self.update(session_id, {'sessionUpdate': 'config_option_update', 'configOptions': self.config(engine)})
            await self.save(session_id)
            await self.update(session_id, {'sessionUpdate': 'available_commands_update', 'availableCommands': [
                {'name': 'compact', 'description': 'Summarize conversation while retaining Kiro settings.'}]})
            return {'sessionId': session_id, 'configOptions': self.config(engine),
                    'modes': {'currentModeId': 'read-only' if engine.read_only else 'standard',
                              'availableModes': [{'id': 'standard', 'name': 'Kiro settings'}, {'id': 'read-only', 'name': 'Read only'}]}}
        except BaseException:
            self.sessions.pop(session_id, None)
            self.ceilings.pop(session_id, None)
            self.bindings.pop(session_id, None)
            self.catalogs.pop(str(id(engine)), None)
            await engine.close()
            raise

    async def run_hook_entry(self, session_id: str, event: str, index: int,
                             tool: str, arguments: dict, result: str) -> None:
        assert self.peer
        response = await self.peer.request('_kiro_unified/hook/command', {
            'sessionId': session_id, 'event': event, 'index': index,
            'tool': tool, 'arguments': arguments, 'result': result}, timeout=90)
        if not isinstance(response, dict) or response.get('ok') is not True:
            raise RpcError('Crew did not confirm the selected configured hook completed.')

    async def confirm_hook(self, session_id: str, event: str, index: int) -> bool:
        assert self.peer
        try:
            response = await self.peer.request('_kiro_unified/hook/confirm', {
                'sessionId': session_id, 'event': event, 'index': index}, timeout=300)
        except (RpcError, TimeoutError):
            return False
        return isinstance(response, dict) and response.get('granted') is True and response.get('user_confirmed') is True

    async def _hook(self, session_id: str, event: str, tool: str, arguments: dict, result: str) -> None:
        assert self.peer
        try:
            response = await self.peer.request('_kiro_unified/hook', {'sessionId': session_id,
                'event': event, 'tool': tool, 'arguments': arguments, 'result': result}, timeout=60)
        except (TimeoutError, asyncio.CancelledError):
            await asyncio.shield(self.cancel_broker(session_id))
            raise
        if not isinstance(response, dict) or response.get('ok') is not True:
            raise RpcError('Crew did not confirm the configured hook completed.')

    async def dispatch(self, method: str, params: dict) -> dict:
        if method == 'initialize':
            return {'protocolVersion': 1, 'agentInfo': {'name': 'kiro-unified', 'version': __version__},
                'agentCapabilities': {'loadSession': True, 'promptCapabilities': {'embeddedContext': True, 'image': True},
                                      'mcpCapabilities': {'http': True, 'sse': False}}, 'authMethods': []}
        if method == 'authenticate':
            return {}
        if method in {'session/new', 'session/load'}:
            return await self.create(params, load=method == 'session/load')
        session_id = params.get('sessionId')
        engine = self.sessions.get(session_id)
        if engine is None:
            raise RpcError('Unknown session.')
        if method == 'session/close':
            await self.cancel_broker(session_id)
            task = self.active.get(session_id)
            if task:
                task.cancel()
                await asyncio.gather(task, return_exceptions=True)
            await self.save(session_id)
            await engine.close()
            self.sessions.pop(session_id)
            self.bindings.pop(session_id, None)
            self.ceilings.pop(session_id, None)
            self.catalogs.pop(str(id(engine)), None)
            return {}
        if method == 'session/cancel':
            await self.cancel_broker(session_id)
            if task := self.active.get(session_id):
                task.cancel()
            return {}
        if method in {'_session/steer', 'session/steer'}:
            text, images = self._prompt(params.get('prompt') or params.get('message') or params.get('content') or [])
            if not text and not images:
                return {}
            engine.steering.append({'role': 'user', 'content': text, 'images': images} if images else text)
            await self.update(session_id, {'sessionUpdate': 'steering_queued', 'content': text})
            return {}
        if method == 'session/run_hook':
            if session_id in self.active:
                raise RpcError('Wait for the running turn before running manual hooks.')
            if set(params) - {'sessionId'}:
                raise RpcError('Manual hooks accept no model-supplied commands or arguments.')
            engine._agent_hook_budget = 8
            task = asyncio.create_task(engine.run_hook('manual', '', {}))
            self.active[session_id] = task
            try:
                await task
                return {}
            except asyncio.CancelledError:
                return {'cancelled': True}
            except BaseException:
                await asyncio.shield(self.cancel_broker(session_id))
                raise
            finally:
                if self.active.get(session_id) is task:
                    self.active.pop(session_id, None)
                    await self.save(session_id)
        if method == '_session/steer/clear':
            engine.steering.clear()
            await self.update(session_id, {'sessionUpdate': 'steering_cleared'})
            return {}
        if method in {'session/set_config_option', 'session/set_mode', 'session/set_model'}:
            config_id = params.get('configId', 'mode' if method == 'session/set_mode' else 'model')
            value = params.get('value', params.get('modeId', params.get('modelId')))
            if engine.active or session_id in self.active:
                raise RpcError('Wait for the current turn before changing model or permissions.')
            if config_id == 'mode':
                if value not in {'standard', 'read-only'}:
                    raise RpcError('Unsupported permission mode.')
                if self.ceilings[session_id] and value != 'read-only':
                    raise RpcError('Side Chat read-only mode is an immutable ceiling.')
                # Changes require rebuilding the offered native tool surface on next session.
                if value == 'read-only':
                    engine.read_only = engine.policy.read_only = True
                    engine.tools = {name: tool for name, tool in engine.tools.items() if tool.kind in {'read', 'fetch'}}
                elif engine.read_only:
                    raise RpcError('Start a new standard session to restore write tools.')
            elif config_id == 'model':
                selected_model = self.model(value)
                self.effort(selected_model, engine.effort)
                engine.model = selected_model
            elif config_id == 'thought_level':
                engine.effort = self.effort(engine.model, value)
            else:
                raise RpcError('Unknown session setting.')
            await self.update(session_id, {'sessionUpdate': 'config_option_update', 'configOptions': self.config(engine)})
            await self.save(session_id)
            return {'configOptions': self.config(engine)}
        if method in {'session/compact', '_kiro.dev/commands/execute'}:
            if session_id in self.active:
                raise RpcError('Wait for the running turn before compacting.')
            if method.startswith('_kiro') and (params.get('command') or {}).get('command') != 'compact':
                raise RpcError('Only the compact command is supported.')
            await engine.compact()
            await self.save(session_id)
            return {}
        if method == 'session/prompt':
            if session_id in self.active:
                raise RpcError('A prompt is already running.')
            text, images = self._prompt(params.get('prompt') or [])
            if not images and text.strip() == '/compact':
                await engine.compact()
                await self.save(session_id)
                await self.update(session_id, {'sessionUpdate': 'agent_message_chunk',
                    'content': {'type': 'text', 'text': 'Conversation compacted. Kiro settings retained.'}})
                return {'stopReason': 'end_turn'}
            task = asyncio.create_task(engine.turn(text, images=images))
            self.active[session_id] = task
            try:
                await task
                return {'stopReason': 'end_turn'}
            except asyncio.CancelledError:
                return {'stopReason': 'cancelled'}
            except BaseException:
                await asyncio.shield(self.cancel_broker(session_id))
                raise
            finally:
                if self.active.get(session_id) is task:
                    self.active.pop(session_id, None)
                    await self.save(session_id)
        raise RpcError('Method not supported: ' + method)

    @staticmethod
    def _prompt(blocks: Any) -> tuple[str, list[dict]]:
        if isinstance(blocks, str):
            blocks = [{'type': 'text', 'text': blocks}]
        if not isinstance(blocks, list) or len(blocks) > 1024:
            raise RpcError('Prompt content must be a bounded list of text/image blocks.')
        result, images = [], []
        for block in blocks:
            if not isinstance(block, dict):
                raise RpcError('Malformed prompt content block.')
            kind = block.get('type')
            if kind == 'text' and isinstance(block.get('text'), str):
                result.append(block['text'])
            elif kind == 'image':
                try:
                    images.append(image_payload({'mimeType': block.get('mimeType'), 'data': block.get('data')}))
                except ValueError as error:
                    raise RpcError(str(error)) from None
            elif kind == 'resource' and isinstance(block.get('resource'), dict):
                resource = block['resource']
                if not isinstance(resource.get('text'), str):
                    raise RpcError('The attached resource requires embedded text content.')
                result.append('Attached resource ' + str(resource.get('uri', '')) + ':\n' + resource['text'])
            elif kind == 'resource_link':
                result.append('Attached resource link: ' + str(block.get('uri', '')))
            else:
                raise RpcError('Unsupported prompt content; attach text or an inline PNG/JPEG/GIF/WebP image.')
        text = '\n'.join(result)
        row = {'role': 'user', 'content': text}
        if images:
            row['images'] = images
        try:
            canonical_messages([row])
        except ValueError as error:
            raise RpcError(str(error)) from None
        return text, images

    @staticmethod
    def _text(blocks: Any) -> str:
        text, images = Server._prompt(blocks)
        if images:
            raise RpcError('Images need the multimodal prompt path; they cannot be converted to text.')
        return text

    async def close(self) -> None:
        for session_id in self.sessions:
            await self.cancel_broker(session_id)
        for task in self.active.values():
            task.cancel()
        await asyncio.gather(*self.active.values(), return_exceptions=True)
        await asyncio.gather(*(engine.close() for engine in self.sessions.values()), return_exceptions=True)

    async def cancel_broker(self, session_id: str) -> None:
        if self.standalone or self.peer is None:
            return
        try:
            await self.peer.notify('_kiro_unified/cancel', {'sessionId': session_id})
        except (BrokenPipeError, ConnectionError, RpcError):
            pass


async def _daemon_io(function, *args):
    """Console handles cannot use Windows asyncio pipes; never block its event loop.

    A cancelled read may remain in the OS until stdin closes. A daemon thread,
    rather than the default executor, lets cancellation and process exit finish.
    """
    loop = asyncio.get_running_loop()
    result = loop.create_future()

    def complete(value=None, error=None):
        if not result.done():
            if error is None:
                result.set_result(value)
            else:
                result.set_exception(error)

    def invoke():
        try:
            value = function(*args)
        except Exception as error:
            completion = lambda error=error: complete(error=error)
        else:
            completion = lambda: complete(value)
        try:
            loop.call_soon_threadsafe(completion)
        except RuntimeError:
            pass  # The loop may already have exited after cancellation.

    threading.Thread(target=invoke, daemon=True, name='crew-unified-stdio').start()
    return await result


class _ThreadedReader:
    def __init__(self, stream):
        self.stream = stream

    async def readline(self):
        return await _daemon_io(self.stream.readline, MAX_FRAME + 1)


async def run(standalone: bool) -> None:
    if os.name == 'nt':
        import msvcrt
        msvcrt.setmode(sys.stdin.fileno(), os.O_BINARY)
        msvcrt.setmode(sys.stdout.fileno(), os.O_BINARY)
        reader = _ThreadedReader(sys.stdin.buffer)

        def write(frame):
            sys.stdout.buffer.write(frame)
            sys.stdout.buffer.flush()

        async def send(frame: bytes) -> None:
            await _daemon_io(write, frame)
    else:
        loop = asyncio.get_running_loop()
        reader = asyncio.StreamReader(limit=MAX_FRAME)
        await loop.connect_read_pipe(lambda: asyncio.StreamReaderProtocol(reader), sys.stdin.buffer)
        protocol = asyncio.streams.FlowControlMixin(loop=loop)
        transport, _ = await loop.connect_write_pipe(lambda: protocol, sys.stdout.buffer)
        writer = asyncio.StreamWriter(transport, protocol, None, loop)

        async def send(frame: bytes) -> None:
            writer.write(frame)
            await writer.drain()
    server = Server(standalone=standalone)
    server.peer = Peer(reader, send, server.dispatch)
    try:
        await server.peer.run()
    finally:
        await server.close()


def main() -> None:
    parser = argparse.ArgumentParser()
    parser.add_argument('--standalone', action='store_true', help='Explicitly run without the Crew inference broker.')
    parser.add_argument('--version', action='version', version='kiro-unified 0.1.0')
    args = parser.parse_args()
    asyncio.run(run(args.standalone))


if __name__ == '__main__':
    main()
