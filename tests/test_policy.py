import json
import asyncio
import os
from pathlib import Path
import shlex
import sys
import types

import pytest

from kiro_unified.processes import shell_argv
from kiro_unified.sandbox import tool_env as actual_tool_env
from kiro_unified.policy import AgentSpec, Policy, PolicyError, load_spec, spec_from_dict


def spec(**kwargs):
    values = dict(name="test", tools=["fs_read", "fs_write", "execute_bash", "glob", "grep", "web_fetch"])
    values.update(kwargs)
    return AgentSpec(**values)


def write_agent(root: Path, name: str, value: dict):
    directory = root / ".kiro/agents"
    directory.mkdir(parents=True, exist_ok=True)
    path = directory / f"{name}.json"
    path.write_text(json.dumps(value))
    return path


def test_project_nearest_spec_wins_over_user_level(tmp_path):
    home, project = tmp_path / "home", tmp_path / "project"
    write_agent(home, "writer", {"name": "writer", "prompt": "USER", "tools": ["fs_read"]})
    write_agent(project, "writer", {"name": "writer", "prompt": "PROJECT", "tools": ["fs_read"]})
    child = project / "sub/folder"
    child.mkdir(parents=True)
    assert load_spec("writer", str(child), home=str(home)).prompt == "PROJECT"


def test_json_and_markdown_forms_resolve_equivalently(tmp_path):
    directory = tmp_path / ".kiro/agents"
    directory.mkdir(parents=True)
    value = {"name": "writer", "prompt": "Write carefully", "tools": ["fs_read"],
             "toolsSettings": {"fs_read": {"deniedPaths": ["secret.txt"]}}}
    path = directory / "writer.json"
    path.write_text(json.dumps(value))
    a = load_spec("writer", str(tmp_path), home=str(tmp_path))
    (directory / "writer.md").write_text('---\nname: writer\ntools: [fs_read]\ntoolsSettings:\n  fs_read:\n    deniedPaths: [secret.txt]\n---\nWrite carefully\n')
    # Native Kiro also chooses the JSON twin when both are present.
    assert load_spec("writer", str(tmp_path), home=str(tmp_path)).source_path.endswith(".json")
    path.unlink()
    b = load_spec("writer", str(tmp_path), home=str(tmp_path))
    assert (a.name, a.prompt, a.tools, a.tools_settings) == (b.name, b.prompt, b.tools, b.tools_settings)


def test_markdown_body_wins_and_unsafe_yaml_is_refused(tmp_path):
    directory = tmp_path / ".kiro/agents"
    directory.mkdir(parents=True)
    path = directory / "writer.md"
    path.write_text('---\nprompt: old\ntools: [fs_read]\n---\nNew body\n')
    assert load_spec("writer", str(tmp_path), home=str(tmp_path)).prompt == "New body"
    path.write_text('---\ntools: &items [fs_read]\nresources: *items\n---\nBody\n')
    with pytest.raises(PolicyError, match="aliases"):
        load_spec("writer", str(tmp_path), home=str(tmp_path))
    path.write_text('---\nname: !!python/object/apply:os.system [echo unsafe]\n---\nBody\n')
    with pytest.raises(PolicyError):
        load_spec("writer", str(tmp_path), home=str(tmp_path))


@pytest.mark.parametrize("name", ["../secret", "nested/agent", "..", "a\\b", "a\x00b"])
def test_agent_names_cannot_escape_lookup(tmp_path, name):
    with pytest.raises(PolicyError, match="Invalid agent"):
        load_spec(name, str(tmp_path))


def test_missing_named_spec_does_not_silently_use_default(tmp_path):
    with pytest.raises(PolicyError, match="not found"):
        load_spec("absent", str(tmp_path), home=str(tmp_path))


