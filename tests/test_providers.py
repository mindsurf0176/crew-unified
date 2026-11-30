import asyncio
import json
import os
import sys
from pathlib import Path

import httpx
import pytest

from kiro_unified import providers as p


TOOLS = [{"name": "@crew/read", "description": "Read one file", "inputSchema": {
    "type": "object", "properties": {"path": {"type": "string"}}, "required": ["path"], "additionalProperties": False}}]
MESSAGES = [{"role": "system", "content": "Kiro owns policy"}, {"role": "user", "content": "Read README"}]
TEXT = {"text": "Done", "tool": None, "arguments": {}}
CALL = {"text": "Reading", "tool": "@crew/read", "arguments": {"path": "README"}}
LOGIN_TEXT = {"text": "Done", "tool": None, "arguments_json": "{}"}
LOGIN_CALL = {"text": "Reading", "tool": "@crew/read", "arguments_json": '{"path":"README"}'}
CODEX_TEXT = {"text": "Done", "tool": None, "arguments_tree": []}
CODEX_CALL = {"text": "Reading", "tool": "@crew/read", "arguments_tree": [{"key": "path", "value": "README"}]}



def test_parse_action_keeps_real_tool_name_and_validates_arguments():
    assert p.parse_action(json.dumps(CALL), TOOLS) == p.Action(**CALL)
    assert p.parse_action(TEXT, TOOLS) == p.Action(text="Done")


@pytest.mark.parametrize("value", ["not json", "```json\n{}\n```", {}, [], {"text": " ", "tool": None, "arguments": {}},
    {"text": "", "tool": "unknown", "arguments": {}},
    {"text": "", "tool": "@crew/read", "arguments": {"path": 1}},
    {"text": "", "tool": "@crew/read", "arguments": {"path": "r", "execute": "anything"}},
    {"text": "", "tool": None, "arguments": {"command": "touch file"}},
    {"text": "", "tool": None, "arguments": {}, "execute": True}])
def test_parse_action_refuses_invalid_decision(value):
    with pytest.raises(p.ProviderError):
        p.parse_action(value, TOOLS)


@pytest.mark.asyncio
@pytest.mark.parametrize("route,key,endpoint,result", [
    ("openai-api", "OPENAI_API_KEY", "api.openai.com", {"status": "completed", "output": [{"type": "function_call", "name": "tool_0", "arguments": '{"path":"README"}'}]}),
    ("anthropic-api", "ANTHROPIC_API_KEY", "api.anthropic.com", {"content": [{"type": "tool_use", "name": "tool_0", "input": {"path": "README"}}]}),
    ("gemini-api", "GEMINI_API_KEY", "generativelanguage.googleapis.com", {"candidates": [{"finishReason": "STOP", "content": {"parts": [{"functionCall": {"name": "tool_0", "args": {"path": "README"}}}]}}]}),
])
async def test_official_api_returns_decisions_without_executing_tools(monkeypatch, route, key, endpoint, result):
    monkeypatch.setenv(key, "test-secret-not-a-real-key")
    captured = []

    def respond(request):
        captured.append(request)
        return httpx.Response(200, json=result)

    async with httpx.AsyncClient(transport=httpx.MockTransport(respond)) as client:
        action = await p.APIProvider(route, client=client).generate(MESSAGES, TOOLS, model="explicit-model", cwd="/workspace")
    assert action.tool == "@crew/read"
    assert action.arguments == {"path": "README"}
    assert captured[0].url.scheme == "https" and captured[0].url.host == endpoint
    assert "test-secret" not in str(captured[0].url)
    body = json.loads(captured[0].content)
    definitions = body.get("tools", [])
    assert definitions
    function = definitions[0]["functionDeclarations"][0] if route == "gemini-api" else definitions[0]
    assert function["name"] == "tool_0" and "@crew/read" in function["description"]
    if route == "openai-api":
        assert body["parallel_tool_calls"] is False and body["store"] is False
        assert definitions[0]["parameters"] == TOOLS[0]["inputSchema"]
    if route == "anthropic-api":
        assert body["system"] == "Kiro owns policy"
        assert body["tool_choice"]["disable_parallel_tool_use"] is True
        assert definitions[0]["input_schema"] == TOOLS[0]["inputSchema"]
    if route == "gemini-api":
        assert body["systemInstruction"]["parts"] == [{"text": "Kiro owns policy"}]
        assert definitions[0]["functionDeclarations"][0]["parametersJsonSchema"] == TOOLS[0]["inputSchema"]


