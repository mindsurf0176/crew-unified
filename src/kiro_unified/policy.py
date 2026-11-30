"""Resolve Kiro agent definitions and enforce their common tool policy."""
from __future__ import annotations

import asyncio
from dataclasses import dataclass, field
import fnmatch
import functools
import glob as glob_module
import importlib.util
import json
import os
from pathlib import Path
import re
import shlex
import sys
from typing import Any
from urllib.parse import unquote, urlsplit

import yaml

from .processes import spawn, terminate_tree, shell_argv


class PolicyError(RuntimeError):
    """A policy could not be represented or refused the requested operation."""


@dataclass
class AgentSpec:
    name: str
    prompt: str = ""
    tools: list[str] = field(default_factory=list)
    tools_settings: dict = field(default_factory=dict)
    hooks: dict = field(default_factory=dict)
    resources: list[str] = field(default_factory=list)
    mcp_servers: dict = field(default_factory=dict)
    source_path: str = ""
    home_path: str = ""
    excluded_tools: list[str] = field(default_factory=list)
    permissions: dict = field(default_factory=dict)


_EVENTS = frozenset({"preToolUse", "postToolUse", "userPromptSubmit", "agentSpawn", "stop", "sessionEnd", "preTaskExec", "postTaskExec", "postFileCreate", "postFileSave", "manual"})
_ALIASES = {"shell": "execute_bash", "read": "fs_read", "write": "fs_write", "subagent": "use_subagent"}
_BUILTINS = frozenset({"execute_bash", "fs_read", "fs_write", "glob", "grep", "web_fetch", "web_search", "use_subagent", "code", "introspect", "session", "report", "tool_search"})
_READ_TOOLS = frozenset({"fs_read", "glob", "grep", "code", "web_fetch", "web_search", "tool_search", "introspect"})
_SETTINGS_KEYS = {
    "execute_bash": {"allowedCommands", "deniedCommands", "denyByDefault", "autoAllowReadonly"},
    "fs_read": {"allowedPaths", "deniedPaths"},
    "fs_write": {"allowedPaths", "deniedPaths", "fallbackAction"},
    "web_fetch": {"blocked", "trusted"},
    "use_subagent": {"availableAgents"},
}
_MAX_SPEC_BYTES = 1_048_576
_MAX_RESOURCE_BYTES = 262_144
_MAX_RESOURCES = 128
_MAX_HOOK_BYTES = 65_536
_COMMANDS_MODULE: Any = None
_PERMISSION_CAPABILITIES = frozenset({"all", "builtin", "filesystem", "fs_read", "fs_write", "shell", "web_fetch", "web_search", "mcp", "subagent"})
_PERMISSION_NATIVE = {"fs_read": "fs_read", "glob": "fs_read", "grep": "fs_read", "code": "fs_read", "fs_write": "fs_write", "execute_bash": "shell", "web_fetch": "web_fetch", "web_search": "web_search", "use_subagent": "subagent"}


def _permissions(value: Any) -> list[dict]:
    if value in (None, {}):
        return []
    block = _object(value, "permissions")
    if set(block) - {"rules", "policies"}:
        raise PolicyError("Unknown permissions block option; refusing to omit a restriction")
    if "policies" in block and (not isinstance(block["policies"], list) or block["policies"]):
        raise PolicyError("Named permission bundles must be expanded by the Crew host")
    rules = block.get("rules")
    if not isinstance(rules, list) or len(rules) > 200:
        raise PolicyError("permissions.rules must contain at most 200 rules")
    out = []
    for raw in rules:
        rule = _object(raw, "permission rule")
        if set(rule) - {"capability", "effect", "match", "exclude"}:
            raise PolicyError("Unknown permission rule option; refusing to omit a restriction")
        capability, effect = rule.get("capability"), rule.get("effect")
        if not isinstance(capability, str) or capability not in _PERMISSION_CAPABILITIES:
            raise PolicyError("Unsupported permission capability")
        if not isinstance(effect, str) or effect not in {"allow", "deny", "ask"}:
            raise PolicyError("Permission effect must be allow, deny or ask")
        clean = {"capability": capability, "effect": effect}
        for key in ("match", "exclude"):
            patterns = _strings(rule.get(key, []), f"permissions.{key}")
            if len(patterns) > 64 or any(len(p) > 1024 or any(c in p for c in "{}()\\") or p.startswith("!") for p in patterns):
                raise PolicyError("Unsupported or over-limit permission glob")
            clean[key] = patterns
        out.append(clean)
    return out


