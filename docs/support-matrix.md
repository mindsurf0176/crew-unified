# Support and evidence

Full isolated host target: Kiro Crew 0.13.1, Python 3.12+, macOS with Crew's OS sandbox.
Windows supports the native dashboard, CLI/API connection management, private
storage, diagnostics and ACP/provider/MCP transports. The full upstream Crew
harness has no native Windows OS sandbox; its preflight remains enforced. Use
WSL2 with a working Linux Crew sandbox for that deployment, subject to manual
acceptance. Read-only shell hooks fail closed without the supported macOS sandbox.
See [Windows setup and limits](windows.md).

| Behavior | Implemented | Evidence |
| --- | --- | --- |
| Direct CLI/API connections | First-class explicit choice | Connector-specific transport tests and live evidence below; OpenCodex is not required |
| Existing OpenCodex inference layer | Equal optional choice, explicit qualified model | Loopback Responses/actions, isolation and lifecycle fixture tests; live provider acceptance remains account-specific |
| Registry tool search / inline subagents | Yes | Only already-authorized tools and mounted Core; explicit backend/model pins, dual permission checks |
| JSON/Markdown agent + declared resources | Yes | Runtime tests, isolated host fixtures |
| Native tools + MCP policy and approvals | Yes | Runtime/host tests; human consent waits for an answer/cancel/disconnect without the inference RPC deadline; maintainer live Core and local-context calls |
| Command hooks and lifecycle events | Supported forms | Runtime/host tests; not every Kiro hook type |
| Conductor template-worker connection inheritance | Yes | Trusted parent backend/model/effort persisted at creation; explicit child choices preserved; host regression tests |
| Inference sandbox / Crew executor distinction | Yes | Actual executor mode described without changing sandbox or read-only enforcement |
| Read-only Side Chat ceiling | Yes | Runtime/host regression tests |
| Compact, steer, cancel, model switch | Yes | Protocol tests and isolated host fixtures |
| Host-owned saved sessions | Product hardening | Must pass broker binding/isolation tests and isolated host checks |
| Reasoning override | Connector-specific | Codex/Claude/OpenAI/Anthropic supported levels; Gemini override not offered |
| Image input | API3, Codex and Claude login | Native transport tests; fresh pinned Codex live color-image acceptance |
| Named permission policies | Explicit private catalog | Trusted host expansion; unknown opaque KAS presets refused |
| Agent / confirmation hooks | Yes | Bounded same-policy nested Engine; owner-authenticated one-shot approval queue |
| Direct Google OAuth | Experimental | Separate Crew login + bounded HTTP transport; entitlement remains unverified |
| Automatic isolated source installation | Yes | Real install/removal, OS preflight and fresh gateway Codex file-read conversation |
| Signed desktop installation / complete Windows host | Not certified | Isolated source installer; Windows uses WSL2 with mandatory sandbox preflight |

Live checks from a maintainer installation validate a specific account, model,
platform and build. They do not certify another user's entitlement. CLI version
and credential presence are local diagnostics, not live authentication checks.
No connector silently routes around a missing credential or denied organization.

## Local connection dashboard

Version0.1.0a2 adds an owner-authenticated loopback dashboard, provider connection
profiles, equal Direct connection / Existing OpenCodex onboarding, CLI sign-in
launch, write-only Crew Vault keys, model selection,
read-only local diagnostics and explicit preview/apply for an existing Unified
Crew installation. Browser flows are verified with synthetic profiles; current
Crew detection is verified read-only. No new live-provider certification is implied.

Version 0.1.0a4 adds explicit live connection tests, private bounded request/token
metadata, isolated setup/rollback, optional pinned Codex build, image input and
additional command/agent/confirmation hooks. See [parity](parity.md),
[installation](install.md) and [Antigravity limits](antigravity.md).

The connection-method selector does not change CLI shortcuts, authentication stores
or existing route IDs. New profiles require an explicit method and, for direct
connections, an explicit provider. Existing profile edits restore their saved
method, provider, authentication and model. Direct Google OAuth remains an
experimental optional diagnostic route, with no automatic fallback from either path.