@pytest.mark.asyncio
@pytest.mark.parametrize("route,names", [("openai-api", ["OPENAI_API_KEY"]), ("anthropic-api", ["ANTHROPIC_API_KEY"]), ("gemini-api", ["GEMINI_API_KEY", "GOOGLE_API_KEY"])])
async def test_missing_key_never_creates_or_falls_back(monkeypatch, route, names):
    for name in names:
        monkeypatch.delenv(name, raising=False)
    with pytest.raises(p.ProviderError, match="No key was created"):
        await p.make_provider(route).generate(MESSAGES, TOOLS, model="model", cwd="/workspace")


def test_host_resolved_vault_credentials_override_inherited_environment(monkeypatch):
    monkeypatch.setenv("OPENAI_API_KEY", "environment-key")
    provider = p.make_provider("openai-api", credentials={"OPENAI_API_KEY": "vault-key"})
    assert provider._key() == "vault-key"
    monkeypatch.setenv("GEMINI_API_KEY", "environment-key")
    assert p.make_provider("gemini-api", credentials={"GOOGLE_API_KEY": "vault-alias"})._key() == "vault-alias"


def test_empty_host_credential_refuses_instead_of_silent_fallback(monkeypatch):
    monkeypatch.setenv("OPENAI_API_KEY", "environment-key")
    with pytest.raises(p.ProviderError, match="empty or invalid"):
        p.make_provider("openai-api", credentials={"OPENAI_API_KEY": ""})._key()


def test_api_credentials_are_not_attached_to_login_provider():
    provider = p.make_provider("claude-login", credentials={"ANTHROPIC_API_KEY": "do-not-charge"})
    assert not hasattr(provider, "credentials")


@pytest.mark.asyncio
async def test_api_requires_explicit_model_before_sending_request():
    with pytest.raises(p.ProviderError, match="explicit model"):
        await p.make_provider("openai-api").generate(MESSAGES, TOOLS, model="auto", cwd="/workspace")


@pytest.mark.asyncio
async def test_gemini_accepts_model_name_from_official_list_response():
    captured = []
    def respond(request):
        captured.append(request)
        return httpx.Response(200, json={"candidates": [{"finishReason": "STOP", "content": {"parts": [{"text": "Done"}]}}]})
    async with httpx.AsyncClient(transport=httpx.MockTransport(respond)) as client:
        action = await p.APIProvider("gemini-api", client=client, credentials={"GEMINI_API_KEY": "test"}).generate(MESSAGES, [], model="models/example-model", cwd="/")
    assert captured[0].url.path == "/v1beta/models/example-model:generateContent"
    assert action.text == "Done"


@pytest.mark.asyncio
async def test_api_error_never_echoes_body_or_credentials(monkeypatch):
    monkeypatch.setenv("OPENAI_API_KEY", "secret-key")
    async with httpx.AsyncClient(transport=httpx.MockTransport(lambda request: httpx.Response(401, text="secret-key provider failure"))) as client:
        with pytest.raises(p.ProviderError) as error:
            await p.APIProvider("openai-api", client=client).generate(MESSAGES, [], model="model", cwd="/")
    assert "HTTP 401" in str(error.value)
    assert "secret-key" not in str(error.value)


@pytest.mark.asyncio
async def test_multiple_tool_calls_are_refused_before_any_execution(monkeypatch):
    monkeypatch.setenv("OPENAI_API_KEY", "test")
    calls = [{"type": "function_call", "name": "tool_0", "arguments": '{"path":"r"}'}] * 2
    async with httpx.AsyncClient(transport=httpx.MockTransport(lambda request: httpx.Response(200, json={"output": calls}))) as client:
        with pytest.raises(p.ProviderError, match="multiple"):
            await p.APIProvider("openai-api", client=client).generate(MESSAGES, TOOLS, model="model", cwd="/")


