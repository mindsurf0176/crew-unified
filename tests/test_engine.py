import json
from pathlib import Path
import shlex
import sys

import pytest
from jsonschema import ValidationError

from kiro_unified.engine import Engine
from kiro_unified.policy import AgentSpec, PolicyError
from kiro_unified.providers import Action, Provider


class QueueProvider(Provider):
    def __init__(self, actions, label="one"):
        self.actions = list(actions)
        self.label = label
        self.requests = []

    async def generate(self, messages, tools, *, model, cwd):
        self.requests.append({"messages": messages, "tools": tools, "model": model, "cwd": cwd})
        if not self.actions:
            raise AssertionError("Unexpected inference call")
        return self.actions.pop(0)


def agent(**kwargs):
    values = {"name": "test", "tools": ["fs_read", "fs_write", "glob", "grep", "execute_bash", "code"]}
    values.update(kwargs)
    return AgentSpec(**values)


def make_engine(tmp_path, provider=None, spec=None, approved=True, read_only=False):
    approvals = []
    events = []

    async def approve(tool, arguments, call_id):
        approvals.append((tool.policy_name, arguments, call_id))
        return approved

    async def emit(event):
        events.append(event)

    runtime = Engine(spec or agent(), str(tmp_path), "test-model", provider or QueueProvider([]), approve, emit, read_only=read_only)
    return runtime, approvals, events


@pytest.mark.asyncio
@pytest.mark.parametrize("read_only", [False, True])
async def test_executor_mode_description_matches_actual_offered_permissions(tmp_path, read_only):
    provider = QueueProvider([Action(text="Done")])
    runtime, approvals, _ = make_engine(tmp_path, provider=provider, read_only=read_only)
    await runtime.start([])
    try:
        assert await runtime.turn("Describe the workspace using only available tools") == "Done"
        request, = provider.requests
        instruction = request["messages"][0]["content"]
        mode = "read-only" if read_only else "Kiro settings"
        assert "Crew executor mode: " + mode + "." in instruction
        assert "The inference provider sandbox does not set this executor mode." in instruction
        offered = {tool["name"] for tool in request["tools"]}
        assert ("fs_write" in offered) is (not read_only)
        assert ("execute_bash" in offered) is (not read_only)
        assert approvals == []
        if read_only:
            with pytest.raises(PolicyError):
                await runtime.execute("fs_write", {"path": "blocked.txt", "content": "NO"})
            assert not (tmp_path / "blocked.txt").exists()
    finally:
        await runtime.close()


@pytest.mark.asyncio
async def test_distinct_providers_share_steering_hooks_and_policy(tmp_path):
    seen = []
    for label in ("provider-one", "provider-two"):
        work = tmp_path / label
        work.mkdir()
        (work / "rules.md").write_text("SHARED-KIRO-STEERING")
        provider = QueueProvider([
            Action(tool="fs_write", arguments={"path": "result.txt", "content": "SAME-RESULT"}),
            Action(tool="fs_read", arguments={"path": "result.txt"}),
            Action(text="complete"),
        ], label)
        spec = agent(prompt="SHARED-AGENT", resources=["file://rules.md"],
                     tools_settings={"fs_write": {"fallbackAction": "deny", "allowedPaths": ["result.txt"]}},
                     hooks={"preToolUse": [{"matcher": "fs_write", "command": "printf HOOK >> hook-trace.txt"}]})
        runtime, approvals, _ = make_engine(work, provider, spec)
        await runtime.start([])
        try:
            assert await runtime.turn("Perform the task") == "complete"
            assert (work / "result.txt").read_text() == "SAME-RESULT"
            assert (work / "hook-trace.txt").read_text() == "HOOK"
            assert [call[0] for call in approvals] == ["fs_write", "fs_read"]
            for request in provider.requests:
                assert "SHARED-AGENT" in request["messages"][0]["content"]
                assert "SHARED-KIRO-STEERING" in request["messages"][0]["content"]
            seen.append([(x["name"], x["inputSchema"]) for x in provider.requests[0]["tools"]])
        finally:
            await runtime.close()
    assert seen[0] == seen[1]