def test_host_projected_spec_does_not_read_a_local_shadow(tmp_path):
    write_agent(tmp_path, "host-agent", {"tools": ["*"], "prompt": "LOCAL-SHADOW"})
    resolved = spec_from_dict({"tools": ["fs_read"], "prompt": "TRUSTED-HOST"}, name="host-agent", cwd=str(tmp_path))
    assert resolved.prompt == "TRUSTED-HOST"
    assert resolved.tools == ["fs_read"]
    assert resolved.source_path == ""


def test_kiro_hook_documents_are_translated_without_losing_enabled_guards(tmp_path):
    resolved = spec_from_dict({"hooks": [
        {"trigger": "PreToolUse", "action": {"type": "command", "command": "exit 2"}, "matcher": "fs_write", "timeout": 3},
        {"trigger": "Manual", "enabled": False, "action": {"type": "agent", "prompt": "ignored because disabled"}},
    ]}, name="guard", cwd=str(tmp_path))
    assert resolved.hooks == {"preToolUse": [{"command": "exit 2", "matcher": "fs_write", "timeout_ms": 3000}]}
    confirmed = spec_from_dict({"hooks": [{"trigger": "PreToolUse", "confirm": True, "action": {"type": "command", "command": "true"}}]}, name="guard", cwd=str(tmp_path))
    assert Policy(confirmed, str(tmp_path)).hooks['preToolUse'][0]['confirm'] is True


@pytest.mark.asyncio
async def test_actual_side_hook_os_sandbox_blocks_write(tmp_path):
    from kiro_unified import sandbox
    import platform
    if platform.system() != "Darwin":
        pytest.skip("macOS read-only hook integration")
    target = tmp_path / "should-not-exist.txt"
    p = Policy(spec(hooks={"preToolUse": [{"command": "printf BAD > " + shlex.quote(str(target))}]}), str(tmp_path), read_only=True)
    with pytest.raises(PolicyError, match="exited"):
        await p.run_hook("preToolUse", "fs_read", {"path": "notes.txt"})
    assert not target.exists()


@pytest.mark.parametrize("field", ["managedToolPolicy", "toolAliases"])
def test_unprojected_restrictive_fields_fail_closed(tmp_path, field):
    write_agent(tmp_path, "strict", {"tools": ["fs_read"], field: {"deny": "something"}})
    with pytest.raises(PolicyError, match="projection|projected|ambiguous"):
        load_spec("strict", str(tmp_path), home=str(tmp_path))


def test_mcp_permission_allow_is_retained_without_widening_tool_grants(tmp_path):
    value = {"name": "conductor", "tools": ["@kirocrew-core"],
             "permissions": {"rules": [{"capability": "mcp", "effect": "allow", "match": ["kirocrew-core/skill_search"]}]}}
    resolved = spec_from_dict(value, name="conductor", cwd=str(tmp_path))
    p = Policy(resolved, str(tmp_path))
    assert resolved.permissions == value["permissions"]
    assert p.permission_effect("@kirocrew-core/skill_search", {}) == "allow"
    p.check("@kirocrew-core/skill_search", {})
    assert p.permission_effect("@kirocrew-core/session_list", {}) == "ask"
    p.check("@kirocrew-core/session_list", {})
    broad = Policy(spec(tools=["fs_read"], permissions={"rules": [{"capability": "all", "effect": "allow"}]}), str(tmp_path))
    with pytest.raises(PolicyError, match="not allowed"):
        broad.check("fs_write", {"path": "no.txt", "content": "NO"})


def test_mcp_permission_deny_wins_and_hides_tool_even_beside_wide_allow(tmp_path):
    p = Policy(spec(tools=["@docs"], permissions={"rules": [
        {"capability": "mcp", "effect": "allow", "match": ["docs/*"]},
        {"capability": "mcp", "effect": "deny", "match": ["docs/write*"]},
        {"capability": "mcp", "effect": "ask", "match": ["docs/lookup"]},
    ]}), str(tmp_path))
    assert p.allows_tool("@docs/lookup")
    assert p.permission_effect("@docs/lookup", {}) == "ask"
    assert not p.allows_tool("@docs/write_page")
    with pytest.raises(PolicyError, match="permissions.rules"):
        p.check("@docs/write_page", {})


