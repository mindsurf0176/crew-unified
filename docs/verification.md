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

This productization did not run model inference, log in, provision credentials,
replace a signed desktop app, change the working installation, or publish a
repository/package. A fresh full Crew desktop bootstrap and per-provider live
acceptance remain beta release work. Existing maintainer live Codex evidence
comes from the predecessor integration, not a newly certified public install.