@pytest.mark.asyncio
async def test_unknown_vendor_function_name_is_refused(monkeypatch):
    monkeypatch.setenv("ANTHROPIC_API_KEY", "test")
    async with httpx.AsyncClient(transport=httpx.MockTransport(lambda request: httpx.Response(200, json={"content": [{"type": "tool_use", "name": "execute", "input": {}}]}))) as client:
        with pytest.raises(p.ProviderError, match="unknown function"):
            await p.APIProvider("anthropic-api", client=client).generate(MESSAGES, TOOLS, model="model", cwd="/")


@pytest.mark.asyncio
@pytest.mark.parametrize("result", [{}, {"output": "invalid"}, {"output": [None]},
    {"output": [{"type": "message", "content": ["invalid"]}]}, {"status": "incomplete", "output": []}])
async def test_malformed_or_empty_api_response_fails_closed(monkeypatch, result):
    monkeypatch.setenv("OPENAI_API_KEY", "test")
    async with httpx.AsyncClient(transport=httpx.MockTransport(lambda request: httpx.Response(200, json=result))) as client:
        with pytest.raises(p.ProviderError):
            await p.APIProvider("openai-api", client=client).generate(MESSAGES, TOOLS, model="model", cwd="/")


def test_login_environment_cannot_silently_charge_api_keys(monkeypatch):
    for name in ["OPENAI_API_KEY", "ANTHROPIC_API_KEY", "GEMINI_API_KEY", "ANTHROPIC_AUTH_TOKEN", "CLAUDE_CODE_USE_BEDROCK", "CODE_ASSIST_ENDPOINT", "GOOGLE_GEMINI_BASE_URL"]:
        monkeypatch.setenv(name, "private")
    env = p._login_env()
    assert all(name not in env for name in ["OPENAI_API_KEY", "ANTHROPIC_API_KEY", "GEMINI_API_KEY", "ANTHROPIC_AUTH_TOKEN", "CLAUDE_CODE_USE_BEDROCK", "CODE_ASSIST_ENDPOINT", "GOOGLE_GEMINI_BASE_URL"])


@pytest.mark.asyncio
async def test_codex_login_refuses_public_cli_until_zero_tools_transport_exists(monkeypatch):
    monkeypatch.delenv("KIRO_CODEX_INFERENCE_BIN", raising=False)
    with pytest.raises(p.ProviderError, match="empty native ToolPolicy"):
        await p.make_provider("codex-login").generate(MESSAGES, TOOLS, model="auto", cwd="/")


@pytest.mark.asyncio
async def test_claude_uses_no_tools_no_mcp_no_customizations_and_subscription_auth(monkeypatch, tmp_path):
    monkeypatch.setenv("KIRO_UNIFIED_SCRATCH", str(tmp_path))
    monkeypatch.setenv("ANTHROPIC_API_KEY", "should-not-charge")
    monkeypatch.setattr(p.shutil, "which", lambda binary: "/trusted/" + binary)
    calls = []

    async def fake_run(argv, *, prompt="", env, cwd):
        calls.append((argv, prompt, env, cwd))
        if "--help" in argv:
            return "--safe-mode --tools --strict-mcp-config --json-schema --no-session-persistence"
        assert json.loads(prompt)["available_tools"][0]["name"] == "@crew/read"
        return json.dumps({"structured_output": LOGIN_CALL, "is_error": False})

    monkeypatch.setattr(p, "_run_cli", fake_run)
    assert (await p.make_provider("claude-login").generate(MESSAGES, TOOLS, model="test-model", cwd="/actual/project")).tool == "@crew/read"
    argv, _, env, cwd = calls[-1]
    assert argv[argv.index("--tools") + 1] == ""
    assert argv[argv.index("--mcp-config") + 1] == '{"mcpServers":{}}'
    assert "--safe-mode" in argv and "--disable-slash-commands" in argv and "--no-chrome" in argv
    assert "ANTHROPIC_API_KEY" not in env
    assert "--model" in argv and "test-model" in argv
    assert cwd != "/actual/project" and not Path(cwd).exists()


