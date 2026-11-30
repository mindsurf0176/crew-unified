# Product direction

Working name: Crew Unified. First release: a Kiro Crew integration source alpha.

The product promise is stable agent configuration across model connections:
select a connection, keep the same hooks, tools, approvals and read-only policy.
A different model does not become a different tool runtime. The first audience is
Crew users who already have a Codex, Claude or Gemini login or API credential.

## First usable release

- One package with a discoverable CLI, a provider catalog and read-only diagnostics.
- Source-pinned Crew and Codex patch kits with hashes and upstream attribution.
- Portable paths and Python installation; no maintainer SSD, app-bundled Python,
  personal wiki, account, session transcript or private MCP registration required.
- A clear support matrix separating implemented behavior, tested transport and
  live-provider evidence.
- An isolated install demonstration with rollback before advertising one-step
  desktop installation.

## Milestones

1. Source alpha: package, CLI, patch kits, tests and public-source validation.
2. Installation beta: fresh supported-machine setup, complete rollback, version
   compatibility errors and maintainer-independent reproduction.
3. Provider beta: live authorized Claude/Gemini/API checks and cancellation,
   tools, hooks and Side Chat acceptance against each route.
4. Feature expansion: image attachments, more Kiro policy forms and additional
   inference connections behind the same runtime contract.

The first scope is Crew integration. A standalone host can be explored later
without replacing the policy/connector boundary. No remote proxy, account pool,
billing service, automatic provider fallback or new desktop dashboard is required
for the first release.

## Product measures

Track setup completion, time to the first approved Crew tool call, successful
model switching with unchanged policy, recovery from expired credentials and
clean integration rollback. Stars and model-list size are not execution proof.

The initial source alpha is public at https://github.com/mindsurf0176/crew-unified.
No registry package or signed binary release has been published. The local connection
dashboard is available, using the same common execution contract. Windows native
management and transport support keep the same policies; full host isolation
remains subject to the upstream platform sandbox.


## Recommended connection architecture

Kiro Crew → Crew Unified policy executor → isolated local OpenCodex → explicit model.
OpenCodex owns provider authentication and wire compatibility. Crew owns tools,
hooks, approvals, agent settings and host integration. Direct transports remain
explicit optional diagnostic routes. Existing accounts are never imported during
profile preparation, and no fallback can be inferred from the adapter alone.
