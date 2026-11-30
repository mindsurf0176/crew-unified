# Isolated installation and removal

`crew-unified setup` automates the pinned Crew source integration. It fetches the
exact upstream commit, checks and applies the bundled patch, creates a separate
Python environment, installs dependencies, builds/stages Crew's frontend and
writes reviewed model/runtime settings with a private rollback record. No manual
patch editing is needed. It leaves a signed desktop app and existing gateway
service alone.

Install this source checkout first with Python 3.12+. Git and Node 22.12+ with npm
must already be available. Choose a new dedicated directory; setup refuses an
existing nonempty root and never resets a dirty checkout.

```sh
python3 -m pip install .
crew-unified setup --root /your/development/crew-unified --model openai-api/your-model
# Inspect the read-only plan, then perform the same operation explicitly:
crew-unified setup --root /your/development/crew-unified --model openai-api/your-model --install
```

The plan performs no fetch, dependency install, config write or inference request.
`--install` downloads source/dependencies and builds the frontend. The selected
API model ID must be valid for your own account. Setup does not create or import
keys, log in, contact a model, or certify entitlement. Configure an existing API
key or official provider login explicitly after installation.

A Claude/Gemini CLI route can use `--model claude-login/auto` or
`--model gemini-login/auto`. The official CLI must separately satisfy the exact
inference-only options/version contract in the support matrix.

## Codex login

The ordinary Codex executable cannot replace the inference-only adapter.
Choose an already built artifact explicitly:

```sh
crew-unified setup --root /your/development/crew-unified \
  --model codex-login/auto --codex-bin /absolute/path/to/codex-inference --install
```

Or request the pinned source build as part of setup:

```sh
crew-unified setup --root /your/development/crew-unified \
  --model codex-login/auto --build-codex --install
```

The build option needs the pinned Rust toolchain, cargo/rustup and enough free
space already available. It fetches, patches, builds and records the Codex binary
inside the dedicated installation. It does not silently install a system
compiler, change a global Codex executable or fall back to another provider.
[Codex provenance and build details](codex-build.md).

## Start the new installation

On successful setup the result prints two launcher paths:

```sh
/your/development/crew-unified/bin/start-crew
/your/development/crew-unified/bin/dashboard
```

`start-crew` starts the isolated Crew gateway on an automatically selected free
port, so it can run beside an existing Crew gateway without taking its port. Its own first-run/account flow may
still need completion. `dashboard` opens Crew Unified connection management and
uses the newly installed host Python explicitly. Both retain the normal OS
sandbox and credential masks. API keys/login must be set up for that same new
environment; other account files are never copied automatically.

For a fresh dashboard, setup also adds and selects the requested model connection
without copying a key or claiming live verification. An existing profile file,
including an intentionally empty one, stays byte-for-byte unchanged.

Fresh setup routes only the managed Core, cron, guide and mate MCP servers
through Crew's host broker. Sharing/pooling stays off by default; an existing
explicit sharing choice is retained. Explicit per-server routing opt-outs are
not overridden: setup refuses and reports them. These broker changes are journaled
as individual leaves, including the compact `<home>/m.sock` broker socket, so rollback preserves unrelated broker settings and later
owner edits. MCP approval and audit checks remain enforced.

The default Crew home is `<root>/home`. Unix socket path limits are checked before installation; if the selected home is too long, choose a shorter absolute `--home` path. Generated agents and Kiro settings use
`KIRO_HOME=<new home>/kiro`; your parent shell and working Crew/CLI configuration
are not changed. User HOME and the existing provider login locations stay at
their usual locations. Global MCP connections are not imported by default.

To explicitly reference your original Kiro global MCP settings, add
`--reuse-global-mcp-settings` when planning/installing. The original explicit
`KIRO_HOME`, or your original `HOME/.kiro`, is recorded as a read source only;
generated agent mirrors still stay in the new private home. The choice is saved
in `installation.json` and the generated launchers. Original registry/auth files are not directly copied. Selected server settings
may be materialized into private generated agent specifications; those mirrors
are protected from runtime file reads by OS and policy masks. No MCP launch is
automatically approved. Existing server credentials
or approvals may still need your normal explicit setup in the new instance.

`--home /your/separate/crew-home` can select
another explicit home, with a private backup of only setup-owned agent fields.
Avoid pointing it at an active home: existing sessions may retain their model,
and setup never stops or restarts a service for you.

Files and dependencies stay below the dedicated root, except the home when you
explicitly choose an external `--home`. Detailed build output is kept in the
owner-only `<root>/logs/setup.log`. Dependency builds use a fresh private HOME
and an allowlisted environment; provider tokens, GitHub tokens and Node/Python/pip
injection variables are not inherited. Build caches and temporary files stay
below the selected root. Failed installs retain their files for
inspection and do not claim success. Use a new root after investigating a failed
build; setup does not blindly overwrite partial source/dependencies.

## Roll back or uninstall

```sh
crew-unified setup --root /your/development/crew-unified --rollback
crew-unified setup --root /your/development/crew-unified --uninstall
```

Rollback uses Crew's authoritative locked config updater. A pending journal is
published before config commit, so an interrupted final setup can still be rolled
back even when launcher/source-pointer creation did not finish. It restores a field
only if the current value still equals the value setup installed. Later user
changes and unrelated settings are preserved. A local overlay overriding the
controlled fields causes refusal instead of a hidden ineffective restore.

Uninstall also removes only generated launchers whose hashes still match the
setup record. Dashboard connection profiles remain user data and are retained. Modified launchers are preserved and reported. Neither command
stops a running gateway, deletes credentials, erases source edits, removes the
Python environment or recursively deletes the installation directory. Stop your
isolated process and inspect retained files before removing that directory
manually. The private rollback record remains under the selected Crew home's
masked `auth-store-staging/crew-unified-setup` directory.

## Windows complete-host route

The native Windows dashboard and transports work directly. The pinned Crew host
has no native Windows credential-isolation backend, so setup never switches that
protection off. Use an already installed WSL2 distribution for the complete host:

```powershell
crew-unified setup --wsl Ubuntu --wsl-root /home/you/crew-unified `
  --model openai-api/your-model --install
```

The wrapper works from an installed Crew Unified package. It verifies the WSL2
kernel, exports its public package files as a private temporary wheel, installs
that wheel inside Linux, then performs the same pinned setup
inside that distribution. Linux Python 3.12+, Git and Node/npm remain required.
The root must be in the Linux filesystem, outside `/mnt/` Windows drives. The host
sandbox preflight must succeed there; WSL2 detection alone is not sandbox proof.

For Codex add `--build-codex`, or select an existing Linux artifact with
`--wsl-codex-bin /absolute/linux/path/codex-inference`. Keep provider CLIs and
credentials inside that Linux environment. Run generated Linux launchers through
`wsl.exe --distribution Ubuntu --exec /home/you/crew-unified/bin/start-crew`.
The wrapper does not install Windows optional features, reboot the computer or
change the default WSL distribution. [Windows requirements and limits](windows.md).

## Verification boundary

A fresh macOS isolated install fetched the exact source, applied its checked
patch, installed Python/npm dependencies, built and staged the frontend, passed
the real sandbox preflight and configured the isolated home. A later model/effort
edit survived real rollback; uninstall retained the synthetic credential sentinel,
source and an owner-edited launcher while removing the unchanged launcher. No
real credentials were imported and no provider request was made by that proof.

Automated tests cover read-only planning, pinned command ordering, owner-only
records, source/launcher preservation, field-wise restore, malicious paths and
WSL argument validation. Installation/build success is separate from a real
provider tool turn, a desktop GUI walkthrough and live account entitlement.
