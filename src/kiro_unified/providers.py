"""Inference transports. Tool execution belongs exclusively to the common engine.

CLI routes expose no native tools. API routes return native function calls as
Actions; a provider response never executes a function locally.
"""
from __future__ import annotations

import asyncio
from dataclasses import dataclass, field
import json
import os
from pathlib import Path
import re
import shutil
import tempfile
from typing import Any
from urllib.parse import quote

import httpx

from .processes import spawn, terminate_tree
from .private_storage import private_directory, create_private
from .messages import canonical_messages, text_messages
from jsonschema import ValidationError, validate

from .login_decision import CODEX_DECISION_SCHEMA, encode_arguments, decode_arguments


class ProviderError(RuntimeError):
    """A transport failed without exposing its credentials or provider body."""
    def __init__(self, message: str, *, code: str = '', diagnostics: dict | None = None):
        super().__init__(message)
        self.code = code
        self.diagnostics = diagnostics or {}


class LoginDecisionError(ProviderError):
    """A malformed decision that has never reached the executor."""


def _provider_http_error(response: httpx.Response, route: str) -> ProviderError:
    values = set()
    try:
        error = response.json().get('error')
        if isinstance(error, dict):
            for field in ('code', 'type', 'status'):
                if isinstance(error.get(field), str):
                    values.add(error[field].upper())
            details = error.get('details', [])
            if isinstance(details, list):
                for detail in details[:32]:
                    if isinstance(detail, dict) and isinstance(detail.get('reason'), str):
                        values.add(detail['reason'].upper())
    except (ValueError, AttributeError, TypeError):
        pass
    if values & {'API_KEY_INVALID', 'API_KEY_EXPIRED', 'UNAUTHENTICATED', 'INVALID_API_KEY', 'AUTHENTICATION_ERROR'} or response.status_code == 401:
        code, advice = 'auth_required', 'The API credential is invalid or expired; configure a valid existing key.'
    elif values & {'RESOURCE_EXHAUSTED', 'INSUFFICIENT_QUOTA', 'RATE_LIMIT_ERROR', 'RATE_LIMIT_EXCEEDED'} or response.status_code == 429:
        code, advice = 'quota_exceeded', 'The provider quota or rate limit was reached; check the account limits.'
    elif values & {'MODEL_NOT_FOUND', 'NOT_FOUND'} or response.status_code == 404:
        code, advice = 'model_unavailable', 'The selected model is unavailable; verify its ID and your account access.'
    elif response.status_code == 403:
        code, advice = 'organization_denied', 'This account or organization cannot access the selected provider route.'
    else:
        code, advice = 'provider_error', 'Check the connection, quota and model access.'
    return ProviderError(f'{route} request failed (HTTP {response.status_code}); {advice}', code=code)


@dataclass(frozen=True)
class Action:
    text: str = ""
    tool: str | None = None
    arguments: dict = field(default_factory=dict)


class Provider:
    latest_usage: dict | None = None

    async def generate(
        self, messages: list[dict], tools: list[dict], *, model: str, cwd: str, effort: str = ""
    ) -> Action:
        raise NotImplementedError


ACTION_SCHEMA = {
    "type": "object",
    "properties": {
        "text": {"type": "string"},
        "tool": {"type": ["string", "null"]},
        "arguments": {"type": "object"},
    },
    "required": ["text", "tool", "arguments"],
    "additionalProperties": False,
}
LOGIN_SCHEMA = {
    "type": "object",
    "properties": {
        "text": {"type": "string"},
        "tool": {"type": ["string", "null"]},
        "arguments_json": {"type": "string"},
    },
    "required": ["text", "tool", "arguments_json"],
    "additionalProperties": False,
}
MAX_OUTPUT_BYTES = 2 * 1024 * 1024
CLI_TIMEOUT = 180
API_TIMEOUT = 120
GEMINI_INFERENCE_CLI_VERSION = "0.46.0"


def _tools(tools: list[dict]) -> list[dict]:
    normalized = []
    names = set()
    for tool in tools:
        name = tool.get("name")
        schema = tool.get("inputSchema", tool.get("parameters", {"type": "object"}))
        if not isinstance(name, str) or not name or name in names or not isinstance(schema, dict):
            raise ProviderError("The common runtime supplied an invalid or duplicate tool declaration.")
        names.add(name)
        normalized.append({"name": name, "description": f"Kiro tool {name}.\n{tool.get('description', '')}", "schema": schema})
    return normalized


