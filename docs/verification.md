# Local alpha verification — 2026-11-30

- 227 local tests passed, including provider transport, runtime policy, real
  JSON-RPC, CLI diagnostics, source preparation, host state bindings, dormant
  snapshot overwrite refusal, symlink/hard-link refusal and cancellation tests.
- Independent source review found a dormant UUID overwrite path. Atomic
  no-replace first publication and host-only persistence ownership fixed it;
  released-registry, restarted-registry and destination-race regressions passed.
  The targeted rereview found no remaining blocker.
- The shipped Codex patch applied to its exact upstream base commit in a
  separate checkout. The public Crew prepare command both checked and applied
  its patch against exact v0.13.1 in an isolated checkout.
- Wheel and sdist were built. A separate environment installed the wheel and
  ran CLI help and the packaged bounded command policy successfully.
- Public-source/artifact rules check personal paths, key-like values, private
  files, source checksums and legal notices without printing matched values.

The initial source alpha was published to GitHub. This verification did not run
model inference, log in, provision credentials, replace a signed desktop app,
change the working installation or upload a package. A fresh full Crew desktop bootstrap and per-provider live
acceptance remain beta release work. Existing maintainer live Codex evidence
comes from the predecessor integration, not a newly certified public install.

## Dashboard alpha 0.1.0a2

The full local suite passes 256 tests. Browser checks at 1440px and 390px cover
connection creation (including a blank optional name), selection, preview,
synthetic apply, diagnostics, key clearing, escaped labels and GitHub link target.
A second loopback origin has no dashboard sessionStorage entry and receives no
Authorization credential. Dashboard auth uses no cookies. Owner bootstrap and
reload are exercised without live user authentication/config writes.

The built 0.1.0a2 wheel was installed in a separate environment. Its CLI, packaged
static assets, anonymous-access refusal, one-time bootstrap and authenticated API
were checked. An isolated Chrome profile also followed the actual private startup
file into the CLI dashboard. No live provider calls or user configuration writes
were made.

## Windows alpha 0.1.0a3

Native Windows support covers dashboard startup, connection profiles, private
DACL-backed storage, Unicode paths, stdio ACP, provider/MCP subprocess trees and
Bash command semantics. Windows-only tests exercise real DACL/junction handling,
no-delete-sharing ancestor handles, Job Object cleanup, npm shim arguments and
credential alternate-stream refusal. A subprocess test follows the installed
CLI startup file through owner bootstrap into the authenticated state API.

