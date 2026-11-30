# Optional OpenCodex connection

The dashboard offers **Direct connection** and **Existing OpenCodex** as equal
choices. Direct CLI/API connections do not require OpenCodex. This guide covers
the optional OpenCodex path for provider sign-in, model catalogs and inference.
The Crew executor retains tool selection, permissions, approvals, hooks, sessions
and Conductor integration. The proxy receives function schemas and returns a
validated decision. It is never given Crew's tool executor or approval callback.

## Reuse an existing OpenCodex proxy

An independently managed loopback proxy can be configured with:

```sh
cru opencodex configure --base-url http://127.0.0.1:PORT/v1 --api-key-stdin
```

Run or keep the existing proxy under its original OpenCodex profile; its provider logins stay there. No account export, token copy or new sign-in is needed. `cru login` opens the currently configured proxy, including an existing proxy chosen after a fresh profile was prepared. The owned `start`/`stop` commands refuse a mismatched profile instead of controlling an unrelated proxy.

Supply only that local proxy's key over stdin. Existing connection/profile files
are preserved; deliberate replacement needs `--replace`. Existing proxy routing
and account behavior remain that operator's responsibility.


## Optional fresh profile

Use this only if you want a new, separate OpenCodex profile. Existing proxy users
can keep their current account setup using the section above. Install OpenCodex
separately using its official instructions; no source or executable is bundled here.
Then run:

```sh
cru opencodex prepare --port 10110
cru opencodex start
```

Start runs in the foreground. In another terminal:

```sh
cru login
cru status --json
cru models --json
cru dashboard
```

`cru login` opens the dedicated OpenCodex dashboard; it does not log into an
upstream provider. Complete the desired provider flow yourself. Google Antigravity
has a third-party account restriction warning; only the account owner may accept
it. No risk, star, telemetry or credit-spend prompt is automatically accepted.

Use `--ocx-bin /absolute/path/to/ocx` if necessary and `--cache-home /absolute/cache`
to select a developer cache. The cache choice is retained for later starts.
The private runtime, HOME, CODEX_HOME, OPENCODEX_HOME, XDG config/data and owner
registry stay below Crew's protected `auth-store-staging`. This is a fresh account
profile: existing OpenCodex, native Codex, IDE and Crew OAuth tokens are not copied.
Ordinary Codex/Grok/Claude client integration is off in this dedicated profile.
Inherited agent/CI markers are preserved; agent-controlled startup cannot become
a human login by clearing detection variables.

## Explicit model and account choices

Choose `opencodex/openai/<native-model>` or another qualified provider/model ID
returned by the catalog. Bare aliases, auto, combo and policy selectors are
refused. OpenAI native bare catalog rows are explicitly qualified from their
`owned_by: openai` metadata; unrelated aliases are not guessed.

Preparation disables model/provider fallback, routing profiles, combos and
proactive OAuth failover. Keep only one intended account per provider in this
profile. OpenCodex can reactively choose another eligible account after quota
failure when several are added; that behavior cannot be disabled by Crew's
inference adapter. Do not claim account pinning from a response model label.
No key or account is silently replaced by a direct API billing connection.

The connection uses an owner-private, proxy-only key with the dedicated
`X-OpenCodex-API-Key` header. It is not an upstream API key. Only numeric loopback
HTTP origins are accepted, with no environment proxy or redirects. Inference has
bounded input/output/time and no automatic retry after uncertain delivery.
Only one function decision is accepted. Hosted tools and multiple decisions are
rejected before Crew executes anything. Unknown/all-zero usage remains unknown.
Reasoning overrides require matching model capability metadata.

## Separate experimental Google diagnostic path

The earlier direct Google transport is still available only through explicit
`cru antigravity login/status/models` and `antigravity-oauth/<model>` selection.
It is experimental and is never an automatic fallback for OpenCodex.

## Stop and restore

`cru opencodex stop` uses the official CLI with the same isolated profile and
owner registry. It does not stop an unrelated global OpenCodex service. To change
Crew back, explicitly choose a saved direct connection. Keep the private account
home unless you deliberately want to remove its login. Source integration and
configuration rollback retain later/unrelated settings as described in install.md.

## Verification scope

Transport/config/lifecycle tests use synthetic tokens, subprocesses and loopback
servers. Provider identity and live account entitlement require separate proof.
Do not infer all-model, all-hook or complete KAS compatibility from an HTTP 200.