def parse_action(value: Any, tools: list[dict]) -> Action:
    """Parse a complete decision and verify it names a declared tool."""
    if isinstance(value, str):
        try:
            value = json.loads(value)
        except (json.JSONDecodeError, TypeError):
            raise ProviderError("The model did not return a complete JSON action.") from None
    try:
        validate(value, ACTION_SCHEMA)
    except ValidationError:
        raise ProviderError("The model returned an invalid action shape.") from None
    if value["tool"] is None:
        if value["arguments"]:
            raise ProviderError("A text response cannot carry tool arguments.")
        if not value["text"].strip():
            raise ProviderError("The model returned neither a tool decision nor final text.")
        return Action(text=value["text"])
    declared = {tool["name"]: tool for tool in _tools(tools)}
    tool = declared.get(value["tool"])
    if tool is None:
        raise ProviderError("The model requested a tool not offered by the common runtime.")
    try:
        validate(value["arguments"], tool["schema"])
    except ValidationError:
        raise ProviderError("The model returned arguments that do not match the tool schema.") from None
    return Action(text=value["text"], tool=value["tool"], arguments=value["arguments"])


def _native_action(name: str, arguments: Any, text: str, tools: list[dict]) -> Action:
    """Restore our real tool names from the API-safe aliases sent on this turn."""
    declarations = _tools(tools)
    aliases = {f"tool_{index}": tool["name"] for index, tool in enumerate(declarations)}
    if name not in aliases:
        raise ProviderError("The provider returned an unknown function name.")
    if isinstance(arguments, str):
        try:
            arguments = json.loads(arguments)
        except json.JSONDecodeError:
            raise ProviderError("The provider returned incomplete function arguments.") from None
    return parse_action({"text": text, "tool": aliases[name], "arguments": arguments}, tools)


def _messages(messages: list[dict]) -> list[dict]:
    try:
        result = canonical_messages(messages)
    except ValueError as error:
        raise ProviderError(str(error)) from None
    for message in result:
        if message['role'] == 'tool':
            message['role'], message['content'] = 'user', 'Common runtime tool result:\n' + message['content']
    return result


def _content(message: dict, vendor: str):
    if not message.get('images'):
        return message['content'] if vendor != 'gemini' else [{'text': message['content']}]
    if vendor == 'openai':
        return ([{'type': 'input_text', 'text': message['content']}] if message['content'] else []) + [
            {'type': 'input_image', 'image_url': 'data:' + image['mimeType'] + ';base64,' + image['data']}
            for image in message['images']]
    if vendor == 'anthropic':
        return [{'type': 'image', 'source': {'type': 'base64', 'media_type': image['mimeType'], 'data': image['data']}}
                for image in message['images']] + ([{'type': 'text', 'text': message['content']}] if message['content'] else [])
    return [{'inlineData': {'mimeType': image['mimeType'], 'data': image['data']}} for image in message['images']] + ([{'text': message['content']}] if message['content'] else [])


def _actual_usage(result: dict, route: str) -> dict | None:
    raw = result.get('usageMetadata' if route == 'gemini-api' else 'usage')
    if not isinstance(raw, dict):
        return None
    names = ({'input_tokens': 'promptTokenCount', 'output_tokens': 'candidatesTokenCount', 'total_tokens': 'totalTokenCount'}
             if route == 'gemini-api' else {'input_tokens': 'input_tokens', 'output_tokens': 'output_tokens', 'total_tokens': 'total_tokens'})
    out = {name: raw[key] for name, key in names.items() if isinstance(raw.get(key), int) and not isinstance(raw[key], bool) and raw[key] >= 0}
    return out or None


def _api_model(model: str) -> str:
    if not isinstance(model, str) or not model.strip() or model == "auto":
        raise ProviderError("Choose an explicit model id for this API connection.")
    return model


def _effort(value: str) -> str:
    if not isinstance(value, str):
        raise ProviderError("Choose auto, low, medium or high reasoning effort.")
    if value in ("", "auto"):
        return ""
    if value not in {"low", "medium", "high"}:
        raise ProviderError("Choose auto, low, medium or high reasoning effort.")
    return value


def supported_efforts(route: str, model: str = "auto", *, metadata: dict | None = None) -> list[str]:
    """Connector-representable levels, not a promise of model/account access.

    Anthropic API support is verified from authoritative model metadata when
    requested. An omitted metadata argument keeps the UI capable of offering
    the connector's options before that authenticated check can run.
    """
    levels = ["low", "medium", "high"]
    if route == 'opencodex':
        # Verified against the local proxy's exact model metadata before inference.
        return levels
    if route == "anthropic-api":
        if metadata is None:
            return levels
        capabilities = metadata.get("capabilities")
        capability = capabilities.get("effort") if isinstance(capabilities, dict) else None
        if not isinstance(capability, dict) or capability.get("supported") is not True:
            return []
        return [level for level in levels if isinstance(capability.get(level), dict) and capability[level].get("supported") is True]
    if route in {"codex-login", "openai-api"}:
        if model == "auto" and route == "codex-login":
            return levels
        if not isinstance(model, str) or not re.match(r"^(?:o[134](?:-|$)|gpt-[56](?:[.-]|$))", model):
            return []
        if "chat-latest" in model:
            return []
        return ["high"] if "-pro" in model else levels
    if route == "claude-login":
        if model in {"auto", "opus", "sonnet", "fable"}:
            return levels
        if isinstance(model, str) and model.startswith(("claude-opus-4-5", "claude-opus-4-6", "claude-sonnet-4-6")):
            return levels
    return []


