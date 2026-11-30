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