@pytest.mark.asyncio
async def test_claude_refuses_missing_tool_suppression_flag(monkeypatch):
    monkeypatch.setattr(p.shutil, "which", lambda binary: "/trusted/" + binary)
    async def fake_run(*args, **kwargs):
        return "--tools"
    monkeypatch.setattr(p, "_run_cli", fake_run)
    with pytest.raises(p.ProviderError, match="inference-only"):
        await p.make_provider("claude-login").generate(MESSAGES, TOOLS, model="auto", cwd="/")


@pytest.mark.asyncio
async def test_gemini_isolates_config_and_keeps_empty_registry(monkeypatch, tmp_path):
    original = tmp_path / "original"
    (original / ".gemini").mkdir(parents=True)
    (original / ".gemini/oauth_creds.json").write_text("not-read-by-provider")
    monkeypatch.setenv("GEMINI_CLI_HOME", str(original))
    monkeypatch.setenv("GEMINI_API_KEY", "do-not-charge")
    monkeypatch.setenv("KIRO_UNIFIED_SCRATCH", str(tmp_path))
    monkeypatch.setattr(p.shutil, "which", lambda binary: "/trusted/" + binary)
    calls = []

    async def fake_run(argv, *, prompt="", env, cwd):
        if "--version" in argv:
            return "0.46.0\n"
        settings = json.loads(Path(env["GEMINI_CLI_SYSTEM_SETTINGS_PATH"]).read_text())
        assert settings["tools"]["core"] == []
        assert settings["hooksConfig"]["enabled"] is False
        assert settings["mcpServers"] == {} and settings["skills"]["enabled"] is False
        assert settings["security"]["auth"]["selectedType"] == "oauth-personal"
        assert "GEMINI_API_KEY" not in env
        linked = Path(env["GEMINI_CLI_HOME"]) / ".gemini/oauth_creds.json"
        assert linked.samefile(original / ".gemini/oauth_creds.json")
        calls.append((argv, cwd))
        return json.dumps({"response": json.dumps(LOGIN_TEXT), "stats": {"tools": {"totalCalls": 0}}})

    monkeypatch.setattr(p, "_run_cli", fake_run)
    assert (await p.make_provider("gemini-login").generate(MESSAGES, TOOLS, model="auto", cwd="/workspace")).text == "Done"
    assert calls[0][0][-2:] == ["--extensions", "none"]
    assert not Path(calls[0][1]).exists()
    assert (original / ".gemini/oauth_creds.json").read_text() == "not-read-by-provider"


@pytest.mark.asyncio
async def test_gemini_refuses_unverified_cli_version(monkeypatch):
    monkeypatch.setattr(p.shutil, "which", lambda binary: "/trusted/" + binary)
    calls = []
    async def fake_run(argv, **kwargs):
        calls.append(argv)
        return "future-version"
    monkeypatch.setattr(p, "_run_cli", fake_run)
    with pytest.raises(p.ProviderError, match="not been verified"):
        await p.make_provider("gemini-login").generate(MESSAGES, TOOLS, model="auto", cwd="/")
    assert calls == [["/trusted/gemini", "--version"]]


@pytest.mark.asyncio
async def test_verified_gemini_without_oauth_refuses_before_model_request(monkeypatch, tmp_path):
    monkeypatch.setenv("GEMINI_CLI_HOME", str(tmp_path / "no-sign-in"))
    monkeypatch.setattr(p.shutil, "which", lambda binary: "/trusted/" + binary)
    calls = []
    async def fake_run(argv, **kwargs):
        calls.append(argv)
        assert argv == ["/trusted/gemini", "--version"]
        return p.GEMINI_INFERENCE_CLI_VERSION
    monkeypatch.setattr(p, "_run_cli", fake_run)
    with pytest.raises(p.ProviderError, match="Sign in with the official Gemini CLI"):
        await p.make_provider("gemini-login").generate(MESSAGES, TOOLS, model="auto", cwd="/")
    assert calls == [["/trusted/gemini", "--version"]]


