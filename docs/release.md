# Source alpha release gate

Prepared locally:

- Runtime source, Python package metadata, Apache license and upstream notices.
- Read-only provider diagnostics and a precise support matrix.
- Pinned source patch integration instead of a copied signed desktop app.
- Synthetic tests and a public-source validator.

Before public alpha:

- [ ] Review the exact release commit and exported archive.
- [x] Run package installation and source patch preparation in separate clean directories.
- [x] Confirm host-owned persistence roundtrip, Side Chat ceiling and cross-binding refusal in synthetic protocol/host tests.
- [x] Confirm the package includes runtime files and legal notices.
- [ ] Choose the repository owner/name and approve the exact public artifact.

Before installation beta:

- [ ] Fresh supported-machine installation and removal, preserving unrelated Crew settings.
- [ ] Reproduce the Codex source build and record an artifact manifest per platform.
- [ ] Verify live authorized Claude/Gemini/API routes; no key is issued by tests.
- [ ] Record a real supported-app walkthrough; do not substitute screenshots of mock UI.

GitHub Actions runs local tests and artifact checks; it performs no paid inference
and needs no model credentials. Wheel/sdist build is not PyPI publication. Public
GitHub creation, package uploads and releases are separate explicit operations.
