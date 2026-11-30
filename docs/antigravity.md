# Direct Google OAuth connection (experimental)

`antigravity-oauth/<gemini-model-id>` uses a separate Crew Google login and direct
HTTP inference. It does not run the official CLI, import OpenCodex/IDE credentials,
rotate accounts or silently switch to Gemini API billing. Crew's common runtime
retains tools, policy, hooks, approvals and session state.

```sh
cru login
cru status
cru antigravity setup
cru models
cru dashboard
```

`crew-unified` is the equivalent long command. `cru login --no-browser` prints a
Google authorization link for manual opening **on the same machine**. Login waits
at most ten minutes. Old authorization links expire when their waiting command
ends. Finish both Google sign-in and app consent; browser sign-in alone does not
create a Crew credential. A successful callback says `Sign-in received` and the
CLI status then shows the Google-verified account email. Never paste a callback
URL, authorization code or token into a support chat.

## Public compatibility registration

The default named compatibility preset uses the public installed-app OAuth client
metadata observed in [OpenCodex](https://github.com/lidge-jun/opencodex/blob/5c350d013261e84fd1b2d965c5b08976a8b7da24/src/oauth/google-antigravity.ts).
Its MIT license is preserved under `third_party/opencodex`. These identify Google's
registered Antigravity desktop app, not a user's credentials and not Google
approval of Crew. Google consent screens therefore name **Google Antigravity**;
Crew is an unofficial compatibility integration. Google may show an application
origin/security warning. Review that warning yourself; this product does not
suppress it. Following the explicitly selected OpenCodex compatibility behavior,
the transport sends its pinned Antigravity IDE 2.5.5 User-Agent and project/setup
metadata, including the reference Windows/amd64 wire profile. This is protocol
compatibility metadata, not a claim that Crew is the official IDE or that Google
authorizes this integration. As in the pinned reference, model discovery and
matching Gemini 4 codename requests use the CLI 1.3.4 Darwin/arm64 profile; other
requests use the IDE profile. The request body uses `userAgent: antigravity`.

PKCE, per-attempt state, an exact loopback callback and the expected Google issuer
are verified. Google userinfo verifies the selected email. Only Crew-owned tokens
are refreshed, under a process lock, in
`KIROCREW_HOME/auth-store-staging/crew-unified-google`. Tokens never enter browser
storage, model prompts or command arguments. Later registration/logout changes
invalidate an in-flight sign-in instead of being overwritten by it. Model requests
and cached projects are bound to one login generation; switching accounts also
invalidates prior connection-test badges. Unknown
latency/usage is not invented.

For an independently registered desktop app, configure its downloaded JSON:

```sh
cru antigravity configure --client-config /path/to/desktop-client.json
cru login
```

Only Google's fixed OAuth endpoints are accepted. Existing public client metadata
can also be explicitly overridden with `CREW_UNIFIED_GOOGLE_CLIENT_ID` and
`CREW_UNIFIED_GOOGLE_CLIENT_SECRET`; host runtime spawn scrubs the secret variable.

## Model requests

The broker queries an existing Code Assist project and sends bounded requests to
fixed Google endpoints. If none exists, the explicit `cru antigravity setup`
command can enroll the returned default `free-tier` or `standard-tier` service
and wait up to 120 seconds. Normal model/catalog requests never enroll an account.
Setup makes no Billing API call and never selects an unreturned or paid tier.
No request follows redirects, retries a suspended account, selects a different
account or reuses another app's credentials. Direct model function calls are parsed into
validated common-runtime Actions; provider code has no executor/approval callback.

Select a Gemini ID returned by `cru models`; `auto` and third-party model IDs are
refused. Image input uses the common validated representation. Reasoning-effort
overrides are explicitly refused until their direct transport contract is verified.
A model list or normal end-of-turn does not prove a successful model response:
service-disabled warnings are failures, including a fixed `account_disabled`
activity receipt. Missing existing projects return `project_required`.

## Provider support and verification limits

The [official FAQ](https://antigravity.google/docs/faq/) says consumer plans do not
support third-party coding-agent wrappers or third-party access with the login.
The experimental transport does not remove those restrictions or establish a
user's entitlement. Separate Gemini API connections require explicit setup and
are never selected as a fallback.

Synthetic tests cover OAuth callbacks (including Google's issuer parameter),
state/PKCE/identity checks, token refresh and concurrent registration/logout,
request/response bounds, images, function decisions, cancellation and sanitized
account errors. Live login/inference evidence is recorded separately in
[verification](verification.md). Signed-in model catalogs, source tests and
successful package builds alone do not certify live model access.