def _permission_glob(pattern: str, resource: str, *, path: bool = False, fold: bool | None = None) -> bool:
    if pattern in {"*", "**"}:
        return True
    if not path:
        return fnmatch.fnmatchcase(resource, pattern)
    if fold is True or (fold is None and os.name == 'nt'):
        pattern, resource = pattern.casefold(), resource.casefold()
    parts, names = pattern.split("/"), resource.split("/")
    if len(parts) > 128 or len(names) > 128:
        raise PolicyError("Permission path exceeds matching depth limit")

    @functools.lru_cache(maxsize=32768)
    def match(i: int, j: int) -> bool:
        if i == len(parts):
            return j == len(names)
        if parts[i] == "**":
            return match(i + 1, j) or (j < len(names) and match(i, j + 1))
        return j < len(names) and fnmatch.fnmatchcase(names[j], parts[i]) and match(i + 1, j + 1)

    return match(0, 0)


def _hook_object(value: Any) -> dict:
    if isinstance(value, dict):
        return _object(value, "hooks")
    if not isinstance(value, list) or len(value) > 128:
        raise PolicyError("hooks must be an event object or at most 128 Kiro hook documents")
    triggers = {"pretooluse": "preToolUse", "posttooluse": "postToolUse",
                "userpromptsubmit": "userPromptSubmit", "sessionstart": "agentSpawn", "stop": "stop",
                "sessionend": "sessionEnd", "pretaskexec": "preTaskExec", "posttaskexec": "postTaskExec",
                "postfilecreate": "postFileCreate", "postfilesave": "postFileSave", "manual": "manual"}
    out: dict[str, list] = {}
    for item in value:
        doc = _object(item, "hook document")
        if set(doc) - {"name", "description", "enabled", "confirm", "trigger", "action", "matcher", "timeout"}:
            raise PolicyError("Unsupported Kiro hook document option")
        if 'enabled' in doc and not isinstance(doc['enabled'], bool):
            raise PolicyError('Hook enabled must be a boolean')
        if doc.get("enabled") is False:
            continue
        if 'confirm' in doc and not isinstance(doc['confirm'], bool):
            raise PolicyError('Hook confirm must be a boolean')
        event = triggers.get(str(doc.get("trigger", "")).lower())
        if not event:
            raise PolicyError("This Kiro hook trigger has no common-runtime equivalent")
        action = _object(doc.get("action"), "hook action")
        kind = action.get('type')
        field = 'command' if kind == 'command' else 'prompt'
        if kind not in {'command', 'agent'} or set(action) != {'type', field}:
            raise PolicyError('Hook actions must contain an exact command or agent prompt')
        timeout = doc.get("timeout", 10)
        if isinstance(timeout, bool) or not isinstance(timeout, int) or timeout <= 0:
            raise PolicyError('Kiro hook document timeout must be a positive integer number of seconds')
        entry = {field: action.get(field), 'matcher': doc.get('matcher') or '*', 'timeout_ms': timeout * 1000}
        if kind == 'agent':
            entry['type'] = 'agent'
        if doc.get('confirm') is True:
            entry['confirm'] = True
        if doc.get('name') is not None:
            entry['name'] = doc['name']
        out.setdefault(event, []).append(entry)
    return out


class _NoAliasSafeLoader(yaml.SafeLoader):
    def compose_node(self, parent, index):
        if self.check_event(yaml.AliasEvent):
            raise PolicyError("YAML aliases are not supported in agent definitions")
        return super().compose_node(parent, index)


def _strings(value: Any, label: str) -> list[str]:
    if not isinstance(value, list) or any(not isinstance(x, str) or not x or "\x00" in x for x in value):
        raise PolicyError(f"{label} must be a list of nonempty strings")
    if len(value) > 1024 or any(len(x) > 4096 for x in value):
        raise PolicyError(f"{label} exceeds the policy size limit")
    return value


def _object(value: Any, label: str) -> dict:
    if not isinstance(value, dict) or any(not isinstance(k, str) for k in value):
        raise PolicyError(f"{label} must be an object with string keys")
    return value


def _parse_spec(path: Path) -> dict:
    if path.stat().st_size > _MAX_SPEC_BYTES:
        raise PolicyError("Agent definition exceeds 1 MiB")
    raw = path.read_text(encoding="utf-8-sig")
    try:
        if path.suffix == ".json":
            value = json.loads(raw)
        else:
            if not raw.startswith("---\n") and not raw.startswith("---\r\n"):
                raise PolicyError("Markdown agents require YAML frontmatter")
            match = re.search(r"^---[ \t]*\r?$", raw[3:], re.MULTILINE)
            if match is None:
                raise PolicyError("Markdown agent frontmatter is not closed")
            boundary = match.start() + 3
            value = yaml.load(raw[3:boundary], Loader=_NoAliasSafeLoader)
            value = _object(value, "Agent frontmatter")
            body = raw[match.end() + 3:].lstrip("\r\n")
            if body.strip():
                value["prompt"] = body.strip()
    except (json.JSONDecodeError, yaml.YAMLError, UnicodeError) as error:
        raise PolicyError(f"Invalid agent definition {path.name}: {type(error).__name__}") from None
    return _object(value, "Agent definition")