def _require_effort(route: str, model: str, effort: str) -> str:
    effort = _effort(effort)
    if effort and effort not in supported_efforts(route, model):
        raise ProviderError(f"{route} cannot apply the requested reasoning effort for this model; choose auto or a supported model. The setting was not silently ignored.")
    return effort


def _objects(value: Any) -> list[dict]:
    if not isinstance(value, list) or any(not isinstance(item, dict) for item in value):
        raise ProviderError("The provider returned an invalid response shape.")
    return value


def _text_action(text: str) -> Action:
    if not text.strip():
        raise ProviderError("The provider returned neither a tool decision nor final text.")
    return Action(text=text)


class APIProvider(Provider):
    """Official HTTPS APIs only; errors omit response bodies and secret values."""

    def __init__(self, route: str, *, client: httpx.AsyncClient | None = None, credentials: dict[str, str] | None = None):
        self.route = route
        self.client = client
        self.credentials = dict(credentials or {})
        self._model_effort_metadata: dict[str, dict] = {}

    def _key(self) -> str:
        names = {
            "openai-api": ("OPENAI_API_KEY",),
            "anthropic-api": ("ANTHROPIC_API_KEY",),
            "gemini-api": ("GEMINI_API_KEY", "GOOGLE_API_KEY"),
        }[self.route]
        for source in (self.credentials, os.environ):
            for name in names:
                if name in source:
                    value = source[name]
                    if not isinstance(value, str) or not value.strip():
                        raise ProviderError(f"The configured {name} connection is empty or invalid.")
                    return value
        raise ProviderError(f"{self.route} needs an existing {' or '.join(names)} connection. No key was created.")

    async def _post(self, url: str, headers: dict, body: dict) -> dict:
        try:
            if self.client is not None:
                response = await self.client.post(url, headers=headers, json=body, timeout=API_TIMEOUT, follow_redirects=False)
            else:
                async with httpx.AsyncClient(follow_redirects=False) as client:
                    response = await client.post(url, headers=headers, json=body, timeout=API_TIMEOUT)
        except httpx.HTTPError:
            raise ProviderError(f"{self.route} could not reach the official provider API.") from None
        if response.status_code >= 300:
            raise _provider_http_error(response, self.route)
        try:
            result = response.json()
        except (ValueError, TypeError):
            raise ProviderError(f"{self.route} returned an invalid JSON response.") from None
        if not isinstance(result, dict):
            raise ProviderError(f"{self.route} returned an invalid response shape.")
        return result

    async def _anthropic_effort(self, model: str, key: str, effort: str) -> None:
        if model not in self._model_effort_metadata:
            headers = {"x-api-key": key, "anthropic-version": "2023-06-01"}
            url = f"https://api.anthropic.com/v1/models/{quote(model, safe='')}"
            try:
                if self.client is not None:
                    response = await self.client.get(url, headers=headers, timeout=API_TIMEOUT, follow_redirects=False)
                else:
                    async with httpx.AsyncClient(follow_redirects=False) as client:
                        response = await client.get(url, headers=headers, timeout=API_TIMEOUT)
            except httpx.HTTPError:
                raise ProviderError("anthropic-api could not verify model reasoning-effort support.") from None
            if response.status_code >= 300:
                raise ProviderError(f"anthropic-api could not verify model reasoning-effort support (HTTP {response.status_code}); no inference request was sent.")
            try:
                metadata = response.json()
            except (ValueError, TypeError):
                raise ProviderError("anthropic-api returned invalid model capability metadata.") from None
            if not isinstance(metadata, dict):
                raise ProviderError("anthropic-api returned invalid model capability metadata.")
            self._model_effort_metadata[model] = metadata
        if effort not in supported_efforts(self.route, model, metadata=self._model_effort_metadata[model]):
            raise ProviderError("The Anthropic model does not advertise the requested reasoning effort; no inference request was sent. Choose auto or a supported model.")

    async def generate(self, messages: list[dict], tools: list[dict], *, model: str, cwd: str, effort: str = "") -> Action:
        self.latest_usage = None
        model = _api_model(model)
        effort = _require_effort(self.route, model, effort)
        key = self._key()
        history, declarations = _messages(messages), _tools(tools)
        if self.route == "openai-api":
            definitions = [{"type": "function", "name": f"tool_{i}", "description": t["description"], "parameters": t["schema"]} for i, t in enumerate(declarations)]
            body = {"model": model, "input": [{"role": m["role"], "content": _content(m, "openai")} for m in history], "tools": definitions, "parallel_tool_calls": False, "store": False}
            if effort:
                body["reasoning"] = {"effort": effort}
            result = await self._post("https://api.openai.com/v1/responses", {"Authorization": f"Bearer {key}"}, body)
            self.latest_usage = _actual_usage(result, self.route)
            if result.get("status") in {"failed", "cancelled", "incomplete"}:
                raise ProviderError("openai-api did not complete the model response.")
            calls, text = [], []
            for item in _objects(result.get("output", [])):
                if item.get("type") == "function_call":
                    calls.append(item)
                elif item.get("type") == "message":
                    text.extend(part["text"] for part in _objects(item.get("content", [])) if part.get("type") == "output_text" and isinstance(part.get("text"), str))
            if len(calls) > 1:
                raise ProviderError("The provider returned multiple tool decisions; none were executed.")
            if calls:
                return _native_action(calls[0].get("name", ""), calls[0].get("arguments"), "\n".join(text), tools)
            return _text_action("\n".join(text))
        if self.route == "anthropic-api":
            system = "\n\n".join(m["content"] for m in history if m["role"] == "system")
            body = {"model": model, "max_tokens": 4096, "system": system,
                    "messages": [{"role": m["role"], "content": _content(m, "anthropic")} for m in history if m["role"] != "system"],
                    "tools": [{"name": f"tool_{i}", "description": t["description"], "input_schema": t["schema"]} for i, t in enumerate(declarations)]}
            if declarations:
                body["tool_choice"] = {"type": "auto", "disable_parallel_tool_use": True}
            if effort:
                await self._anthropic_effort(model, key, effort)
                body["output_config"] = {"effort": effort}
            result = await self._post("https://api.anthropic.com/v1/messages", {"x-api-key": key, "anthropic-version": "2023-06-01"}, body)
            self.latest_usage = _actual_usage(result, self.route)
            if result.get("stop_reason") == "max_tokens":
                raise ProviderError("anthropic-api reached the output limit before completing its decision.")
            parts = _objects(result.get("content", []))
            calls = [p for p in parts if p.get("type") == "tool_use"]
            text = "\n".join(p["text"] for p in parts if p.get("type") == "text" and isinstance(p.get("text"), str))
            if len(calls) > 1:
                raise ProviderError("The provider returned multiple tool decisions; none were executed.")
            if calls:
                return _native_action(calls[0].get("name", ""), calls[0].get("input"), text, tools)
            return _text_action(text)
        system = "\n\n".join(m["content"] for m in history if m["role"] == "system")
        body = {"contents": [{"role": "model" if m["role"] == "assistant" else "user", "parts": _content(m, "gemini")} for m in history if m["role"] != "system"]}
        if system:
            body["systemInstruction"] = {"parts": [{"text": system}]}
        if declarations:
            body["tools"] = [{"functionDeclarations": [{"name": f"tool_{i}", "description": t["description"], "parametersJsonSchema": t["schema"]} for i, t in enumerate(declarations)]}]
        model_name = model.removeprefix("models/")
        result = await self._post(f"https://generativelanguage.googleapis.com/v1beta/models/{quote(model_name, safe='')}:generateContent", {"x-goog-api-key": key}, body)
        self.latest_usage = _actual_usage(result, self.route)
        candidates = _objects(result.get("candidates", []))
        if len(candidates) != 1 or candidates[0].get("finishReason") not in {None, "STOP"}:
            raise ProviderError("gemini-api did not return one complete model decision.")
        content = candidates[0].get("content", {})
        if not isinstance(content, dict):
            raise ProviderError("gemini-api returned an invalid response shape.")
        parts = _objects(content.get("parts", []))
        calls = [p["functionCall"] for p in parts if "functionCall" in p]
        if any(not isinstance(call, dict) for call in calls):
            raise ProviderError("gemini-api returned an invalid function decision.")
        text = "\n".join(p["text"] for p in parts if isinstance(p.get("text"), str))
        if len(calls) > 1:
            raise ProviderError("The provider returned multiple tool decisions; none were executed.")
        if calls:
            return _native_action(calls[0].get("name", ""), calls[0].get("args"), text, tools)
        return _text_action(text)