def test_permission_exclude_and_native_path_denies_are_enforced(tmp_path):
    p = Policy(spec(tools=["@docs", "fs_read", "fs_write"], permissions={"rules": [
        {"capability": "mcp", "effect": "deny", "match": ["docs/*"], "exclude": ["docs/read"]},
        {"capability": "filesystem", "effect": "deny", "match": ["private/**"]},
    ]}), str(tmp_path))
    p.check("@docs/read", {})
    with pytest.raises(PolicyError, match="permissions.rules"):
        p.check("@docs/write", {})
    p.check("fs_read", {"path": "public.txt"})
    for tool in ("fs_read", "fs_write"):
        with pytest.raises(PolicyError, match="permissions.rules"):
            p.check(tool, {"path": "private/secret.txt", "content": "NO"})
    assert not p.visible_path("private/secret.txt")
    all_files = Policy(spec(permissions={"rules": [{"capability": "fs_read", "effect": "deny", "match": ["*"]}]}), str(tmp_path))
    assert not all_files.allows_tool("fs_read")
    with pytest.raises(PolicyError, match="permissions.rules"):
        all_files.check_read_path(str(tmp_path.parent / "outside.txt"))


def test_shell_permission_deny_cannot_be_hidden_inside_a_compound(tmp_path):
    p = Policy(spec(permissions={"rules": [{"capability": "shell", "effect": "deny", "match": ["rm *"]}]}), str(tmp_path))
    p.check("execute_bash", {"command": "printf OK"})
    with pytest.raises(PolicyError, match="permissions.rules"):
        p.check("execute_bash", {"command": "rm private.txt"})
    with pytest.raises(PolicyError, match="Compound"):
        p.check("execute_bash", {"command": "printf OK; rm private.txt"})


@pytest.mark.parametrize("permissions", [
    {"rules": [], "defaultMode": "allow"},
    {"rules": [], "policies": ["dev-shell"]},
    {"rules": [{"capability": "unknown", "effect": "deny"}]},
    {"rules": [{"capability": "mcp", "effect": "deny", "unreadNarrowing": True}]},
    {"rules": [{"capability": "mcp", "effect": "maybe"}]},
    {"rules": [{"capability": "mcp", "effect": "deny", "match": ["docs/{read,write}"]}]},
])
def test_unknown_permission_restrictions_fail_explicitly(tmp_path, permissions):
    with pytest.raises(PolicyError, match="permission|Permission"):
        spec_from_dict({"permissions": permissions}, name="guard", cwd=str(tmp_path))


def test_builtin_and_mcp_allowlists_and_exclusions(tmp_path):
    p = Policy(spec(tools=["read", "@docs/lookup", "@files"], excluded_tools=["@files/delete"]), str(tmp_path))
    p.check("fs_read", {"path": "notes.txt"})
    p.check("grep", {"path": ".", "pattern": "something"})
    p.check("@docs/lookup", {})
    p.check("@files/list", {})
    for tool in ("execute_bash", "@docs/write", "@files/delete", "unknown"):
        with pytest.raises(PolicyError):
            p.check(tool, {})


def test_disabled_mcp_tool_does_not_remove_other_server_tools(tmp_path):
    p = Policy(spec(tools=["@docs"], mcp_servers={"docs": {"disabledTools": ["write*"]}}), str(tmp_path))
    p.check("@docs/read", {})
    with pytest.raises(PolicyError, match="disabled"):
        p.check("@docs/write_page", {})


def test_shell_allows_exact_and_regex_and_denies_compounds(tmp_path):
    p = Policy(spec(tools_settings={"shell": {"denyByDefault": True, "allowedCommands": ["git status", "npm run .*"], "deniedCommands": ["npm run release"]}}), str(tmp_path))
    p.check("execute_bash", {"command": "git status"})
    p.check("execute_bash", {"command": "npm run test"})
    for command in ("npm run release", "git status; touch bad", "npm run test && touch bad", "npm run $(touch bad)", "npm run test > bad", "npm run `touch bad`", "npm run (test)", "echo no"):
        with pytest.raises(PolicyError):
            p.check("execute_bash", {"command": command})