@pytest.mark.asyncio
async def test_denied_approval_leaves_existing_file_unchanged(tmp_path):
    target = tmp_path / "target.txt"
    target.write_text("BEFORE")
    runtime, approvals, events = make_engine(tmp_path, approved=False)
    await runtime.start([])
    with pytest.raises(PermissionError, match="rejected"):
        await runtime.execute("fs_write", {"path": "target.txt", "content": "AFTER"})
    assert len(approvals) == 1
    assert target.read_text() == "BEFORE"
    assert events[-1]["status"] == "failed"


@pytest.mark.asyncio
async def test_pre_hook_denial_runs_before_approval_and_execution(tmp_path):
    runtime, approvals, _ = make_engine(tmp_path, spec=agent(hooks={"preToolUse": [{"matcher": "fs_write", "command": "exit 2"}]}))
    await runtime.start([])
    with pytest.raises(PolicyError, match="exited 2"):
        await runtime.execute("fs_write", {"path": "target.txt", "content": "AFTER"})
    assert not approvals
    assert not (tmp_path / "target.txt").exists()


@pytest.mark.asyncio
async def test_side_write_is_rejected_before_approval_callback(tmp_path):
    provider = QueueProvider([Action(tool="fs_write", arguments={"path": "target.txt", "content": "NO"}), Action(text="stopped")])
    runtime, approvals, _ = make_engine(tmp_path, provider=provider, read_only=True)
    await runtime.start([])
    assert await runtime.turn("Try a write") == "stopped"
    assert not approvals
    assert not (tmp_path / "target.txt").exists()
    assert all(item["name"] not in {"fs_write", "execute_bash"} for item in provider.requests[0]["tools"])
    assert "code" in {item["name"] for item in provider.requests[0]["tools"]}
    assert "KIRO_REJECTED" in provider.requests[1]["messages"][-1]["content"]


@pytest.mark.asyncio
async def test_shell_children_do_not_inherit_provider_credentials(tmp_path, monkeypatch):
    monkeypatch.setenv("GEMINI_API_KEY", "SYNTHETIC-NEVER-LEAK")
    monkeypatch.setenv("OPENAI_API_KEY", "SYNTHETIC-OTHER-SECRET")
    code = "import os; print('GEMINI_API_KEY' in os.environ, 'OPENAI_API_KEY' in os.environ)"
    arguments = {"command": shlex.join([sys.executable, "-I", "-c", code])}
    runtime, _, _ = make_engine(tmp_path)
    await runtime.start([])
    result = await runtime.execute("execute_bash", arguments)
    assert "False False" in result
    assert "SYNTHETIC" not in result


@pytest.mark.asyncio
async def test_searches_do_not_leak_denied_or_credential_files(tmp_path):
    (tmp_path / "public.txt").write_text("NEEDLE public")
    (tmp_path / "private.txt").write_text("NEEDLE PRIVATE-SECRET")
    (tmp_path / ".env").write_text("NEEDLE ENV-SECRET")
    (tmp_path / "indirect.txt").symlink_to(tmp_path / "private.txt")
    runtime, _, _ = make_engine(tmp_path, spec=agent(tools_settings={"fs_read": {"deniedPaths": ["private.txt"]}}))
    await runtime.start([])
    result = await runtime.execute("grep", {"pattern": "NEEDLE"})
    assert "public" in result
    assert "PRIVATE-SECRET" not in result and "ENV-SECRET" not in result
    result = await runtime.execute("glob", {"pattern": "*"})
    assert "public.txt" in result
    assert "private.txt" not in result and "indirect.txt" not in result and ".env" not in result


class FakeMcp:
    instances = []

    def __init__(self, entry, cwd):
        self.entry = entry
        self.calls = []
        self.closed = False
        self.instances.append(self)

    async def start(self):
        return None

    async def tools(self):
        return [{"name": "read", "annotations": {"readOnlyHint": True}, "inputSchema": {"type": "object", "properties": {}, "additionalProperties": False}},
                {"name": "write", "inputSchema": {"type": "object", "properties": {}, "additionalProperties": False}}]

    async def request(self, method, arguments):
        self.calls.append((method, arguments))
        return {"content": [{"type": "text", "text": "MCP-RESULT"}]}

    async def close(self):
        self.closed = True