def _login_env() -> dict[str, str]:
    """A subscription route must not silently charge an inherited API key."""
    env = dict(os.environ)
    for name in tuple(env):
        if name.endswith(("_API_KEY", "_API_TOKEN")) or name in {
            "ANTHROPIC_AUTH_TOKEN", "ANTHROPIC_BASE_URL", "OPENAI_BASE_URL", "OPENAI_API_BASE",
            "GOOGLE_GENAI_USE_VERTEXAI", "GOOGLE_GENAI_USE_GCA", "GOOGLE_APPLICATION_CREDENTIALS",
            "CODE_ASSIST_ENDPOINT", "GOOGLE_GEMINI_BASE_URL", "GOOGLE_VERTEX_BASE_URL",
            "CLAUDE_CODE_USE_BEDROCK", "CLAUDE_CODE_USE_VERTEX", "CLAUDE_CODE_USE_FOUNDRY",
        }:
            env.pop(name, None)
    env.pop("CLAUDECODE", None)
    return env


async def _run_cli(argv: list[str], *, prompt: str = "", env: dict[str, str], cwd: str) -> str:
    """Bounded subprocess IO; abort kills the whole inference process tree."""
    try:
        proc = await spawn(*argv, stdin=asyncio.subprocess.PIPE, stdout=asyncio.subprocess.PIPE,
                                                    stderr=asyncio.subprocess.PIPE, env=env, cwd=cwd)
    except OSError:
        raise ProviderError("The selected login CLI could not be started.") from None

    async def bounded(stream):
        parts, size = [], 0
        while chunk := await stream.read(16384):
            size += len(chunk)
            if size > MAX_OUTPUT_BYTES:
                raise ProviderError("The login CLI exceeded its response limit.")
            parts.append(chunk)
        return b"".join(parts)

    async def send_input():
        try:
            proc.stdin.write(prompt.encode())
            await proc.stdin.drain()
        except (BrokenPipeError, ConnectionResetError):
            pass
        finally:
            proc.stdin.close()

    async def exchange():
        stdout, _stderr, _ = await asyncio.gather(bounded(proc.stdout), bounded(proc.stderr), send_input())
        await proc.wait()
        return stdout, _stderr

    try:
        stdout, stderr = await asyncio.wait_for(exchange(), CLI_TIMEOUT)
    except BaseException as error:
        await terminate_tree(proc)
        if isinstance(error, TimeoutError):
            raise ProviderError("The login CLI exceeded its inference time limit.") from None
        raise
    await terminate_tree(proc)
    if proc.returncode:
        if '--kiro-inference-only' in argv:
            if not stdout.strip():
                raise _codex_failure(stderr.decode(errors='replace'), {'exit_code': proc.returncode, 'stdout_empty': True})
            try:
                _assert_codex_no_native_tools(stdout.decode(errors='replace'))
            except ProviderError as error:
                error.diagnostics['exit_code'] = proc.returncode
                raise error from None
            raise _codex_failure(stderr.decode(errors='replace'), {'exit_code': proc.returncode})
        try:
            failure = json.loads(stdout)
        except (ValueError, TypeError):
            failure = {}
        if isinstance(failure, dict) and failure.get("api_error_code") == "oauth_not_allowed_for_organization":
            raise ProviderError("Claude subscription access was refused (oauth_not_allowed_for_organization, HTTP 403). Check that account's organization and subscription access, or explicitly select the Anthropic API connection. No API fallback was attempted.")
        raise ProviderError(f"The login CLI exited with status {proc.returncode}; check its sign-in and model access.")
    return stdout.decode(errors="replace")


