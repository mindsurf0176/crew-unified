# Crew Unified

Keep Kiro Crew settings and tools while OpenCodex connects your models.

Crew Unified is an independent **source alpha** for Kiro Crew. The common runtime
owns tools, hooks, approvals and read-only behavior; model connectors return
validated decisions. The first integration targets Kiro Crew **0.13.1** on macOS.
Native Windows dashboard/CLI support is available; see [Windows setup and limits](docs/windows.md).
The recommended connection layer is [OpenCodex](https://github.com/lidge-jun/opencodex).
Crew Unified remains responsible for agent execution and policy. Direct transports
are optional diagnostic paths. This is not an official Kiro or OpenCodex product.

## Install an isolated Crew environment

With [uv](https://docs.astral.sh/uv/) installed:

```sh
uvx --python 3.12 --from git+https://github.com/mindsurf0176/crew-unified.git crew-unified setup --root /your/development/crew-unified --model openai-api/your-model --install
```

Setup fetches the pinned source, applies the bundled patch, builds the frontend,
checks the OS sandbox and prepares a separate home with reversible settings.
For Codex login add `--build-codex`, or select your inference-only executable with
`--codex-bin`. Existing Rust/Python/Node prerequisites are documented in the
[installation and removal guide](docs/install.md). Windows complete-host setup
uses the [WSL2 wrapper](docs/windows.md); the native management UI remains available.

## Local connection dashboard

```sh
uv run crew-unified dashboard
```

The command opens an owner-only startup page and then your local dashboard. Add a
local OpenCodex connection, select a qualified provider/model, preview the changes,
and explicitly apply them to a Unified Crew installation. Test a connection with
one confirmed model request, inspect private request/token records and answer
confirmation-required hooks in the dashboard. The Star on
GitHub button opens this repository; you decide whether to star it.

![Crew Unified local dashboard](assets/dashboard.png)

*Shown with sample connection data. Local checks are separate from live account access.*

See [dashboard setup and behavior](docs/dashboard.md). This is a local management
surface, not a hosted proxy or automatic installer for unpatched Crew.

## Try the package

Python 3.12 or newer is required. From this source checkout:

```sh
python3 -m venv .venv
.venv/bin/python -m pip install .
.venv/bin/crew-unified providers
.venv/bin/crew-unified doctor --json
```

`doctor` checks local prerequisites. It does not log in, inspect token contents,
contact providers or run inference. A configured connection can still fail live
because of credentials, organization policy, model entitlement or quota.

Installing this package alone does **not** add the harness to an unpatched Crew.
Follow [the pinned Crew integration](integrations/kiro-crew/README.md) to prepare
a separate source checkout. The signed desktop app is not replaced. The package
keeps the `kiro-unified` ACP executable expected by that integration; the
`cru` is the short terminal command; `crew-unified` remains available.

```sh
cru opencodex prepare --port 10110
cru opencodex start  # foreground; use another terminal for the commands below
cru login           # OpenCodex dashboard; complete provider sign-in yourself
cru status          # local connection state; no inference
cru models          # local proxy model catalog; no inference
cru dashboard
```

See [OpenCodex setup, account boundaries and rollback](docs/opencodex.md).
The prepared profile uses a fresh private home, keeps ordinary Codex settings
separate, and does not import existing provider credentials.

## Choose a connection

Keep **Agent Harness = Kiro Unified** and change the model connection.

| Connection | Authentication | Current evidence |
| --- | --- | --- |
| `opencodex/<provider>/<model-id>` | Provider login managed by isolated OpenCodex | Recommended transport; bounded synthetic protocol tests, account-specific acceptance required |
| `codex-login/auto` | Official Codex/ChatGPT login + patched inference-only executable | Live-tested on a maintainer installation |
| `claude-login/auto` | Official Claude CLI login | Transport-tested; live organization restriction observed |
| `antigravity-oauth/<gemini-model-id>` | Separate Crew Google OAuth; direct HTTP | Experimental transport; model access and consumer-plan support unverified |
| `gemini-login/auto` | Official Gemini CLI OAuth, CLI 0.46.0 | Transport-tested; live login pending |
| `openai-api/<model-id>` | `OPENAI_API_KEY` or Crew vault reference | Request/response tests; no public live-provider certification |
| `anthropic-api/<model-id>` | `ANTHROPIC_API_KEY` or Crew vault reference | Request/response tests; no public live-provider certification |
| `gemini-api/<model-id>` | `GEMINI_API_KEY` / `GOOGLE_API_KEY` or Crew vault reference | Request/response tests; no public live-provider certification |

Add explicit model IDs in Crew's `agent.unified_models`. Existing keys can be
referenced through `agent.unified_env`; values must be `secret://` vault references.
Do not paste keys into a committed configuration. A login route never silently
switches to API billing or another provider.

Codex login deliberately refuses the ordinary Codex executable. Build the
[pinned inference-only adapter](docs/codex-build.md) and set
`KIRO_CODEX_INFERENCE_BIN` to that executable. No patched binaries are published
with this source alpha.

## What is shared

JSON/Markdown agent definitions, declared resources, supported Kiro tool settings,
command hooks, Crew approvals, MCP calls, read-only Side Chat, model changes,
session restore, compact, steer and cancellation use the common execution path.
Reasoning effort is passed only where the selected connector supports it.
Host-owned persistence keeps saved state outside the tool runtime's writable area.

This is not a claim of complete KAS parity. Image input is supported on the three APIs, Codex and Claude login transports.
Named permission policies use an explicit private host catalog; command, agent and
confirmation-required hooks share the same policy. Unsupported Gemini CLI image
loading and opaque KAS presets are refused explicitly. Unknown restrictive
settings fail explicitly. See the [support matrix](docs/support-matrix.md).

The experimental direct Google OAuth route uses a separate Crew sign-in and the
public compatibility registration observed in OpenCodex. It does not run `agy`,
import another app's login, execute provider-native tools, rotate accounts or
silently enable Gemini API billing. Google may refuse the account/client; transport
support is not Google approval or consumer subscription entitlement. See [Antigravity compatibility](docs/antigravity.md).

[Image and policy coverage](docs/parity.md) · [Connection tests and activity](docs/observability.md)

## Reference and development

OpenCodex is the product reference for short onboarding, provider/model selection,
read-only diagnostics and reversible integration. Its proxy architecture is not
used here; no OpenCodex code or assets are bundled.
[Reference notes](docs/opencodex-reference.md) · [Product plan](docs/product.md)

```sh
uv sync --python 3.12
uv run pytest
uv run python scripts/check-public-tree.py
uv build
```

Tests use synthetic credentials and mocked transports. They do not prove live
provider entitlement or a fresh desktop installation. Release evidence and open
requirements are tracked in [the release checklist](docs/release.md). See [local verification](docs/verification.md).

Apache-2.0. See [LICENSE](LICENSE), [NOTICE](NOTICE) and [third-party notices](third_party/).