def test_denied_command_quote_obfuscation_is_not_an_escape(tmp_path):
    p = Policy(spec(tools_settings={"execute_bash": {"deniedCommands": ["rm .*?"]}}), str(tmp_path))
    with pytest.raises(PolicyError, match="denied"):
        p.check("execute_bash", {"command": "r'm' -rf notes"})


def test_unsupported_shell_or_tool_settings_are_explicit_errors(tmp_path):
    with pytest.raises(PolicyError, match="Unsupported tool policy"):
        Policy(spec(tools_settings={"fs_write": {"newRestriction": True}}), str(tmp_path))
    with pytest.raises(PolicyError, match="command pattern"):
        Policy(spec(tools_settings={"shell": {"allowedCommands": ["(?=danger)anything"]}}), str(tmp_path))


def test_write_allowlist_checks_lexical_and_resolved_symlinks(tmp_path):
    allowed = tmp_path / "allowed"
    forbidden = tmp_path / "forbidden"
    allowed.mkdir()
    forbidden.mkdir()
    (allowed / "escape").symlink_to(forbidden, target_is_directory=True)
    p = Policy(spec(tools_settings={"write": {"fallbackAction": "deny", "allowedPaths": ["allowed/**"]}}), str(tmp_path))
    p.check("fs_write", {"path": "allowed/new.txt", "content": "OK"})
    with pytest.raises(PolicyError, match="allowedPaths"):
        p.check("fs_write", {"path": "allowed/escape/outside.txt", "content": "NO"})
    with pytest.raises(PolicyError, match="allowedPaths"):
        p.check("fs_write", {"path": "allowed/../outside.txt", "content": "NO"})


def test_interactive_write_fallback_does_not_turn_autoapproval_paths_into_a_deny(tmp_path):
    interactive = Policy(spec(tools_settings={"fs_write": {"fallbackAction": "interactive", "allowedPaths": ["allowed/**"]}}), str(tmp_path))
    # Paths outside the auto-allow list remain eligible for the engine's Crew
    # approval callback. The policy does not execute or auto-approve the write.
    interactive.check("fs_write", {"path": "outside.txt", "content": "WAIT-FOR-APPROVAL"})
    deny = Policy(spec(tools_settings={"fs_write": {"fallbackAction": "deny", "allowedPaths": ["allowed/**"]}}), str(tmp_path))
    with pytest.raises(PolicyError, match="allowedPaths"):
        deny.check("fs_write", {"path": "outside.txt", "content": "NO"})


def test_denied_paths_cannot_be_read_through_symlink(tmp_path):
    hidden = tmp_path / "private"
    hidden.mkdir()
    (tmp_path / "shortcut").symlink_to(hidden, target_is_directory=True)
    p = Policy(spec(tools_settings={"fs_read": {"deniedPaths": ["private"]}}), str(tmp_path))
    with pytest.raises(PolicyError, match="denied"):
        p.check("fs_read", {"path": "shortcut/notes.txt"})
    assert not p.visible_path("shortcut/notes.txt")


@pytest.mark.parametrize("tool", ["fs_read", "fs_write", "glob", "grep"])
def test_existing_opencodex_profile_is_unavailable_to_file_tools(tmp_path, tool):
    home = tmp_path / "home"
    policy = Policy(spec(home_path=str(home)), str(tmp_path))
    for name in (".opencodex", ".OPENCODEX/accounts/store.json", ".opencodex/config.json"):
        with pytest.raises(PolicyError, match="Credential"):
            policy.check(tool, {"path": str(home / name), "content": "never-written"})
    assert not policy.visible_path(str(home / ".opencodex/accounts/store.json"))
    policy.check("fs_read", {"path": str(tmp_path / "project/opencodex-notes.md")})