def _login_prompt(messages: list[dict], tools: list[dict], cwd: str, *, structured: bool = False) -> str:
    history = text_messages(_messages(messages))
    for message in history:
        if message["role"] != "assistant":
            continue
        try:
            action = json.loads(message["content"])
            validate(action, ACTION_SCHEMA)
            if structured:
                wire = {"text": action["text"], "tool": action["tool"],
                        "arguments_tree": encode_arguments(action["arguments"])}
            else:
                wire = {"text": action["text"], "tool": action["tool"],
                        "arguments_json": json.dumps(action["arguments"], ensure_ascii=False)}
            message["content"] = json.dumps(wire, ensure_ascii=False)
        except (json.JSONDecodeError, ValidationError, ValueError, TypeError):
            continue  # Historical prose remains data, not a new decision.
    if structured:
        instruction = (
            "Return exactly one JSON action matching the schema. Do not run any native tool. "
            "The common runtime executes requested tools after Kiro policy and approval. "
            "The CLI read-only sandbox isolates this inference process; it does not describe "
            "the separate Crew executor's permissions. Request a listed tool through a JSON "
            "decision rather than attempting native execution. Only available_tools may be "
            "requested; missing tools and policy or approval denials remain binding. "
            "arguments_tree is a list of key/value entries. JSON objects inside values are "
            "represented as {entries: [key/value entries]}; arrays stay arrays and scalar values "
            "stay scalars. Do not serialize arguments or argument values as JSON strings. "
            "The decoded arguments object must match the selected tool's original input schema. "
            "Preserve literal quotes, newlines and backslashes in string values. "
            "For final text use tool=null and arguments_tree=[].")
    else:
        instruction = (
            "Return exactly one JSON action matching the schema. Do not run any native tool. "
            "The common runtime executes requested tools after Kiro policy and approval. "
            "arguments_json must be a JSON object serialized as a string. "
            "Use tool=null and arguments_json=\"{}\" for a final text response.")
    return json.dumps({"instruction": instruction,
                       "schema": CODEX_DECISION_SCHEMA if structured else LOGIN_SCHEMA,
                       "working_directory": cwd, "messages": history,
                       "available_tools": _tools(tools)}, ensure_ascii=False)


