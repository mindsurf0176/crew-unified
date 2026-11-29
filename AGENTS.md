# Crew Unified

This is an isolated public-product checkout. Never edit or restart an installed
Crew gateway as part of tests. Never read credentials or real session transcripts
for fixtures. Tests use synthetic data, temporary homes and mocked providers.

The common runtime owns tools, hooks and policy. Providers return validated
Actions; they must never execute tools or silently change provider or credential
mode. Unsupported restrictive settings fail explicitly.

Keep runtime changes and support-matrix documentation together. Use source-pinned
patches for upstream integrations, preserve Apache notices, and verify a clean
base before applying them. Do not claim transport tests prove live entitlement.

No remote publication, package upload or inference request is implicit in tests.