@pytest.mark.parametrize("command", [
    'cat ~/.opencodex/accounts/store.json',
    'cat "$HOME/.opencodex/accounts/store.json"',
    'cat "${HOME}"/".opencodex"/accounts/store.json',
    'cat ~/.OPENCODEX/config.json',
])
def test_existing_opencodex_profile_shell_spellings_are_denied(tmp_path, command):
    policy = Policy(spec(home_path=str(tmp_path / "home")), str(tmp_path))
    with pytest.raises(PolicyError, match="protected credential"):
        policy.check("execute_bash", {"command": command})


def test_linked_opencodex_profile_and_resource_are_denied_without_reading(tmp_path):
    home, external = tmp_path / "home", tmp_path / "external-profile"
    home.mkdir()
    external.mkdir()
    (external / "account.json").write_text("SYNTHETIC-NEVER-INJECT")
    (home / ".opencodex").symlink_to(external, target_is_directory=True)
    (tmp_path / "shortcut").symlink_to(external, target_is_directory=True)
    policy = Policy(spec(home_path=str(home)), str(tmp_path))
    for target in (external / "account.json", tmp_path / "shortcut/account.json"):
        with pytest.raises(PolicyError, match="Credential"):
            policy.check("fs_read", {"path": str(target)})
        with pytest.raises(PolicyError, match="protected credential"):
            policy.check("execute_bash", {"command": "cat " + shlex.quote(str(target))})
    resource_policy = Policy(spec(home_path=str(home), resources=["file://" + str(external / "account.json")]), str(tmp_path))
    with pytest.raises(PolicyError, match="protected"):
        resource_policy.resources_text()


def test_credentials_are_never_available_and_runtime_cannot_self_modify(tmp_path):
    home = tmp_path / "home"
    p = Policy(spec(home_path=str(home)), str(tmp_path))
    for path in (home / ".aws/credentials", home / ".AWS/credentials", home / ".codex/auth.json", tmp_path / ".env", tmp_path / ".ENV", tmp_path / ".env.production", home / ".kiro/crew/session_token_test.sig", home / ".kiro/crew/.vault/keys"):
        with pytest.raises(PolicyError, match="Credential"):
            p.check("fs_read", {"path": str(path)})
    with pytest.raises(PolicyError, match="runtime"):
        p.check("fs_write", {"path": __import__("kiro_unified.policy", fromlist=["x"]).__file__, "content": "bad"})


def test_web_regex_blocks_full_url_and_subagent_names_are_limited(tmp_path):
    p = Policy(spec(tools=["web_fetch", "use_subagent"], tools_settings={"web_fetch": {"blocked": [r"example\.com/private"]}, "subagent": {"availableAgents": ["reader-*"]}}), str(tmp_path))
    p.check("web_fetch", {"url": "https://example.com/public"})
    with pytest.raises(PolicyError, match="blocked"):
        p.check("web_fetch", {"url": "https://example.com/private?x=1&y=2"})
    p.check("use_subagent", {"agent": "reader-one"})
    with pytest.raises(PolicyError, match="availableAgents"):
        p.check("use_subagent", {"agent": "writer"})


def test_resources_include_only_explicit_declarations(tmp_path):
    (tmp_path / "rules").mkdir()
    (tmp_path / "rules/a.md").write_text("RULE-A")
    (tmp_path / "unrequested.md").write_text("DO-NOT-INJECT")
    p = Policy(spec(prompt="BASE", resources=["file://rules/**/*.md"]), str(tmp_path))
    text = p.resources_text()
    assert "BASE" in text and "RULE-A" in text and "DO-NOT-INJECT" not in text
    with pytest.raises(PolicyError, match="does not exist"):
        Policy(spec(resources=["file://absent.md"]), str(tmp_path)).resources_text()