def _login_action(value: Any, tools: list[dict], *, structured: bool = False) -> Action:
    if isinstance(value, str):
        try:
            value = json.loads(value)
        except (json.JSONDecodeError, RecursionError):
            raise LoginDecisionError("The login model did not return a complete JSON decision.") from None
    if structured:
        if (not isinstance(value, dict) or set(value) != {"text", "tool", "arguments_tree"}
                or not isinstance(value["text"], str)
                or value["tool"] is not None and not isinstance(value["tool"], str)):
            raise LoginDecisionError("The login model returned an invalid structured decision shape.")
        try:
            arguments = decode_arguments(value["arguments_tree"])
        except ValueError:
            raise LoginDecisionError("The login model returned invalid structured arguments.") from None
    else:
        try:
            validate(value, LOGIN_SCHEMA)
            arguments = json.loads(value["arguments_json"])
        except (ValidationError, json.JSONDecodeError, RecursionError):
            raise LoginDecisionError("The login model returned an invalid decision shape.") from None
    # Tool identity, argument schema and text-only invariants remain authoritative.
    return parse_action({"text": value["text"], "tool": value["tool"], "arguments": arguments}, tools)


def _codex_failure(message: object, diagnostics: dict | None = None) -> ProviderError:
    text = message.casefold() if isinstance(message, str) else ''
    code, advice = 'provider_error', 'Check the selected Codex connection and retry when it is available.'
    for candidate, markers, action in [
        ('context_limit', ('context window', 'maximum context', 'context_length_exceeded', 'too many tokens', 'input too large'), 'Compact this Crew session before retrying.'),
        ('quota_exceeded', ('usage limit', 'quota', 'rate limit', 'rate_limit', '429'), 'Check the Codex account usage limit before retrying.'),
        ('auth_required', ('unauthorized', 'authentication', 'token expired', 'refresh token', 'refresh_token', '401'), 'Sign in again with the official Codex CLI.'),
        ('model_unavailable', ('model not found', 'model does not exist', 'unsupported model', 'model_not_found', 'modelnotfound', 'not supported with', 'model is not supported'), 'Choose a Codex model available to this account.'),
        ('network_error', ('disconnected', 'websocket', 'connection', 'stream closed', 'reconnect', 'timed out'), 'Check the Codex network connection before retrying.'),
    ]:
        if any(marker in text for marker in markers):
            code, advice = candidate, action
            break
    return ProviderError('Codex inference failed (' + code + '). ' + advice + ' No provider or API fallback was attempted.', code=code, diagnostics=diagnostics)

def _assert_codex_no_native_tools(raw: str) -> None:
    errors, last_completed, last_error, failed = [], -1, -1, False
    counts = {}
    if not raw.strip():
        raise ProviderError('The inference-only Codex build returned no events.', code='provider_error')
    for index, line in enumerate(raw.splitlines()):
        try:
            event = json.loads(line)
        except json.JSONDecodeError:
            raise ProviderError("The inference-only Codex build returned an invalid event stream.") from None
        if not isinstance(event, dict) or not isinstance(event.get('type'), str):
            raise ProviderError('The inference-only Codex build returned an invalid event shape.')
        kind = event['type']
        if kind in {'error', 'turn.failed', 'turn.completed'}:
            counts[kind] = counts.get(kind, 0) + 1
        if kind == 'turn.completed':
            last_completed = index
        if kind in {'error', 'turn.failed'}:
            last_error = index
            failed = failed or kind == 'turn.failed'
            error = event.get('error') if kind == 'turn.failed' else event
            errors.append(error.get('message') if isinstance(error, dict) else None)
        if event.get("type", "").startswith("item."):
            item = event.get("item")
            # Exec's Error item is also used for nonfatal startup warnings and
            # model reroute notices. Terminal failure is decided after all events.
            if not isinstance(item, dict) or item.get("type") not in {"agent_message", "reasoning", "error"}:
                raise ProviderError("The inference-only Codex build reported a native tool item; its response was refused.")
    # Codex's event processor keeps running after an Error notification. A later
    # successful turn completion and validated decision can recover that error.
    # Explicit turn.failed, later errors and every native tool remain refused.
    if failed or errors and last_error > last_completed:
        raise _codex_failure(errors[-1] if errors else None, {'event_counts': counts})

