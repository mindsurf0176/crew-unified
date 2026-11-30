# OpenCodex reference

Reviewed 2026-11-30: [lidge-jun/opencodex](https://github.com/lidge-jun/opencodex),
[README](https://github.com/lidge-jun/opencodex/blob/dev/README.md),
[CLI reference](https://opencodex.me/reference/cli/),
[installation behavior](https://github.com/lidge-jun/opencodex/blob/dev/AGENTS_INSTALL.md).
These are source/documentation observations, not a fresh live OpenCodex test.

| Documented OpenCodex pattern | Crew Unified decision |
| --- | --- |
| Short install/start path with progressive detail | Package CLI first; source integration instructions are explicit |
| `provider/model` routing | Explicit connection IDs and no hidden fallback |
| `doctor`, `health`, `ready` distinguish conditions | Local doctor reports prerequisites separately from live readiness |
| Managed client integrations and restore/uninstall | Version-pinned patch workflow; reversible desktop changes need fresh proof |
| Platform/adapter compatibility matrix | Small honest support matrix with evidence labels |
| Checksums beside releases | Patch hashes now; build artifact manifests before any binary release |
| Clear disk footprint/install notes | Document every project-owned path and keep real credentials separate |

OpenCodex translates client inference protocols through a local gateway.
Crew Unified owns one tool/policy runtime and treats model connections as
inference-only. We adopt the product flow without copying the proxy or account
management design. OpenCodex is MIT-licensed, and its public installed-app OAuth metadata is attributed in NOTICE and
third_party/opencodex. No OpenCodex proxy implementation or artwork is bundled.