def test_resource_cannot_follow_symlink_to_credentials(tmp_path):
    home = tmp_path / "home"
    (home / ".aws").mkdir(parents=True)
    (home / ".aws/credentials").write_text("NEVER-INJECT")
    (tmp_path / "rule.md").symlink_to(home / ".aws/credentials")
    with pytest.raises(PolicyError, match="protected"):
        Policy(spec(home_path=str(home), resources=["file://rule.md"]), str(tmp_path)).resources_text()


def test_side_chat_refuses_shell_writes_and_unknown_mcp_even_if_allowlisted(tmp_path):
    p = Policy(spec(tools=["*", "@docs"]), str(tmp_path), read_only=True)
    p.check("fs_read", {"path": "notes.txt"})
    for tool, args in [("execute_bash", {"command": "cat notes.txt"}), ("fs_write", {"path": "notes.txt", "content": "NO"}), ("@docs/lookup", {})]:
        with pytest.raises(PolicyError, match="read-only"):
            p.check(tool, args)


def test_side_mcp_read_grants_only_come_from_mounted_tool_metadata(tmp_path):
    p = Policy(spec(tools=["@docs"]), str(tmp_path), read_only=True)
    with pytest.raises(PolicyError, match="read-only"):
        p.check("@docs/lookup", {"read_only": True})
    p.register_mcp_tool("@docs/lookup", read_only=True)
    p.check("@docs/lookup", {})
    p.register_mcp_tool("@docs/write", read_only=False)
    with pytest.raises(PolicyError, match="read-only"):
        p.check("@docs/write", {})
    p.register_mcp_tool("@docs/lookup", read_only=False)
    with pytest.raises(PolicyError, match="read-only"):
        p.check("@docs/lookup", {})


@pytest.fixture
def fake_sandbox(monkeypatch):
    module = types.ModuleType("kiro_unified.sandbox")
    module.tool_env = actual_tool_env
    module.read_only_argv = lambda argv: argv
    monkeypatch.setitem(sys.modules, "kiro_unified.sandbox", module)
    return module


@pytest.mark.asyncio
async def test_nonzero_pre_hook_blocks_before_tool_side_effect(tmp_path, fake_sandbox):
    target = tmp_path / "target.txt"
    p = Policy(spec(hooks={"preToolUse": [{"command": "exit 2", "matcher": "fs_write"}]}), str(tmp_path))
    with pytest.raises(PolicyError, match="exited 2"):
        p.check("fs_write", {"path": str(target), "content": "NO"})
        await p.run_hook("preToolUse", "fs_write", {"path": str(target), "content": "NO"})
        target.write_text("NO")
    assert not target.exists()


@pytest.mark.asyncio
async def test_hooks_receive_tool_context_and_scrubbed_environment(tmp_path, fake_sandbox, monkeypatch):
    monkeypatch.setenv("GEMINI_API_KEY", "not-a-real-key")
    target = tmp_path / "hook.json"
    code = "import json,os,sys; d=json.load(sys.stdin); d['credential_present']='GEMINI_API_KEY' in os.environ; open(sys.argv[1],'w').write(json.dumps(d))"
    command = shlex.join([sys.executable, "-c", code, str(target)])
    p = Policy(spec(hooks={"postToolUse": [{"command": command, "matcher": "write"}]}), str(tmp_path))
    await p.run_hook("postToolUse", "fs_read", {"path": "x"})
    assert not target.exists()
    await p.run_hook("postToolUse", "fs_write", {"path": "x"}, result="saved")
    value = json.loads(target.read_text())
    assert value["tool_name"] == "write"
    assert value["runtime_tool_name"] == "fs_write"
    assert value["tool_tags"] == ["write", "@builtin"]
    assert value["tool_input"] == {"path": "x", "command": "create"}
    assert value["tool_response"] == "saved"
    assert not value["credential_present"]