@pytest.mark.asyncio
async def test_subprocess_failure_does_not_echo_stderr(tmp_path):
    with pytest.raises(p.ProviderError) as error:
        await p._run_cli([sys.executable, '-c', 'import sys; sys.stdin.read(); print("secret-value",file=sys.stderr); sys.exit(7)'], env=dict(os.environ), cwd=str(tmp_path))
    assert "status 7" in str(error.value) and "secret-value" not in str(error.value)


@pytest.mark.asyncio
async def test_claude_entitlement_error_is_actionable_without_exposing_response(tmp_path):
    response = json.dumps({"api_error_code": "oauth_not_allowed_for_organization", "result": "private-secret"})
    with pytest.raises(p.ProviderError) as error:
        await p._run_cli([sys.executable, '-c', 'import sys; sys.stdin.read(); print(' + repr(response) + '); sys.exit(1)'], env=dict(os.environ), cwd=str(tmp_path))
    assert "oauth_not_allowed_for_organization" in str(error.value)
    assert "No API fallback" in str(error.value)
    assert "private-secret" not in str(error.value)


@pytest.mark.asyncio
async def test_subprocess_timeout_is_bounded_and_child_is_reaped(monkeypatch, tmp_path):
    monkeypatch.setattr(p, "CLI_TIMEOUT", 0.05)
    with pytest.raises(p.ProviderError, match="time limit"):
        await p._run_cli([sys.executable, '-c', 'import sys,time; sys.stdin.read(); time.sleep(10)'], env=dict(os.environ), cwd=str(tmp_path))


@pytest.mark.asyncio
async def test_codex_only_uses_verified_empty_tool_policy_build(monkeypatch, tmp_path):
    executable = tmp_path / "codex-inference"
    executable.touch()
    monkeypatch.setenv("KIRO_CODEX_INFERENCE_BIN", str(executable))
    calls = []

    async def fake_run(argv, *, prompt="", env, cwd):
        if "--help" in argv:
            return "--kiro-inference-only --ignore-user-config --ignore-rules"
        calls.append((argv, env))
        Path(argv[argv.index("--output-last-message") + 1]).write_text(json.dumps(CODEX_CALL))
        return json.dumps({"type": "item.completed", "item": {"type": "agent_message", "text": "decision"}})

    monkeypatch.setattr(p, "_run_cli", fake_run)
    action = await p.make_provider("codex-login").generate(MESSAGES, TOOLS, model="auto", cwd="/workspace")
    assert action.tool == "@crew/read"
    argv, env = calls[0]
    assert argv[argv.index("--sandbox") + 1] == "read-only"
    assert argv[0] == str(executable)
    assert all(arg in argv for arg in ["--kiro-inference-only", "--ignore-user-config", "--ignore-rules", "--ephemeral"])
    assert env["KIRO_CODEX_INFERENCE_ONLY"] == "1"
    assert 'features.hooks=false' in argv and 'features.plugins=false' in argv and 'web_search="disabled"' in argv


def test_codex_prompt_distinguishes_transport_sandbox_without_granting_tools():
    prompt = json.loads(p._login_prompt(MESSAGES, TOOLS, "/workspace", structured=True))
    assert "CLI read-only sandbox isolates this inference process" in prompt["instruction"]
    assert "separate Crew executor's permissions" in prompt["instruction"]
    assert "missing tools and policy or approval denials remain binding" in prompt["instruction"]
    assert prompt["available_tools"] == p._tools(TOOLS)
    assert prompt["working_directory"] == "/workspace"
    assert json.loads(p._login_prompt(MESSAGES, [], "/workspace", structured=True))["available_tools"] == []


@pytest.mark.parametrize("kind", ["command_execution", "file_change", "mcp_tool_call", "web_search", "unknown"])
def test_codex_native_tool_item_is_never_accepted(kind):
    with pytest.raises(p.ProviderError, match="native tool"):
        p._assert_codex_no_native_tools(json.dumps({"type": "item.completed", "item": {"type": kind}}))


def test_codex_nonfatal_warning_is_not_misclassified_as_execution():
    p._assert_codex_no_native_tools(json.dumps({"type": "item.completed", "item": {"type": "error", "message": "nonfatal startup notice"}}))