class LoginProvider(Provider):
    def __init__(self, route: str):
        self.route = route

    async def generate(self, messages: list[dict], tools: list[dict], *, model: str, cwd: str, effort: str = "") -> Action:
        try:
            async with asyncio.timeout(CLI_TIMEOUT):
                try:
                    return await self._generate(messages, tools, model=model, cwd=cwd, effort=effort)
                except LoginDecisionError:
                    if self.route != "codex-login":
                        raise
                    correction = {"role": "system", "content":
                        "The previous malformed decision was discarded without executing any tool. "
                        "Return one decision using the supplied typed schema and arguments_tree entries. "
                        "Keep strings literal; do not JSON-encode argument values. "
                        "For final text use tool=null and arguments_tree=[]."}
                    return await self._generate([*messages, correction], tools, model=model, cwd=cwd, effort=effort)
        except TimeoutError:
            raise ProviderError("The login CLI exceeded its inference time limit.") from None

    async def _generate(self, messages: list[dict], tools: list[dict], *, model: str, cwd: str, effort: str = "") -> Action:
        self.latest_usage = None
        history = _messages(messages)
        images = [image for message in history for image in message.get('images', [])]
        if images and self.route == 'gemini-login':
            raise ProviderError('This login connection has no verified inference-only image input contract. Explicitly select its API connection for images; nothing was sent or billed.')
        effort = _require_effort(self.route, model, effort)
        if self.route == "codex-login":
            binary = os.environ.get("KIRO_CODEX_INFERENCE_BIN")
            if not binary or not Path(binary).is_file():
                raise ProviderError("codex-login needs the verified inference-only Codex build with an empty native ToolPolicy. Install it and set KIRO_CODEX_INFERENCE_BIN; the ordinary CLI is not used as a fallback.")
        else:
            binary = shutil.which("claude" if self.route == "claude-login" else "gemini")
        if not binary:
            raise ProviderError(f"Install and sign in to the official {'Claude Code' if self.route == 'claude-login' else 'Gemini CLI'} first.")
        env = _login_env()
        with tempfile.TemporaryDirectory(prefix="kiro-inference-", dir=os.environ.get("KIRO_UNIFIED_SCRATCH")) as scratch:
            scratch = str(Path(scratch).resolve() / 'private')
            private_directory(Path(scratch))
            prompt = _login_prompt(messages, tools, cwd, structured=self.route == "codex-login")
            if self.route == "codex-login":
                help_text = await _run_cli([binary, "--help"], env=env, cwd=scratch)
                if "--kiro-inference-only" not in help_text:
                    raise ProviderError("KIRO_CODEX_INFERENCE_BIN does not expose the verified inference-only contract.")
                schema = Path(scratch) / "action-schema.json"
                schema.write_text(json.dumps(CODEX_DECISION_SCHEMA), encoding="utf-8")
                output = Path(scratch) / "decision.json"
                env["KIRO_CODEX_INFERENCE_ONLY"] = "1"
                argv = [binary, "--kiro-inference-only", "--ignore-user-config", "--ignore-rules", "--ephemeral",
                        "--skip-git-repo-check", "--sandbox", "read-only", "--json", "--output-schema", str(schema),
                        "--output-last-message", str(output)]
                for setting in ['approval_policy="never"', 'web_search="disabled"', 'features.hooks=false',
                                'features.plugins=false', 'features.apps=false', 'features.skill_search=false',
                                'features.skip_host_skill_discovery=true', 'project_doc_max_bytes=0',
                                'features.code_mode=false', 'features.code_mode_host=false', 'features.code_mode_only=false',
                                'features.shell_snapshot=false', 'features.unified_exec=false', 'features.shell_tool=false',
                                'suppress_unstable_features_warning=true']:
                    argv.extend(["--config", setting])
                if model != "auto":
                    argv.extend(["--model", model])
                if effort:
                    argv.extend(["--config", f"model_reasoning_effort={json.dumps(effort)}"])
                if images:
                    if '--image' not in help_text:
                        raise ProviderError('This inference-only Codex build does not advertise image input; update the pinned build or explicitly select an image-capable API connection.')
                    import base64
                    for index, image in enumerate(images):
                        attachment = Path(scratch) / ('image-' + str(index) + '.' + image['mimeType'].split('/')[1])
                        create_private(attachment, base64.b64decode(image['data']), max_bytes=1_048_576)
                        argv.extend(['--image', str(attachment)])
                argv.append("-")
            elif self.route == "claude-login":
                help_text = await _run_cli([binary, "--help"], env=env, cwd=scratch)
                if any(flag not in help_text for flag in ("--safe-mode", "--tools", "--strict-mcp-config", "--json-schema", "--no-session-persistence")):
                    raise ProviderError("This Claude Code version cannot establish the required inference-only mode. Update the official CLI.")
                if effort and "--effort" not in help_text:
                    raise ProviderError("This Claude Code version cannot apply the requested reasoning effort. Update the official CLI or choose auto.")
                argv = [binary, "--print", "--safe-mode", "--tools", "", "--strict-mcp-config", "--mcp-config", '{"mcpServers":{}}',
                        "--disable-slash-commands", "--no-chrome", "--no-session-persistence", "--output-format", "json", "--json-schema", json.dumps(LOGIN_SCHEMA),
                        "--settings", '{"disableAllHooks":true}', "--permission-prompts", "none"]
                if images:
                    if '--input-format' not in help_text or '--output-format' not in help_text:
                        raise ProviderError('This Claude Code version cannot accept structured inline image input; update it or explicitly select the API connection.')
                    argv[argv.index('--output-format') + 1] = 'stream-json'
                    argv.extend(['--input-format', 'stream-json', '--verbose'])
                    blocks = [{'type': 'image', 'source': {'type': 'base64', 'media_type': image['mimeType'], 'data': image['data']}} for image in images]
                    blocks.append({'type': 'text', 'text': prompt})
                    prompt = json.dumps({'type': 'user', 'message': {'role': 'user', 'content': blocks}}, ensure_ascii=False) + '\n'
                if model != "auto":
                    argv.extend(["--model", model])
                if effort:
                    argv.extend(["--effort", effort])
            else:
                version = (await _run_cli([binary, "--version"], env=env, cwd=scratch)).strip()
                if version != GEMINI_INFERENCE_CLI_VERSION:
                    raise ProviderError(f"This Gemini CLI version has not been verified for an empty tools registry (verified: {GEMINI_INFERENCE_CLI_VERSION}). Use its API connection until verified.")
                home = Path(scratch)
                isolated = home / ".gemini"
                isolated.mkdir(mode=0o700)
                original = Path(os.environ.get("GEMINI_CLI_HOME", str(Path.home()))) / ".gemini"
                oauth = original / "oauth_creds.json"
                if not oauth.is_file():
                    raise ProviderError("Gemini CLI subscription sign-in was not found. Sign in with the official Gemini CLI first.")
                for filename in ("oauth_creds.json", "google_accounts.json"):
                    source = original / filename
                    if source.is_file():
                        if os.name == 'nt':
                            try:
                                os.link(source, isolated / filename)
                            except OSError:
                                raise ProviderError('Gemini CLI credential isolation requires the scratch directory on the same Windows volume as its sign-in files. Set KIRO_UNIFIED_SCRATCH accordingly; credentials are not copied.') from None
                        else:
                            (isolated / filename).symlink_to(source)
                settings = {"tools": {"core": [], "discoveryCommand": None}, "mcpServers": {}, "hooksConfig": {"enabled": False},
                            "skills": {"enabled": False}, "experimental": {"enableAgents": False}, "context": {"fileName": []},
                            "security": {"auth": {"selectedType": "oauth-personal"}}}
                config = isolated / "settings.json"
                config.write_text(json.dumps(settings), encoding="utf-8")
                empty = home / "system-defaults.json"
                empty.write_text("{}", encoding="utf-8")
                env.update({"GEMINI_CLI_HOME": scratch, "GEMINI_CLI_SYSTEM_SETTINGS_PATH": str(config),
                            "GEMINI_CLI_SYSTEM_DEFAULTS_PATH": str(empty), "GEMINI_CLI_NO_RELAUNCH": "true"})
                argv = [binary, "--prompt", "Return only the JSON action for the supplied common-runtime conversation.", "--output-format", "json", "--extensions", "none"]
                if model != "auto":
                    argv.extend(["--model", model])
            raw = await _run_cli(argv, prompt=prompt, env=env, cwd=scratch)
            if self.route == "codex-login":
                _assert_codex_no_native_tools(raw)
                for line in raw.splitlines():
                    event = json.loads(line)
                    if event.get('type') == 'turn.completed':
                        self.latest_usage = _actual_usage(event, self.route)
                if not output.is_file():
                    raise ProviderError("The inference-only Codex build returned no final decision.")
                return _login_action(output.read_text(encoding="utf-8"), tools, structured=True)
        try:
            if images and self.route == 'claude-login':
                events = [json.loads(line) for line in raw.splitlines() if line.strip()]
                if any(not isinstance(event, dict) for event in events):
                    raise ValueError
                results = [event for event in events if event.get('type') == 'result']
                if len(results) != 1:
                    raise ValueError
                envelope = results[0]
            else:
                envelope = json.loads(raw)
        except (json.JSONDecodeError, ValueError):
            raise ProviderError("The login CLI did not return a valid JSON response.") from None
        if not isinstance(envelope, dict) or envelope.get("is_error") or envelope.get("error") or envelope.get("permission_denials"):
            raise ProviderError("The login CLI could not complete the model request.")
        self.latest_usage = _actual_usage(envelope, self.route)
        if self.route == "claude-login":
            value = envelope.get("structured_output", envelope.get("result"))
        else:
            value = envelope.get("response")
            stats = envelope.get("stats", {})
            tool_stats = stats.get("tools", {}) if isinstance(stats, dict) else None
            if not isinstance(tool_stats, dict):
                raise ProviderError("Gemini CLI returned invalid inference statistics.")
            if tool_stats.get("totalCalls", 0):
                raise ProviderError("Gemini CLI reported a native tool call; the response was refused.")
        return _login_action(value, tools)


def make_provider(route: str, *, credentials: dict[str, str] | None = None) -> Provider:
    from .activity import observe_provider
    if route == 'opencodex':
        from .opencodex_provider import OpenCodexProvider
        return observe_provider(OpenCodexProvider(), route)
    if route == 'antigravity-oauth':
        from .google_oauth import GoogleOAuthManager
        from .antigravity_provider import AntigravityProvider
        return observe_provider(AntigravityProvider(GoogleOAuthManager()), route)
    if route in {"openai-api", "anthropic-api", "gemini-api"}:
        return observe_provider(APIProvider(route, credentials=credentials), route)
    if route in {"codex-login", "claude-login", "gemini-login"}:
        return observe_provider(LoginProvider(route), route)
    raise ProviderError("Unknown model connection; select a configured login or official API route.")
