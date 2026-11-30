# Pinned Kiro Crew source integration

This is an **alpha source patch with a macOS isolated-host target**, not an installer for the signed desktop
application. It targets upstream KiroCrew **v0.13.1**, commit
`e9178c0de9e6e9ba30ac75d2bbf1c4f34788bb59`. The integration began from
`47fce48f`; this portable kit additionally removes workstation paths and brokers
session persistence through the host. It does not modify the running deployment.

Use a separate pristine checkout of the upstream commit. This kit never clones,
installs packages, changes Crew configuration, approves MCP launches, or restarts
an application automatically.

```sh
python3 scripts/prepare-crew.py /absolute/path/to/separate-KiroCrew
# Review the verified plan, then explicitly apply:
python3 scripts/prepare-crew.py /absolute/path/to/separate-KiroCrew --apply
```

The first command is read-only. Both refuse a wrong commit, dirty worktree,
modified patch checksum, known live source target, or failed `git apply --check`.
The active-target check covers the normal `live_target.json` and explicit
`KIROCREW_PROJECT_DIR`. It cannot discover every custom service setup: use a new
separate checkout, and do not point it at an installed/running checkout.

The command prints ordinary Python 3.12 venv/pip and npm build/stage commands.
It does **not** use the desktop app's bundled Python or distribute app binaries.
Python 3.12, Git, Node >=22.12, npm, upstream dependencies and a working provider
login/API entitlement remain prerequisites. A complete fresh-machine desktop
installation has not been verified. Frontend build output is not included.

## Host configuration after installation

Only after reviewing your source build, configure backend `unified` and select
route/model IDs. Login defaults are `codex-login/auto`, `claude-login/auto`, and
`gemini-login/auto`; API routes require explicit model IDs. Add API catalog entries
with `agent.unified_models` and map credential names to existing vault references
with `agent.unified_env`. Credentials remain in the host broker.

Before enabling this backend, add the Crew checkout, host Python environment,
imported `kiro_unified` source package, runtime executable environment and selected
inference-only Codex binary directory to `agent.sandbox_readonly_paths`. The
harness derives and refuses missing protections; it assumes no SSD, sibling
folder, machine UUID or app bundle. Protect the code/venvs of any host-shared MCP
servers too. Approve each actual shared MCP launch through Crew's existing UI;
this kit never blindly approves MCP processes or exposes credential directories.

## Persistence boundary

Brokered runtime sessions never read or write local state files. They use
`_kiro_unified/state/save` and `_kiro_unified/state/load`, echoing the ephemeral
`state_binding` supplied in the host's session metadata. The token is never saved
or sent to model inference. New starts tie it to one UUID; restores must match the
UUID Crew requested. The host validates cwd, current model/effort/mode, bounded
history, and the immutable Side Chat ceiling.

The host stores snapshots at
`KIROCREW_HOME/auth-store-staging/unified-sessions/<uuid>.json` using bounded JSON,
private directories/files, nofollow opens, hard-link refusal and atomic publish.
That directory is already hidden by Crew's existing credential mask, so agent
shells and file tools cannot edit saved state. No mask is removed and no write
exception inside the credential tree is granted to the runtime. Explicit
standalone mode retains local persistence and carries no full isolation claim.

## What to verify before using a desktop deployment

Run the pinned upstream harness/parity/fixture tests plus this project's synthetic
state/binding tests. Build and stage the SPA. Then verify a new session, Side Chat,
model/effort change, MCP tool approval, cancellation, eviction and restore in an
isolated Crew home. Keep existing app/config backups and a rollback path; this
prepare command does not perform a desktop cutover or prove its upgrade path.

## Notices

KiroCrew is third-party Apache-2.0 software. Its original `LICENSE`, `NOTICE`, and
`THIRD-PARTY-NOTICES` are reproduced beside this document and remain unchanged in
the upstream checkout. The patch marks modified source through its diff and does
not grant rights to third-party trademarks, app binaries or separately licensed
bundled programs. This repository distributes a patch, not a repackaged desktop
application or upstream dependency bundle.

## Windows

The package/dashboard and private session storage support Windows. The pinned
upstream host has no native Windows OS sandbox for Unified, so sandbox preflight
continues to refuse that deployment. See [Windows setup and WSL2 guidance](../../docs/windows.md).
The prepare helper prints PowerShell-compatible bootstrap commands on Windows.