@pytest.mark.parametrize("route,model,expected", [
    ("codex-login", "auto", ["low", "medium", "high"]),
    ("codex-login", "gpt-6.1-sol", ["low", "medium", "high"]),
    ("openai-api", "gpt-6.2-sol", ["low", "medium", "high"]),
    ("openai-api", "gpt-5-pro", ["high"]),
    ("openai-api", "gpt-4o", []),
    ("openai-api", "gpt-5-chat-latest", []),
    ("claude-login", "auto", ["low", "medium", "high"]),
    ("claude-login", "claude-opus-4-6", ["low", "medium", "high"]),
    ("claude-login", "haiku", []),
    ("anthropic-api", "future-model", ["low", "medium", "high"]),
    ("gemini-api", "future-model", []),
    ("gemini-login", "auto", []),
])
def test_connector_effort_choices_do_not_claim_unknown_model_mappings(route, model, expected):
    assert p.supported_efforts(route, model) == expected


@pytest.mark.asyncio
@pytest.mark.parametrize("effort", ["", "auto", "low", "medium", "high"])
async def test_openai_effort_is_forwarded_or_omitted_exactly(effort):
    requests = []
    def respond(request):
        requests.append(request)
        return httpx.Response(200, json={"output": [{"type": "message", "content": [{"type": "output_text", "text": "Done"}]}]})
    async with httpx.AsyncClient(transport=httpx.MockTransport(respond)) as client:
        provider = p.APIProvider("openai-api", client=client, credentials={"OPENAI_API_KEY": "test"})
        await provider.generate(MESSAGES, [], model="gpt-6.1-sol", cwd="/", effort=effort)
    body = json.loads(requests[0].content)
    assert len(requests) == 1
    if effort in {"", "auto"}:
        assert "reasoning" not in body
    else:
        assert body["reasoning"] == {"effort": effort}


@pytest.mark.asyncio
async def test_anthropic_effort_uses_authoritative_capabilities_and_caches_metadata():
    requests = []
    metadata = {"capabilities": {"effort": {"supported": True, "low": {"supported": True}, "medium": {"supported": False}, "high": {"supported": True}}}}
    def respond(request):
        requests.append(request)
        if request.method == "GET":
            return httpx.Response(200, json=metadata)
        return httpx.Response(200, json={"content": [{"type": "text", "text": "Done"}]})
    async with httpx.AsyncClient(transport=httpx.MockTransport(respond)) as client:
        provider = p.APIProvider("anthropic-api", client=client, credentials={"ANTHROPIC_API_KEY": "test"})
        for _ in range(2):
            await provider.generate(MESSAGES, [], model="future-model-id", cwd="/", effort="high")
    assert [request.method for request in requests] == ["GET", "POST", "POST"]
    assert requests[0].url.path == "/v1/models/future-model-id"
    assert all(json.loads(request.content)["output_config"] == {"effort": "high"} for request in requests[1:])
    assert p.supported_efforts("anthropic-api", "future-model-id", metadata=metadata) == ["low", "high"]


@pytest.mark.asyncio
@pytest.mark.parametrize("metadata", [{}, {"capabilities": {"effort": {"supported": False}}},
    {"capabilities": {"effort": {"supported": True, "high": {"supported": False}}}}])
async def test_anthropic_unsupported_effort_refuses_before_inference(metadata):
    requests = []
    def respond(request):
        requests.append(request)
        return httpx.Response(200, json=metadata)
    async with httpx.AsyncClient(transport=httpx.MockTransport(respond)) as client:
        provider = p.APIProvider("anthropic-api", client=client, credentials={"ANTHROPIC_API_KEY": "test"})
        with pytest.raises(p.ProviderError, match="no inference request"):
            await provider.generate(MESSAGES, [], model="any-model", cwd="/", effort="high")
    assert [request.method for request in requests] == ["GET"]


