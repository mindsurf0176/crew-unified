# Upstream source adaptations

Crew Unified is an independent modification, not an upstream release.

- KiroCrew v0.13.1: adds the Unified harness, model connection catalog, host-owned
  inference/hook/session-state brokers, config projection, read-only side-session
  integration and frontend labels. A source patch is distributed; the full signed
  application is not copied. The integration manifest pins base and patch hash.
- OpenAI Codex rust-v0.172.0: adds an explicit inference-only execution mode and
  removes native/MCP/dynamic/hosted tool access for that mode. Unused V8 workspace
  members and corresponding lock entries are removed from the isolated build.
  The public preparation helper does not build or authenticate automatically.
- KiroCrew bounded command parser: the leaf stdlib module is vendored unchanged
  under src/kiro_unified/_vendor, with its source hash in upstreams.json.

Preserved Apache LICENSE/NOTICE files are under third_party/. Integration-specific
upstream notices are under integrations/kiro-crew/. OpenCodex is an onboarding and
diagnostics reference; no OpenCodex implementation or artwork is bundled.
