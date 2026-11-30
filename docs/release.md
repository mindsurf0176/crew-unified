# Source alpha release gate

Prepared locally:

- Runtime source, Python package metadata, Apache license and upstream notices.
- Read-only provider diagnostics and a precise support matrix.
- Pinned source patch integration instead of a copied signed desktop app.
- Synthetic tests and a public-source validator.

Before public alpha:

- [x] Review the initial alpha commit and exported archive.
- [x] Run package installation and source patch preparation in separate clean directories.
- [x] Confirm host-owned persistence roundtrip, Side Chat ceiling and cross-binding refusal in synthetic protocol/host tests.
- [x] Confirm the package includes runtime files and legal notices.
- [x] User approved mindsurf0176/crew-unified; initial source alpha d17d9dd is public.

Before installation beta:

- [x] Fresh isolated macOS source installation and removal, preserving unrelated/later settings.
- [ ] Signed desktop installation and Windows/WSL GUI acceptance.
- [x] Reproduce the pinned Codex macOS source build and verify live text/image inference.
- [x] Initialize a fresh isolated Crew gateway session and verify a real Codex file-read response.
- [ ] Reproduce Linux/Windows Codex builds and record platform artifact manifests.
- [ ] Verify live authorized Claude/Gemini/API routes; no key is issued by tests.
- [ ] Record a real supported-app walkthrough; do not substitute screenshots of mock UI.

GitHub Actions runs local tests and artifact checks; it performs no paid inference
and needs no model credentials. Wheel/sdist build is not PyPI publication. Public
GitHub creation, package uploads and releases are separate explicit operations.

Windows alpha 0.1.0a3 adds native management, private storage and transports with
Windows CI. It does not bypass the pinned host's missing Windows OS sandbox.
Windows/WSL desktop walkthroughs and live-account acceptance remain beta gates.

Alpha 0.1.0a4 adds one-command isolated source setup, optional pinned Codex build,
field-preserving rollback, native image inputs, additional bounded hooks, explicit
owner confirmation, connection probes and private metadata-only request activity.
Antigravity subscription inference is blocked until a complete inference-only
interface is verified; SDK API billing is never substituted for that login.


Alpha 0.1.0a5 adds `cru`, separate Google OAuth, an explicitly experimental
direct transport, and login-generation isolation. The official CLI's limitation
above still applies. Direct OAuth login succeeded locally, but the service
initially returned no project after setup. The subsequent explicitly selected
OpenCodex-compatible wire profile passed one Gemini model text and common-runtime
file-read/approval check; other model/host acceptance remains a release gate.