def _spec_from(value: dict, name: str, path: Path, home: Path) -> AgentSpec:
    # These fields change permission semantics and must never disappear silently.
    permissions = value.get("permissions", {})
    _permissions(permissions)
    if value.get("managedToolPolicy"):
        raise PolicyError("managedToolPolicy needs Crew host projection; refusing to omit it")
    if value.get("toolAliases"):
        raise PolicyError("toolAliases are not yet projected; refusing ambiguous tool policy")
    prompt = value.get("prompt", value.get("systemPrompt", ""))
    if not isinstance(prompt, str):
        raise PolicyError("prompt must be a string")
    tools = value.get("tools", [])
    tools = ["*"] if tools == "*" else _strings(tools, "tools")
    hooks = _hook_object(value.get("hooks", {}))
    settings = _object(value.get("toolsSettings", {}), "toolsSettings")
    servers = _object(value.get("mcpServers", {}), "mcpServers")
    resources = _strings(value.get("resources", []), "resources")
    spec = AgentSpec(name=value.get("name", name), prompt=prompt, tools=tools,
                     tools_settings=settings, hooks=hooks, resources=resources,
                     mcp_servers=servers, source_path=str(path), home_path=str(home),
                     excluded_tools=_strings(value.get("excludedTools", []), "excludedTools"),
                     permissions=permissions or {})
    if not isinstance(spec.name, str):
        raise PolicyError("name must be a string")
    return spec


def spec_from_dict(data: dict, *, name: str, cwd: str | None = None, home: str | None = None,
                   source_path: str | None = None) -> AgentSpec:
    """Read a spec already resolved and trust-checked by the Crew host."""
    home_path = Path(home).expanduser().resolve() if home else Path.home().resolve()
    spec = _spec_from(_object(data, "Agent definition"), name, Path(source_path or "."), home_path)
    spec.source_path = source_path or ""
    Policy(spec, cwd or os.getcwd())  # Validate before inference or side effects.
    return spec


def load_spec(name: str, cwd: str, *, home: str | None = None) -> AgentSpec:
    """Read nearest project definition first, preferring JSON over its MD twin."""
    if not isinstance(name, str) or name in {".", ".."} or any(c in name for c in "/\\\x00"):
        raise PolicyError("Invalid agent name")
    home_path = Path(home).expanduser().resolve() if home else Path.home().resolve()
    if not name:
        return AgentSpec(name="default", tools=sorted(_BUILTINS - {"use_subagent"}), home_path=str(home_path))
    work = Path(cwd).expanduser().resolve()
    directories = [p / ".kiro/agents" for p in (work, *work.parents)]
    directories.append(home_path / ".kiro/agents")
    for directory in dict.fromkeys(directories):
        for extension in (".json", ".md"):
            path = directory / (name + extension)
            if path.is_file():
                return _spec_from(_parse_spec(path), name, path, home_path)
    raise PolicyError(f"Agent definition not found: {name}")


def _commands_module():
    global _COMMANDS_MODULE
    if _COMMANDS_MODULE is not None:
        return _COMMANDS_MODULE
    from ._vendor import allowed_commands
    _COMMANDS_MODULE = allowed_commands
    return allowed_commands


def _canonical(tool: str) -> str:
    return _ALIASES.get(tool, tool)


def _matches_tool(pattern: str, tool: str) -> bool:
    tool = _canonical(tool)
    if pattern == "read":
        return tool in {"fs_read", "grep", "glob", "code"}
    pattern = _canonical(pattern)
    if pattern in {"*", tool}:
        return True
    if pattern == "@mcp":
        return tool.startswith("@")
    if pattern in {"@builtin", "@builtin/*"}:
        return tool in _BUILTINS
    if pattern.startswith("@builtin/"):
        return tool in _BUILTINS and fnmatch.fnmatchcase(tool, pattern[9:])
    if pattern.startswith("@") and "/" not in pattern:
        return tool.startswith(pattern + "/")
    if pattern.startswith("mcp__") and tool.startswith("@"):
        server, name = tool[1:].split("/", 1)
        return fnmatch.fnmatchcase(f"mcp__{server}__{name}", pattern)
    if pattern == "web":
        return tool in {"web_fetch", "web_search"}
    return fnmatch.fnmatchcase(tool, pattern)


def _hook_matches(pattern: str, tool: str) -> bool:
    return _matches_tool(pattern, tool)