@pytest.mark.asyncio
async def test_mcp_disabled_tools_are_not_offered_or_executed(tmp_path, monkeypatch):
    monkeypatch.setattr("kiro_unified.engine.McpClient", FakeMcp)
    spec = agent(tools=["@docs"], mcp_servers={"docs": {"disabledTools": ["write"]}})
    runtime, approvals, _ = make_engine(tmp_path, spec=spec)
    await runtime.start([{"name": "docs", "command": "unused-test-command"}])
    offered = {tool.remote_name for tool in runtime.tools.values()}
    assert offered == {"read"}
    read_tool = next(iter(runtime.tools))
    assert "MCP-RESULT" in await runtime.execute(read_tool, {})
    assert len(approvals) == 1
    await runtime.close()


@pytest.mark.asyncio
async def test_native_read_alias_is_offered_consistently(tmp_path):
    runtime, _, _ = make_engine(tmp_path, spec=agent(tools=["read"]))
    await runtime.start([])
    assert set(runtime.tools) >= {"fs_read", "glob", "grep"}
    assert "code" in runtime.tools
    assert "execute_bash" not in runtime.tools


@pytest.mark.asyncio
async def test_restrictive_shell_policy_cannot_be_bypassed_by_code_tool(tmp_path):
    # An ungranted source-search tool cannot be used as an alternate executor.
    runtime, approvals, _ = make_engine(tmp_path, spec=agent(tools=["execute_bash"], tools_settings={"shell": {"denyByDefault": True, "allowedCommands": ["printf OK"]}}))
    await runtime.start([])
    with pytest.raises(PolicyError, match="not available"):
        await runtime.execute("code", {"code": "open('bypass.txt', 'w').write('NO')"})
    with pytest.raises(PolicyError):
        await runtime.execute("execute_bash", {"command": "printf OK; touch bypass.txt"})
    assert not approvals and not (tmp_path / "bypass.txt").exists()


@pytest.mark.asyncio
async def test_code_is_source_search_and_cannot_execute_python(tmp_path):
    (tmp_path / "source.py").write_text("def example_function():\n    return 42\n")
    (tmp_path / ".env").write_text("EXAMPLE-SECRET=example_function\n")
    runtime, approvals, _ = make_engine(tmp_path, spec=agent(tools=["read"]))
    await runtime.start([])
    found = await runtime.execute("code", {"query": "example_function", "path": "."})
    assert "def example_function" in found
    assert "EXAMPLE-SECRET" not in found
    with pytest.raises(ValidationError):
        await runtime.execute("code", {"code": "open('bypass.txt', 'w').write('NO')"})
    with pytest.raises(ValidationError):
        await runtime.execute("code", {"query": "example_function", "code": "open('bypass.txt', 'w').write('NO')"})
    assert not (tmp_path / "bypass.txt").exists()
    assert len(approvals) == 1


@pytest.mark.asyncio
async def test_mcp_catalog_startup_failure_names_server_without_raw_error(tmp_path, monkeypatch):
    import kiro_unified.engine as engine_module
    from kiro_unified.rpc import RpcError
    closed = []
    class BrokenCatalog:
        def __init__(self, entry, cwd):pass
        async def start(self):pass
        async def tools(self):raise RpcError('Internal error PRIVATE-SERVER-DETAIL')
        async def close(self):closed.append(True)
    monkeypatch.setattr(engine_module, 'McpClient', BrokenCatalog)
    runtime, _, _ = make_engine(tmp_path, spec=agent(tools=['@fixture']))
    with pytest.raises(RpcError, match='MCP fixture: tool discovery failed') as error:
        await runtime.start([{'name':'fixture','command':'unused'}])
    assert 'PRIVATE-SERVER-DETAIL' not in str(error.value)
    assert closed