@pytest.mark.asyncio
async def test_code_search_matches_read_hook_but_not_write_hook(tmp_path, fake_sandbox):
    p = Policy(spec(tools=["code"], hooks={"preToolUse": [{"command": "exit 2", "matcher": "write"}]}), str(tmp_path))
    await p.run_hook("preToolUse", "code", {"query": "example"})
    p = Policy(spec(tools=["code"], hooks={"preToolUse": [{"command": "exit 2", "matcher": "read"}]}), str(tmp_path))
    with pytest.raises(PolicyError, match="exited 2"):
        await p.run_hook("preToolUse", "code", {"query": "example"})


@pytest.mark.asyncio
async def test_side_hooks_use_read_only_os_wrapper(tmp_path, fake_sandbox):
    calls = []
    fake_sandbox.read_only_argv = lambda argv: calls.append(argv) or shell_argv("exit 77")
    p = Policy(spec(hooks={"preToolUse": [{"command": "touch forbidden.txt"}]}), str(tmp_path), read_only=True)
    with pytest.raises(PolicyError, match="exited 77"):
        await p.run_hook("preToolUse", "fs_read", {"path": "notes.txt"})
    assert calls and not (tmp_path / "forbidden.txt").exists()


@pytest.mark.asyncio
async def test_hook_timeout_and_excess_output_fail_closed(tmp_path, fake_sandbox):
    p = Policy(spec(hooks={"preToolUse": [{"command": "sleep 5", "timeout_ms": 25}]}), str(tmp_path))
    with pytest.raises(PolicyError, match="timed out"):
        await p.run_hook("preToolUse", "fs_read", {})
    command = shlex.join([sys.executable, "-c", "print('x'*100000)"])
    p = Policy(spec(hooks={"preToolUse": [{"command": command}]}), str(tmp_path))
    with pytest.raises(PolicyError, match="output limit"):
        await p.run_hook("preToolUse", "fs_read", {})


@pytest.mark.asyncio
async def test_successful_hook_cannot_leave_a_background_descendant(tmp_path, fake_sandbox):
    target = tmp_path / "late-background-write.txt"
    command = "(sleep 0.2; printf BAD > " + shlex.quote(str(target)) + ") >/dev/null 2>&1 & exit 0"
    p = Policy(spec(hooks={"postToolUse": [{"command": command}]}), str(tmp_path))
    await p.run_hook("postToolUse", "fs_read", {})
    await asyncio.sleep(0.35)
    assert not target.exists()


@pytest.mark.skipif(os.name != 'nt', reason='Windows alternate data stream paths')
@pytest.mark.parametrize('suffix', [':$DATA', '::$DATA'])
def test_windows_credential_streams_cannot_bypass_resource_policy(tmp_path, suffix):
    home = tmp_path / 'home'
    path = home / ('.codex/auth.json' + suffix)
    p = Policy(spec(home_path=str(home)), str(tmp_path))
    with pytest.raises(PolicyError, match='alternate data streams'):
        p.check('fs_read', {'path': str(path)})
    with pytest.raises(PolicyError, match='alternate data streams'):
        Policy(spec(home_path=str(home), resources=['file://' + str(path)]), str(tmp_path)).resources_text()


@pytest.mark.asyncio
@pytest.mark.parametrize('exit_code', [0, 2])
async def test_hook_exit_status_is_checked_after_early_stdin_close(tmp_path, fake_sandbox, monkeypatch, exit_code):
    import kiro_unified.policy as policy_module
    real_spawn = policy_module.spawn
    async def spawn_with_closed_input(*args, **kwargs):
        process = await real_spawn(*args, **kwargs)
        async def closed_drain():
            raise ConnectionResetError('Synthetic early stdin close')
        monkeypatch.setattr(process.stdin, 'drain', closed_drain)
        return process
    monkeypatch.setattr(policy_module, 'spawn', spawn_with_closed_input)
    p = Policy(spec(hooks={'preToolUse': [{'command': 'exit ' + str(exit_code)}]}), str(tmp_path))
    if exit_code:
        with pytest.raises(PolicyError, match='exited 2'):
            await p.run_hook('preToolUse', 'fs_read', {})
    else:
        await p.run_hook('preToolUse', 'fs_read', {})