@pytest.mark.asyncio
@pytest.mark.parametrize("effort", ["", "auto"])
async def test_anthropic_default_effort_does_not_query_or_add_capabilities(effort):
    requests = []
    def respond(request):
        requests.append(request)
        return httpx.Response(200, json={"content": [{"type": "text", "text": "Done"}]})
    async with httpx.AsyncClient(transport=httpx.MockTransport(respond)) as client:
        provider = p.APIProvider("anthropic-api", client=client, credentials={"ANTHROPIC_API_KEY": "test"})
        await provider.generate(MESSAGES, [], model="any-model", cwd="/", effort=effort)
    assert [request.method for request in requests] == ["POST"]
    assert "output_config" not in json.loads(requests[0].content)


@pytest.mark.asyncio
async def test_anthropic_capability_lookup_failure_does_not_send_inference_or_expose_key():
    requests = []
    def respond(request):
        requests.append(request)
        return httpx.Response(401, text="private-secret")
    async with httpx.AsyncClient(transport=httpx.MockTransport(respond)) as client:
        provider = p.APIProvider("anthropic-api", client=client, credentials={"ANTHROPIC_API_KEY": "test"})
        with pytest.raises(p.ProviderError) as error:
            await provider.generate(MESSAGES, [], model="any-model", cwd="/", effort="high")
    assert "HTTP 401" in str(error.value) and "private-secret" not in str(error.value)
    assert [request.method for request in requests] == ["GET"]


@pytest.mark.asyncio
@pytest.mark.parametrize("route,model", [("gemini-login", "auto"), ("gemini-api", "some-model"), ("openai-api", "gpt-4o")])
async def test_unmapped_effort_is_rejected_before_transport_work(route, model, monkeypatch):
    async def no_cli(*args, **kwargs):
        raise AssertionError("No transport should run")
    monkeypatch.setattr(p, "_run_cli", no_cli)
    with pytest.raises(p.ProviderError, match="not silently ignored"):
        await p.make_provider(route).generate(MESSAGES, [], model=model, cwd="/", effort="high")


@pytest.mark.asyncio
@pytest.mark.parametrize("route", ["codex-login", "claude-login"])
async def test_login_effort_reaches_actual_cli_argument(route, monkeypatch, tmp_path):
    executable = tmp_path / "verified"
    executable.touch()
    monkeypatch.setenv("KIRO_CODEX_INFERENCE_BIN", str(executable))
    monkeypatch.setattr(p.shutil, "which", lambda binary: "/trusted/" + binary)
    requests = []
    async def fake_run(argv, *, prompt="", env, cwd):
        if "--help" in argv:
            return "--kiro-inference-only --safe-mode --tools --strict-mcp-config --json-schema --no-session-persistence --effort"
        requests.append(argv)
        if route == "codex-login":
            Path(argv[argv.index("--output-last-message") + 1]).write_text(json.dumps(CODEX_TEXT))
            return json.dumps({"type": "item.completed", "item": {"type": "agent_message"}})
        return json.dumps({"structured_output": LOGIN_TEXT})
    monkeypatch.setattr(p, "_run_cli", fake_run)
    await p.make_provider(route).generate(MESSAGES, [], model="auto", cwd="/", effort="high")
    if route == "codex-login":
        assert 'model_reasoning_effort="high"' in requests[0]
    else:
        assert requests[0][requests[0].index("--effort") + 1] == "high"


@pytest.mark.asyncio
async def test_claude_old_cli_cannot_silently_drop_requested_effort(monkeypatch):
    monkeypatch.setattr(p.shutil, "which", lambda binary: "/trusted/" + binary)
    async def fake_run(*args, **kwargs):
        return "--safe-mode --tools --strict-mcp-config --json-schema --no-session-persistence"
    monkeypatch.setattr(p, "_run_cli", fake_run)
    with pytest.raises(p.ProviderError, match="cannot apply"):
        await p.make_provider("claude-login").generate(MESSAGES, [], model="auto", cwd="/", effort="high")


@pytest.mark.parametrize("effort", ["max", "xhigh", "invalid", None, 1, [], {}])
def test_unrecognized_common_effort_value_is_explicitly_refused(effort):
    with pytest.raises(p.ProviderError, match="Choose auto"):
        p._effort(effort)


def test_factory_refuses_unknown_route():
    with pytest.raises(p.ProviderError, match="Unknown"):
        p.make_provider("unknown")
