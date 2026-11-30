# Internal contract

All model providers are inference-only. They return Action objects. Only the common Engine invokes tools, after Policy.check, preToolUse, and a Crew ACP approval. Side chats reject all non-read tool calls before hooks/approval/execution. Unknown tools, malformed model responses, or missing approval are errors, not implicit permissions.

Python 3.12+, asyncio. Package src/kiro_unified.

## providers.py
`class ProviderError(RuntimeError)`
`@dataclass(frozen=True) class Action: text: str = ""; tool: str | None = None; arguments: dict = field(default_factory=dict)`
`class Provider` exposes async `generate(messages: list[dict], tools: list[dict], *, model: str, cwd: str, effort: str = "") -> Action`. Messages are canonical {role: system/user/assistant/tool, content: str}; provider must not run tools.
`make_provider(route: str) -> Provider` for codex-login, claude-login, gemini-login, openai-api, anthropic-api, gemini-api. Key values from env only, never logs. Login uses official CLIs with native tool execution disabled (fail closed when unsupported). API uses official endpoints with native function declarations. Missing key gives actionable error, never silently changes provider. JSON Action schema is used for login inference. Model ids can be auto, otherwise forwarded unchanged to selected provider.

## policy.py
`PolicyError(RuntimeError)`
`@dataclass class AgentSpec: name: str; prompt: str; tools: list[str]; tools_settings: dict; hooks: dict; resources: list[str]; mcp_servers: dict` with optional source_path: str.
`load_spec(name: str, cwd: str, *, home: str | None=None) -> AgentSpec` reads project-nearest .kiro/agents and ~/.kiro/agents JSON or Markdown (safe YAML). Missing named spec raises. Name default may use empty builtins.
`class Policy(spec: AgentSpec, cwd: str, *, read_only: bool=False)` exposes `check(tool: str, arguments: dict) -> None`, `resources_text() -> str`, async `run_hook(event: str, tool: str, arguments: dict, *, result: str="") -> None`. check covers Kiro tool allowlist (@server/tool or @server), shell allow/deny Commands, fs_write allowedPaths/deniedPaths, read deniedPaths, web_fetch blocked, plus sensitive credential paths and read_only. Prehook nonzero denies; hooks run bounded with scrubbed env and cwd. Resource file:// globs injected deterministically and bounded, only declared files. parse is fail closed; never silently discard unsupported restrictive settings.

## engine.py / server.py (parent owned)
Common deterministic tool execution, MCP clients and protocol. Tools use Kiro names (execute_bash command, fs_read path, fs_write path/content, glob pattern, grep pattern/path, web_fetch url, code query/path (read-only source search), @server/tool args). `Engine` receives spec, Provider, Policy and async callback approval(tool,args)->bool. Model-specific code must never own a tool or bypass common policy.


## Codex decision wire

Codex login requests use CODEX_DECISION_SCHEMA with typed arguments_tree entries. JSON objects nest as {entries:[{key,value}]}; arrays and scalar values remain typed. Literal strings are never parsed as a second JSON document. Duplicate keys, invalid wire objects, nonfinite values and depth/node overflow are refused before canonical Action validation. Canonical stored history remains unchanged and is projected onto the selected wire schema at prompt creation. Claude/Gemini CLI retain their existing arguments_json protocol.

Only malformed serialization can receive one fresh inference within the original CLI time budget; no rejected decision reaches execution. Unknown tools, invalid tool arguments, policy refusals and transport failures do not receive a formatting retry. After decoding, parse_action still validates the offered tool identity and its original inputSchema.