class Policy:
    def __init__(self, spec: AgentSpec, cwd: str, *, read_only: bool = False):
        self.spec = spec
        _strings(spec.tools, "tools")
        _strings(spec.excluded_tools, "excludedTools")
        _strings(spec.resources, "resources")
        _object(spec.mcp_servers, "mcpServers")
        self.cwd = Path(cwd).expanduser().resolve()
        self.home = Path(spec.home_path).resolve() if spec.home_path else Path.home().resolve()
        self.read_only = read_only
        self._read_only_mcp: set[str] = set()
        self.settings = self._validate_settings(spec.tools_settings)
        self.hooks = self._validate_hooks(_hook_object(spec.hooks))
        self.permission_rules = _permissions(spec.permissions)

    def permission_effect(self, tool: str, arguments: dict | None = None) -> str:
        """Evaluate retained capability rules; allow never expands the tool grant."""
        tool = _canonical(tool)
        capability = "mcp" if tool.startswith("@") else _PERMISSION_NATIVE.get(tool)
        resource: str | None = tool[1:] if capability == "mcp" else None
        path = capability in {"fs_read", "fs_write"}
        resources = []
        if arguments is not None:
            if path:
                lexical = self._path(arguments.get("path", "."))
                resources = [lexical.as_posix(), lexical.resolve().as_posix()]
            elif capability == "shell":
                command = arguments.get("command", "")
                if isinstance(command, str):
                    try:
                        resources = [command, shlex.join(shlex.split(command))]
                    except ValueError:
                        raise PolicyError("Malformed shell command") from None
            elif capability in {"web_fetch", "web_search"}:
                resources = [str(arguments.get("url", arguments.get("query", "")))]
            elif capability == "subagent":
                resources = [str(arguments.get("agent", ""))]
        if resource is not None:
            resources = [resource]
        effects = set()
        for rule in self.permission_rules:
            target = rule["capability"]
            applies = target == "all" or target == capability or (target == "builtin" and capability != "mcp") or (target == "filesystem" and path)
            if not applies:
                continue
            matches, excludes = rule["match"], rule["exclude"]
            if not resources:
                # Only unconditional rules can reject a native tool before its
                # actual resource arguments exist. Scoped rules run per call.
                covered = not matches or matches in (["*"], ["**"])
                if excludes:
                    covered = False
            else:
                def scoped(pattern, candidate, *, exclusion=False):
                    if pattern in {"*", "**"}:
                        return True
                    # Darwin commonly uses case-insensitive APFS. Fold deny/ask
                    # matches conservatively, while never widening their excludes
                    # (which would weaken a deny on a case-sensitive volume).
                    fold = os.name == 'nt' or (sys.platform == 'darwin' and rule['effect'] in {'deny', 'ask'} and not exclusion)
                    return _permission_glob(self._path(pattern).as_posix() if path else pattern, candidate, path=path, fold=fold)
                covered = any((not matches or any(scoped(p, candidate) for p in matches)) and not any(scoped(p, candidate, exclusion=True) for p in excludes) for candidate in resources)
            if covered:
                effects.add(rule["effect"])
        return "deny" if "deny" in effects else "ask" if "ask" in effects else "allow" if "allow" in effects else "ask"

    def _check_permissions(self, tool: str, arguments: dict | None = None) -> None:
        if self.permission_effect(tool, arguments) == "deny":
            raise PolicyError("Tool operation is denied by Kiro permissions.rules")

    def _validate_settings(self, raw: dict) -> dict:
        _object(raw, "toolsSettings")
        out = {}
        for authored, settings in raw.items():
            tool = _canonical(authored)
            values = _object(settings, f"toolsSettings.{authored}")
            if tool not in _SETTINGS_KEYS:
                if values:
                    raise PolicyError(f"Unsupported tool settings: {authored}")
                continue
            unknown = set(values) - _SETTINGS_KEYS[tool]
            if unknown:
                raise PolicyError(f"Unsupported tool policy options: {authored}.{sorted(unknown)[0]}")
            if tool in out:
                raise PolicyError(f"Duplicate settings for tool alias: {tool}")
            for key, value in values.items():
                if key in {"denyByDefault", "autoAllowReadonly"}:
                    if not isinstance(value, bool):
                        raise PolicyError(f"{authored}.{key} must be boolean")
                elif key == "fallbackAction":
                    if value not in {"deny", "interactive", "allow"}:
                        raise PolicyError(f"Unsupported {authored}.fallbackAction")
                else:
                    _strings(value, f"{authored}.{key}")
                    if key in {"allowedCommands", "deniedCommands"}:
                        module = _commands_module()
                        for pattern in value:
                            if module.parse(pattern) is None:
                                raise PolicyError(f"Unsupported bounded command pattern in {authored}.{key}")
                    if key in {"blocked", "trusted"}:
                        module = _commands_module()
                        for pattern in value:
                            if module.parse(".*(?:" + pattern + ").*") is None:
                                raise PolicyError(f"Unsupported bounded URL pattern in {authored}.{key}")
            out[tool] = values
        return out

    def _validate_hooks(self, hooks: dict) -> dict:
        _object(hooks, "hooks")
        normalized = {}
        for event, entries in hooks.items():
            if event not in _EVENTS:
                raise PolicyError(f"Unsupported hook event: {event}")
            if not isinstance(entries, list) or len(entries) > 128:
                raise PolicyError(f"hooks.{event} must be a list of at most 128 commands")
            checked = []
            for item in entries:
                values = _object(item, f"hooks.{event}")
                if set(values) - {'command', 'prompt', 'type', 'matcher', 'timeout_ms', 'confirm', 'name'}:
                    raise PolicyError(f"Unsupported hook option for {event}")
                kind = values.get('type', 'command')
                if kind not in {'command', 'agent'}:
                    raise PolicyError(f'Unsupported hook action for {event}')
                field = 'command' if kind == 'command' else 'prompt'
                if ('prompt' if kind == 'command' else 'command') in values:
                    raise PolicyError('A hook cannot carry both a command and an agent prompt')
                command = values.get(field)
                matcher = values.get("matcher", "*")
                timeout = values.get("timeout_ms", 10000)
                if not isinstance(command, str) or not command or len(command) > 16384 or "\x00" in command:
                    raise PolicyError(f"Invalid hook command for {event}")
                if not isinstance(matcher, str) or not matcher or len(matcher) > 256:
                    raise PolicyError(f"Invalid hook matcher for {event}")
                if isinstance(timeout, bool) or not isinstance(timeout, (int, float)) or not 1 <= timeout <= 60000:
                    raise PolicyError(f"Invalid hook timeout for {event}")
                entry = {field: command, 'matcher': matcher, 'timeout_ms': timeout}
                if kind == 'agent':entry['type'] = 'agent'
                if 'confirm' in values:
                    if not isinstance(values['confirm'], bool):raise PolicyError('Hook confirm must be boolean')
                    entry['confirm'] = values['confirm']
                if 'name' in values:
                    if not isinstance(values['name'], str) or not values['name'] or len(values['name']) > 256:raise PolicyError('Invalid hook name')
                    entry['name'] = values['name']
                checked.append(entry)
            normalized[event] = checked
        return normalized

    def _path(self, value: str) -> Path:
        if not isinstance(value, str) or not value or "\x00" in value:
            raise PolicyError("A nonempty path is required")
        if value == "~" or value.startswith("~/"):
            path = self.home / value[2:] if value != "~" else self.home
        else:
            path = Path(value)
        absolute = Path(os.path.abspath(path if path.is_absolute() else self.cwd / path))
        if os.name == 'nt' and (absolute.drive.startswith('\\\\') or ':' in str(absolute)[2:]):
            raise PolicyError("Windows agent paths must use a local drive without device paths or alternate data streams")
        return absolute

    def _path_matches(self, pattern: str, target: Path, *, denial: bool = False) -> bool:
        rooted = self._path(pattern).as_posix()
        name = target.as_posix()
        if denial or os.name == 'nt':
            # Conservative on case-sensitive volumes, essential on the default
            # case-insensitive macOS filesystem where a spelling is not identity.
            rooted, name = rooted.casefold(), name.casefold()
        if fnmatch.fnmatchcase(name, rooted):
            return True
        return not any(c in rooted for c in "*?[") and name.startswith(rooted.rstrip("/") + "/")

    def _sensitive(self, path: Path) -> bool:
        candidates = (path, path.resolve())
        # Existing OpenCodex profiles contain upstream accounts, outside Crew staging.
        opencodex = self.home / ".opencodex"
        protected = [self.home / x for x in (".aws", ".ssh", ".gnupg", ".midway", ".netrc", ".codex/auth.json", ".claude/.credentials.json", ".claude.json", ".gemini/oauth_creds.json", ".gemini/google_accounts.json", ".gemini/mcp-oauth-tokens.json", ".kiro/crew/.env", ".kiro/crew/.local_secret", ".kiro/crew/token_signing.key", ".kiro/crew/.vault", ".kiro/crew/notion-oauth", ".kiro/crew/auth-store-staging")]
        from .mcp_registry import agent_spec_masks, registry_masks
        protected.extend((opencodex, opencodex.resolve()))
        protected.extend(registry_masks(home=self.home))
        protected.extend(agent_spec_masks(home=self.home))
        active_home = os.environ.get('KIROCREW_HOME')
        if active_home:
            active = Path(active_home).expanduser()
            if not active.is_absolute():
                raise PolicyError('The Crew credential home must be absolute')
            staging = active / 'auth-store-staging'
            protected.extend((staging, staging.resolve()))
        for candidate in candidates:
            name = candidate.as_posix().casefold()
            if any(name == base.as_posix().casefold() or name.startswith(base.as_posix().casefold().rstrip("/") + "/") for base in protected):
                return True
            basename = candidate.name.casefold()
            if basename in {".env", ".env.local", ".credentials", "credentials.json", "oauth_creds.json"}:
                return True
            if basename.startswith(".env.") and basename not in {".env.example", ".env.sample", ".env.template"}:
                return True
            if (candidate.parent.as_posix().casefold() == (self.home / ".kiro/crew").as_posix().casefold()) and basename.startswith("session_token_"):
                return True
        return False

    def check_read_path(self, path: str) -> None:
        self._check_path("fs_read", self._path(path))

    def visible_path(self, path: str) -> bool:
        try:
            self.check_read_path(path)
            return True
        except PolicyError:
            return False

    def _check_path(self, tool: str, lexical: Path) -> None:
        if self._sensitive(lexical):
            raise PolicyError("Credential and secret paths are unavailable to agent tools")
        self._check_permissions(tool, {"path": str(lexical)})
        if tool == "fs_write":
            immutable = [Path(__file__).resolve().parents[2], self.home / ".kiro/crew"]
            if os.environ.get("KIRO_UNIFIED_CREW_PACKAGE"):
                immutable.append(Path(os.environ["KIRO_UNIFIED_CREW_PACKAGE"]).resolve())
            if os.environ.get("KIRO_UNIFIED_STATE_DIR"):
                immutable.append(Path(os.environ["KIRO_UNIFIED_STATE_DIR"]).resolve())
            if any(path.as_posix().casefold() == root.as_posix().casefold() or path.as_posix().casefold().startswith(root.as_posix().casefold().rstrip("/") + "/") for root in immutable for path in (lexical, lexical.resolve())):
                raise PolicyError("Agent tools cannot modify the runtime or Crew state")
        settings = self.settings.get(tool, {})
        candidates = (lexical, lexical.resolve())
        if any(self._path_matches(pattern, path, denial=True) for pattern in settings.get("deniedPaths", []) for path in candidates):
            raise PolicyError(f"{tool} path is denied by Kiro settings")
        requires_allow = settings.get("fallbackAction") == "deny" or (tool == "fs_read" and "allowedPaths" in settings)
        if requires_allow and not all(any(self._path_matches(pattern, path) for pattern in settings.get("allowedPaths", [])) for path in candidates):
            raise PolicyError(f"{tool} path is outside the Kiro allowedPaths")

    def _check_shell(self, arguments: dict) -> None:
        command = arguments.get("command")
        if not isinstance(command, str) or not command.strip() or len(command) > 4096 or "\x00" in command:
            raise PolicyError("A shell command of at most 4096 characters is required")
        settings = self.settings.get("execute_bash", {})
        # Normalize quoting only; never expand or execute model-supplied shell text.
        try:
            shell_words = shlex.split(command)
            shell_spellings = (command, shlex.join(shell_words), " ".join(shell_words))
        except ValueError:
            shell_words = []
            shell_spellings = (command,)
        opencodex = self.home / ".opencodex"
        secret_spellings = ("~/.opencodex", "$HOME/.opencodex", "${HOME}/.opencodex",
                            str(opencodex), str(opencodex.resolve()))
        if any(secret.casefold() in spelling.casefold() for secret in secret_spellings for spelling in shell_spellings):
            raise PolicyError("Shell command names a protected credential path")
        resolved_root = str(opencodex.resolve()).casefold().rstrip("/\\")
        for word in shell_words:
            try:
                resolved = str(self._path(word).resolve()).casefold()
            except PolicyError:
                # URL/option arguments are not necessarily agent file paths.
                continue
            if resolved == resolved_root or resolved.startswith(resolved_root + os.sep):
                raise PolicyError("Shell command names a protected credential path")
        for protected in ("~/.aws", "~/.ssh", "~/.gnupg", "~/.codex/auth.json", "~/.claude/.credentials.json", "~/.gemini/oauth_creds.json", str(self.home / ".aws"), str(self.home / ".ssh"), str(self.home / ".kiro/crew/.env")):
            if protected in command:
                raise PolicyError("Shell command names a protected credential path")
        permission_denies_shell = any(rule["effect"] == "deny" and rule["capability"] in {"all", "builtin", "shell"} for rule in self.permission_rules)
        if not settings and not permission_denies_shell:
            return
        module = _commands_module()
        denied = settings.get("deniedCommands", [])
        try:
            normalized_command = shlex.join(shlex.split(command))
        except ValueError:
            raise PolicyError("Malformed shell command") from None
        if any(module.matches(module.parse(pattern), candidate) for pattern in denied for candidate in (command, normalized_command)):
            raise PolicyError("Shell command is denied by Kiro settings")
        # Per-command grants cannot carry a chain, redirect, substitution or subshell.
        # Refuse these forms whenever shell settings are restrictive, even if a wide
        # regular expression would otherwise grant them.
        if denied or settings.get("denyByDefault") or permission_denies_shell:
            if any(c in command for c in ";&|<>$`\n\r"):
                raise PolicyError("Compound shell syntax cannot be admitted by this Kiro command policy")
            try:
                words = shlex.split(command)
            except ValueError:
                raise PolicyError("Malformed shell command") from None
            if not words or any(c in command for c in "(){}"):
                raise PolicyError("Shell expansion cannot be admitted by this Kiro command policy")
        if settings.get("denyByDefault") and not any(module.matches(module.parse(pattern), command) for pattern in settings.get("allowedCommands", [])):
            raise PolicyError("Shell command does not match Kiro allowedCommands")

    def _check_tool(self, tool: str) -> str:
        if not isinstance(tool, str):
            raise PolicyError("Tool name must be a string")
        tool = _canonical(tool)
        if tool not in _BUILTINS and not (tool.startswith("@") and re.fullmatch(r"@[A-Za-z0-9_.:-]+/[A-Za-z0-9_.:-]+", tool)):
            raise PolicyError(f"Unknown tool: {tool}")
        if not any(_matches_tool(grant, tool) for grant in self.spec.tools):
            raise PolicyError(f"Tool is not allowed by the Kiro agent: {tool}")
        if any(_matches_tool(denial, tool) for denial in self.spec.excluded_tools):
            raise PolicyError(f"Tool is excluded by the Kiro agent: {tool}")
        if self.read_only and tool not in _READ_TOOLS and tool not in self._read_only_mcp:
            raise PolicyError(f"Side chat is read-only; {tool} cannot run")
        if tool.startswith("@"):
            server, name = tool[1:].split("/", 1)
            config = self.spec.mcp_servers.get(server, {})
            _object(config, f"mcpServers.{server}")
            if config.get("disabled") is True or any(fnmatch.fnmatchcase(name, p) for p in _strings(config.get("disabledTools", []), f"{server}.disabledTools")):
                raise PolicyError("MCP tool is disabled by the Kiro agent")
        self._check_permissions(tool)
        return tool

    def register_mcp_tool(self, name: str, *, read_only: bool) -> None:
        """Accept provenance from a mounted transport, never from model arguments."""
        if not isinstance(name, str) or not re.fullmatch(r"@[A-Za-z0-9_.:-]+/[A-Za-z0-9_.:-]+", name):
            raise PolicyError("Invalid mounted MCP tool name")
        if not isinstance(read_only, bool):
            raise PolicyError("MCP read-only metadata must be boolean")
        if read_only:
            self._read_only_mcp.add(name)
        else:
            self._read_only_mcp.discard(name)

    def allows_tool(self, tool: str) -> bool:
        """Whether a tool may be offered; argument checks still run per call."""
        try:
            self._check_tool(tool)
            return True
        except PolicyError:
            return False

    def check(self, tool: str, arguments: dict) -> None:
        tool = self._check_tool(tool)
        if not isinstance(arguments, dict):
            raise PolicyError("Tool arguments must be an object")
        self._check_permissions(tool, arguments)
        if tool.startswith("@"):
            return
        if tool == "execute_bash":
            self._check_shell(arguments)
        elif tool in {"fs_read", "fs_write"}:
            self._check_path(tool, self._path(arguments.get("path", "")))
        elif tool in {"glob", "grep", "code"}:
            self._check_path("fs_read", self._path(arguments.get("path", ".")))
        elif tool == "web_fetch":
            url = arguments.get("url")
            if not isinstance(url, str) or urlsplit(url).scheme not in {"http", "https"}:
                raise PolicyError("web_fetch requires an HTTP(S) URL")
            for pattern in self.settings.get("web_fetch", {}).get("blocked", []):
                module = _commands_module()
                if module.matches(module.parse(".*(?:" + pattern + ").*"), url):
                    raise PolicyError("URL is blocked by Kiro settings")
        elif tool == "use_subagent":
            available = self.settings.get("use_subagent", {}).get("availableAgents")
            if available is not None and not any(fnmatch.fnmatchcase(str(arguments.get("agent", "")), pattern) for pattern in available):
                raise PolicyError("Subagent is outside Kiro availableAgents")

    def resources_text(self) -> str:
        """Load only the resources explicitly named by the resolved agent."""
        content = []
        total = 0
        paths: dict[str, Path] = {}
        for resource in self.spec.resources:
            if not isinstance(resource, str) or not resource.startswith(("file://", "skill://")):
                raise PolicyError("Only declared file:// and skill:// resources are supported")
            value = unquote(resource.split("://", 1)[1])
            pattern = self._path(value)
            if not any(c in str(pattern) for c in "*?[") and not pattern.is_file():
                raise PolicyError(f"Declared resource does not exist: {resource}")
            for candidate in glob_module.iglob(str(pattern), recursive=True):
                path = Path(candidate)
                if path.is_file():
                    if self._sensitive(path):
                        raise PolicyError("A resource resolves to a protected credential path")
                    paths[str(path.resolve())] = path
                    if len(paths) > _MAX_RESOURCES:
                        raise PolicyError("Agent resources exceed 128 files")
        for name, path in sorted(paths.items()):
            size = path.stat().st_size
            if total + size > _MAX_RESOURCE_BYTES:
                raise PolicyError("Agent resources exceed 256 KiB")
            text = path.read_text(encoding="utf-8")
            total += len(text.encode())
            content.append(f"\n[Resource: {name}]\n{text}")
        prompt = self.spec.prompt
        if prompt.startswith("file://"):
            path = self._path(unquote(prompt[7:]))
            if self._sensitive(path) or path.stat().st_size + total > _MAX_RESOURCE_BYTES:
                raise PolicyError("Prompt resource is protected or too large")
            prompt = path.read_text(encoding="utf-8")
        return prompt + "\n".join(content)

    def hook_entries(self, event: str, tool: str) -> list[dict]:
        if event not in _EVENTS:
            raise PolicyError(f'Unsupported hook event: {event}')
        return [entry for entry in self.hooks.get(event, []) if event not in {'preToolUse', 'postToolUse'} or _hook_matches(entry['matcher'], tool)]

    async def run_hook(self, event: str, tool: str, arguments: dict, *, result: str = '', entries: list[dict] | None = None) -> None:
        entries = self.hook_entries(event, tool) if entries is None else entries
        if any(entry.get('type') == 'agent' or entry.get('confirm') for entry in entries):
            raise PolicyError('Agent or confirmation hooks require the common Engine and trusted host admission')
        if not entries:
            return
        from .sandbox import read_only_argv, tool_env
        native = {"execute_bash": ("shell", ["shell", "@builtin"]),
                  "fs_read": ("read", ["read", "@builtin"]),
                  "fs_write": ("write", ["write", "@builtin"]),
                  "grep": ("grep", ["read", "@builtin"]), "glob": ("glob", ["read", "@builtin"]),
                  "web_fetch": ("web_fetch", ["web", "@builtin"]),
                  "web_search": ("web_search", ["web", "@builtin"]),
                  "use_subagent": ("subagent", ["subagent", "@builtin"]),
                  "code": ("code", ["read", "@builtin"])}
        canonical = _canonical(tool)
        hook_name, tags = native.get(canonical, (canonical, []))
        if canonical.startswith("@") and "/" in canonical:
            tags = [canonical, canonical.split("/", 1)[0], "@mcp"]
        tool_input = dict(arguments)
        if canonical == "fs_write":
            tool_input.setdefault("command", "create")
        envelope = {"hook_event_name": event, "tool_name": hook_name,
                    "tool_tags": tags, "runtime_tool_name": canonical,
                    "tool_input": tool_input, "tool_response": result,
                    "cwd": str(self.cwd)}
        if event == "stop":
            envelope["assistant_response"] = result
        elif event == "userPromptSubmit":
            envelope["prompt"] = arguments.get("prompt", "")
        payload = json.dumps(envelope, ensure_ascii=False).encode()
        if len(payload) > 262144:
            raise PolicyError("Hook input exceeds 256 KiB")
        for entry in entries:
            argv = shell_argv(entry["command"])
            if self.read_only:
                argv = read_only_argv(argv)
            process = await spawn(*argv, cwd=self.cwd, env=tool_env(),
                         stdin=asyncio.subprocess.PIPE, stdout=asyncio.subprocess.PIPE,
                         stderr=asyncio.subprocess.PIPE)
            async def read_bounded(stream):
                chunks = []
                size = 0
                while chunk := await stream.read(8192):
                    size += len(chunk)
                    if size > _MAX_HOOK_BYTES:
                        raise PolicyError(f"{event} hook exceeded the 64 KiB output limit")
                    chunks.append(chunk)
                return b"".join(chunks)

            assert process.stdin and process.stdout and process.stderr
            readers = [asyncio.create_task(read_bounded(process.stdout)), asyncio.create_task(read_bounded(process.stderr))]
            try:
                try:
                    process.stdin.write(payload)
                    await process.stdin.drain()
                except (BrokenPipeError, ConnectionResetError):
                    pass  # Hooks may intentionally exit without consuming stdin.
                finally:
                    process.stdin.close()
                stdout, stderr, _ = await asyncio.wait_for(asyncio.gather(*readers, process.wait()), entry["timeout_ms"] / 1000)
            except (TimeoutError, asyncio.CancelledError, PolicyError) as error:
                await terminate_tree(process)
                for reader in readers:
                    reader.cancel()
                await asyncio.gather(*readers, return_exceptions=True)
                if isinstance(error, asyncio.CancelledError):
                    raise
                if isinstance(error, PolicyError):
                    raise
                raise PolicyError(f"{event} hook timed out or was cancelled; operation refused") from None
            finally:
                await terminate_tree(process)
                for reader in readers:
                    if not reader.done():
                        reader.cancel()
                await asyncio.gather(*readers, return_exceptions=True)
            if len(stdout) + len(stderr) > _MAX_HOOK_BYTES:
                raise PolicyError(f"{event} hook exceeded the 64 KiB output limit")
            if process.returncode != 0:
                # The common runtime intentionally fails closed for every nonzero
                # status, stricter than Kiro CLI's exit-2-only blocking convention.
                raise PolicyError(f"{event} hook exited {process.returncode}; operation refused")
