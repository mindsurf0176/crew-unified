# Contributing

Use Python3.12+ and `uv sync`. Run `uv run pytest`,
`uv run python scripts/check-public-tree.py`, then `uv build`.

Use temporary homes and synthetic fixtures. Never commit real credentials,
account identifiers, session exports, local installation paths or inference logs.
Keep connector code inference-only. Changes to policy must include a meaningful
negative test. Keep the support matrix honest about live-provider evidence.

Upstream adaptations are source patches with pinned base commits, checksums,
modification notes and preserved licenses. Rebase them in an isolated checkout;
never patch a running installation.
