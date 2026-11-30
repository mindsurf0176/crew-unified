# Common-runtime input and policy coverage

The common runtime retains tool selection, approvals, hooks, read-only ceilings
and session state across model changes. Transport support does not prove account
entitlement or native KAS feature parity.

Managed MCP servers run through Crew's host broker, outside the common runtime's
credential mask. Setup configures their Routed Servers entries without enabling
backend sharing or granting tools. The agent allowlist and identity-bound server
checks still apply. A directly launched Core/cron entry is refused during host
projection with an actionable routing error: its tool listing initializes the
host audit trust store, which is intentionally inaccessible inside the runtime.
Global MCP settings and their generated agent copies are unavailable to model
tools and hooks. The OS mask and common path policy cover the original registry,
private `agents` and `mates/agents` directories, and resolved spec links. The host
reads and projects definitions before entering this boundary.

## Image input

ACP `session/prompt` accepts inline `image` blocks with `mimeType` and base64
`data`, alongside text and embedded text resources. Canonical history keeps text
in `content` and images in an optional `images` array. Only user messages carry
images. The host validates the same representation at inference and persistence
boundaries; images survive save/load and reach the compaction model as images.

| Connection | Image transport |
| --- | --- |
| OpenAI API | Responses `input_image` data URLs |
| Anthropic API | Messages base64 `image` blocks |
| Gemini API | `inlineData` parts |
| Codex login | Private temporary image files through the inference-only executable's advertised `--image` option |
| Claude login | Inline user image blocks through advertised `--input-format stream-json`; no native tools/MCP/hooks are enabled |
| Gemini login | Explicit refusal: the pinned CLI's empty-tools image loading contract is not verified |

Choose an image-capable model explicitly. A provider can reject a model without
vision support; no image is silently discarded and no API billing route is
selected automatically. Remote image URLs and implicit image-path reads are not
accepted. PNG, JPEG, GIF and WebP headers/base64 are validated; providers perform
actual decoding. Retained context supports at most four images totaling 1 MiB
of decoded bytes and 1.5 MB of canonical messages. Resize images or compact
before exceeding these bounds. Existing host frame/state size limits remain.

References: [OpenAI image input](https://developers.openai.com/api/docs/guides/images-vision),
[Anthropic vision](https://platform.claude.com/docs/en/build-with-claude/vision),
[Gemini inline images](https://ai.google.dev/gemini-api/docs/image-understanding),
[Claude CLI input formats](https://code.claude.com/docs/en/cli-reference).

## Named permission policies

The pinned Kiro Crew projection itself refuses opaque KAS backend preset names:
their definitions live inside the backend rather than the host's visible rules.
Crew Unified expands named policies only from an explicit private host catalog:

```json
{
  "schema": 1,
  "policies": {
    "read-only-project": {
      "rules": [
        {"capability": "fs_write", "effect": "deny"},
        {"capability": "shell", "effect": "deny"}
      ]
    }
  }
}
```

The file lives at
`KIROCREW_HOME/auth-store-staging/unified-permission-policies.json`. It must meet
the same private-owner/DACL and no-link checks as session state; an inherited or
broadly readable file is refused. The host expands
`permissions.policies: ["read-only-project"]` before giving the agent definition
to the runtime. Every referenced ID must exist, catalog entries contain explicit
rules only, and the expanded rule count remains bounded. Unknown preset IDs,
recursive references, unreadable catalogs and unsupported restrictions fail.

Deny rules prevail. An allow never adds tools beyond the declared tool allowlist,
removes the Side Chat ceiling or skips Crew approval. Catalog definitions must
be supplied by the operator; this product does not invent equivalents for KAS's
internal presets or accept definitions from a model response.

## Command hook events

Both event-object and command-document forms support `preToolUse`, `postToolUse`,
`userPromptSubmit`, `agentSpawn`, `stop`, `sessionEnd`, `preTaskExec`, `postTaskExec`,
`postFileCreate`, `postFileSave` and `manual`. Task events cover the Bash tool;
file events distinguish create from overwrite in the common file writer. Session
end fires once for a started session and never prevents MCP cleanup on failure.
Manual hooks require an explicit `session/run_hook` ACP request with only the
session ID, and run the configured commands rather than caller-provided code.

The usual Kiro tool policy, prehook denial, approval and bounded/scrubbed process
execution still apply. Read-only shell hooks require the supported OS sandbox.
Agent-action documents use the exact `{"type":"agent","prompt":"..."}` form.
They run a nested common Engine with the same model, policy, read-only ceiling,
offered tools and host approval callback. Hook recursion is disabled, MCP clients
are reused, and each action is bounded to eight decisions and at most 60 seconds.
A turn admits at most eight agent-hook actions. Results are conversation data,
never new permission grants.

`confirm: true` requires explicit owner approval in the local dashboard. The host
looks up the exact normalized hook entry from its registered session, queues a
private nonce/digest-bound confirmation for at most 60 seconds and waits for an
owner-authenticated approve/reject API action. Generic Crew auto-approval, reading
the pending list, missing dashboard support or timeout cannot approve it. Cancelled
requests are removed. Mixed command/agent events send only the selected configured command index to
the host. Confirmation permits are consumed once before execution and bound to
the exact action and current broker generation. Caller command text, replay and
configuration substitution are refused. The host runs command hooks outside the
already-sandboxed runtime so a read-only seatbelt can be established correctly.
Script hooks still use the read-only OS sandbox where required. The queue lives under the existing credential mask; a full isolated
Crew host is required for its agent/process boundary.

Post-file-delete events without a corresponding native delete operation and
unknown hook semantics remain explicitly unsupported.

## Evidence

Tests exercise native API image request bodies, Codex private attachment cleanup,
Claude structured input with native tools disabled, invalid image refusal,
image save/load, host catalog expansion and denial, additional command events,
actual usage metadata and sanitized provider error codes. These tests use fake
providers and temporary homes. Actual model vision quality and authorized
provider requests remain separate live acceptance checks.
