# Support and evidence

Supported first target: Kiro Crew0.13.1, Python3.12+, macOS with Crew's OS sandbox.
Linux and Windows are not certified by this alpha. In particular read-only hooks
fail closed without the supported OS sandbox.

| Behavior | Implemented | Evidence |
| --- | --- | --- |
| JSON/Markdown agent + declared resources | Yes | Runtime tests, isolated host fixtures |
| Native tools + MCP policy and approvals | Yes | Runtime/host tests; maintainer live Core and local-context calls |
| Command hooks and lifecycle events | Supported forms | Runtime/host tests; not every Kiro hook type |
| Read-only Side Chat ceiling | Yes | Runtime/host regression tests |
| Compact, steer, cancel, model switch | Yes | Protocol tests and isolated host fixtures |
| Host-owned saved sessions | Product hardening | Must pass broker binding/isolation tests and isolated host checks |
| Reasoning override | Connector-specific | Codex/Claude/OpenAI/Anthropic supported levels; Gemini override not offered |
| Image input | No | Text and embedded text context only |
| Arbitrary permission bundles or unknown restrictions | No | Explicit refusal |
| Unmodified stock Crew plugin install | No | Pinned host patch required |
| New-user one-step desktop install | Not certified | Fresh installation/rollback remains a release gate |

Live checks from a maintainer installation validate a specific account, model,
platform and build. They do not certify another user's entitlement. CLI version
and credential presence are local diagnostics, not live authentication checks.
No connector silently routes around a missing credential or denied organization.

## Local connection dashboard

Version0.1.0a2 adds an owner-authenticated loopback dashboard, provider connection
profiles, CLI sign-in launch, write-only Crew Vault keys, model selection,
read-only local diagnostics and explicit preview/apply for an existing Unified
Crew installation. Browser flows are verified with synthetic profiles; current
Crew detection is verified read-only. No new live-provider certification is implied.