The local macOS suite passes 269 tests with nine Windows-specific cases excluded.
The exact pinned Crew v0.13.1 patch was checked and applied in a fresh isolated
checkout. Wheel/sdist and public-source/artifact validation passed. Native Windows
CI passes 273 tests with five POSIX-specific cases excluded; its wheel/sdist and
public artifact checks also pass. [Three-platform workflow](https://github.com/mindsurf0176/crew-unified/actions/runs/46332903436). These results remain separate from GUI and live
provider acceptance. Upstream native Windows full-host isolation is unavailable,
and the Unified harness explicitly refuses that deployment. See [Windows](windows.md).

## Installation, parity and activity alpha 0.1.0a4

The isolated macOS source installation completed exact-source fetch, checked patch,
private venv/dependency installation, SPA build/stage, actual OS sandbox preflight
and authoritative locked configuration. Later settings edits survived real
rollback and launcher removal; credentials/source and modified launchers remained.
The final patch was applied and the installed product was refreshed for new hooks.

Fresh instances use a separate Kiro agent/settings home and do not import the
operator's global MCP registry by default. Explicit global reuse changes only
the read source. Synthetic checks against the actual patched Crew merge verify
that private generated agents stay separate. Actual OS sandbox checks deny reads
of the original registries and generated normal/crewmate agent copies, including
custom roots. Tool policy also denies these paths and declared file resources.

Fresh managed Core discovery exposed an integration error: starting it inside
the runtime tried to initialize the host's protected audit trust store. Managed
servers now use Crew's authenticated host broker; the runtime masks remain.
Setup journals individual broker fields and preserves later/unrelated edits.
Direct managed-server fallback receives an explicit host-routing error.
The broker socket uses a compact name inside the private home; setup checks the
platform's Unix socket byte limit before downloading/building. Existing explicit
socket choices and later owner edits remain protected by the rollback journal.

The final acceptance ran a fresh isolated Crew gateway through its real HTTP
chat/session endpoints, with the compact socket in the original deep install
path. Managed Core/cron/guide/mate discovery and session initialization succeeded.
The real Codex turn used `fs_read`; its final assistant response contained an
unpredictable file marker and the session returned to `running: false`. The owned
gateway was then stopped. This verifies a completed native-tool conversation,
not merely chat acceptance or a tool receipt. It does not claim a managed Core
tool invocation or a browser walkthrough of the Crew app. The working app/home
was not modified.

The pinned Codex build helper fetched, patched and compiled a new executable on
macOS. Its artifact manifest and upstream notices were generated locally. A real
text request succeeded and a generated red test image produced the expected color
without a provider tool call. An isolated common-runtime turn used the maintainer's
Codex login for write/read tools, approvals, command hook, restrictive path refusal,
session persistence/restore and read-only mode. This does not certify the other
providers, signed desktop installation or a complete Windows/WSL walkthrough.

Browser QA exercised connection-test success/failure, activity and first-connection
state at 1440/390 using synthetic profiles/bridges. The real private confirmation
queue was approved once through the authenticated browser UI; default/no-answer
remained denied. Activity excludes prompts, response bodies and credentials. Costs
are not estimated and unknown token fields remain unknown.

The official Antigravity catalog was queried separately without inference. Fresh
HOME isolation could not retain catalog access; no unsupported subscription
transport or API-key fallback was used. See [Antigravity](antigravity.md).

The initial a4 suite passed 363 tests, with 10 Windows-specific cases excluded. The three-OS
[workflow](https://github.com/mindsurf0176/crew-unified/actions/runs/46344548011)
passed tests, wheel/sdist builds and public artifact checks. Windows: 364 passed,
9 platform-specific cases excluded. WSL bootstrap uses a packaged wheel and does
not require locating the original source checkout; a real WSL2 desktop remains
unverified. New hook confirmation API checks include CSRF refusal and nonce hiding.

MCP isolation and host-routing hardening passes 390 local tests, with 10
Windows-specific cases excluded. The updated patch checks and applies against a
pristine pinned Crew source; 44 changed Python files compile. The rebuilt wheel
was separately installed and checked for its resource pin, private-home defaults,
protected agent-spec helper and installed-distribution repackaging. Public source
and wheel/sdist validation passed. Cross-platform checks run in the
[Source checks workflow](https://github.com/mindsurf0176/crew-unified/actions/workflows/ci.yml).

Subsequent Antigravity diagnostics distinguish a provider's service-disabled
warning from a successful model response, even if ACP ends the turn normally.
Only a fixed account-disabled activity code is retained; unknown latency and
usage remain unknown. A diagnostic receipt cannot register a provider route.
CLI 1.5.20's ACP metadata is not a verified complete native-tool ceiling, and the
official consumer-plan wrapper policy is documented separately. The local suite
passes 392 tests with 10 Windows-specific cases excluded after these changes.


## Separate Google OAuth alpha 0.1.0a5

Crew now owns its separate Google OAuth credential store. The default compatibility
registration uses public installed-app metadata attributed to OpenCodex. The
loopback callback validates Google's optional issuer as well as PKCE/state.
Atomic login-generation snapshots bind tokens, project cache writes and connection
test results to the same account. A custom dashboard home is used for its tests.

Local verification passed 522 tests, with 10 native Windows cases excluded.
Wheel/sdist builds, separate wheel installation and the installed `cru` entrypoint
passed. Public source and artifact checks passed. Browser screenshots at 1440/390
show the separate-login diagnostics using a synthetic account and isolated home;
they do not establish live Google model access.

One real separate Google login completed and verified the selected email.
The initial Crew-identity `loadCodeAssist` request returned no project. Explicit default standard-tier onboarding
returned `done: true` with an empty project object. No model inference was sent,
no account was rotated and no Billing API was called. The route remains
experimental; that initial attempt did not verify live model access.

Codex event handling now distinguishes completed decisions, terminal failures,
recoverable earlier notifications and forbidden native tools. Synthetic cases
cover error classification without storing remote error text. The original
reported live failure was not reproduced; these tests do not prove its cause.


The user then selected OpenCodex-compatible wire identity fields. With the
pinned IDE metadata and User-Agent, the same separate login successfully resolved
an existing project and fetched the Gemini catalog. A real `gemini-3.8-flash-low`
no-tool request returned the exact connection marker. A second isolated common
Engine conversation requested `fs_read`, passed the runtime approval callback,
and returned an unpredictable value from a synthetic file. This verifies that
model and that tool/approval path, not every model, hook, MCP server or the
installed Kiro desktop route. No account rotation or Billing API call was used.
