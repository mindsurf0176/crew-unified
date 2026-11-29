# Build the inference-only Codex transport

The ordinary Codex executable does not expose this project's complete native-tool ceiling. The shipped patch adds an explicit inference-only mode: the CLI flag and environment opt-in must both be set. It filters native, MCP, dynamic and hosted tools at session startup. Crew Unified supplies both opt-ins and runs tools through its shared executor.

This distribution contains a source patch, not a published binary. The equivalent development fork previously built and passed local inference/tool-ceiling probes. **The public preparation workflow has automated fixture tests; this checkout has not been newly built or authenticated as part of packaging.** A checksum manifest records local artifact identity; it does not establish issuer trust, reproducible output, account entitlement or successful inference.

## Prepare a separate source checkout

Use a new real directory on your development volume, outside active projects. Reserve at least 12 GB for dependencies/build products and retain additional free disk space. The earlier macOS arm64 development build used roughly 4.6 GB of target output; other systems can differ. Rust dependency downloads require network access. The runtime's read-only hook sandbox currently requires macOS; other platforms are not verified end to end.

Set your own absolute paths. `PRODUCT` names this distribution; `SOURCE`, `BUILD`, `CACHE`, and `ARTIFACT` must be separate directories you own. Keep credentials at their existing locations. Do not change global `TMPDIR` or replace a system Codex executable.

```sh
export PRODUCT=/absolute/path/to/crew-unified
export SOURCE=/absolute/path/to/new/codex-source
export BUILD=/absolute/path/to/codex-target
export CACHE=/absolute/path/to/codex-cargo-cache
export ARTIFACT=/absolute/path/to/codex-artifact
```

First inspect the plan. It performs no clone, patch application, toolchain installation, build or login:

```sh
python3 "$PRODUCT/scripts/prepare-codex.py"
```

Create the checkout explicitly using the repository and actual base commit recorded in `upstreams.json`. The annotated tag object is not the base commit:

```sh
git clone --filter=blob:none --no-checkout https://github.com/openai/codex.git "$SOURCE"
git -C "$SOURCE" checkout --detach 3d86e43b075adeba2193ec5c22ac92f55afd82e6
python3 "$PRODUCT/scripts/prepare-codex.py" --checkout "$SOURCE"
python3 "$PRODUCT/scripts/prepare-codex.py" --checkout "$SOURCE" --apply
```

The helper verifies the shipped patch SHA-256, exact HEAD, repository-root path, absence of symlink path components, and a clean index/worktree including untracked files. It runs `git apply --check` before application. It refuses another commit, existing edits, or an already applied patch. Review the resulting diff before building.

## Build explicitly

Install the pinned Rust **1.99.1** toolchain yourself if unavailable. To keep a dedicated toolchain on your development volume, explicitly select your own `RUSTUP_HOME`; an existing toolchain can also be reused. The helper never installs or changes a toolchain. For example, after reviewing your rustup setup:

```sh
export RUSTUP_HOME=/absolute/path/to/dedicated/rustup
export CARGO_HOME="$CACHE"
rustup toolchain install 1.99.1 --profile minimal
mkdir -p "$BUILD" "$ARTIFACT"
cd "$SOURCE/codex-rs"
CARGO_TARGET_DIR="$BUILD" CARGO_INCREMENTAL=0 CARGO_PROFILE_DEV_SMALL_DEBUG=0 \
  cargo +1.99.1 build --locked --profile dev-small -p codex-exec --bin codex-exec -j3
```

The patch removes unused V8 workspace members to avoid their large Chromium/V8 build dependencies and includes the corresponding lockfile changes. `--locked` must succeed; do not regenerate the lockfile to bypass an error. The build still downloads other locked dependencies. Stop and inspect failures rather than silently switching toolchains or source revisions.

Copy the resulting executable into its own directory and generate its adjacent manifest explicitly:

```sh
cp "$BUILD/dev-small/codex-exec" "$ARTIFACT/codex-inference"
chmod 700 "$ARTIFACT/codex-inference"
python3 "$PRODUCT/scripts/prepare-codex.py" --manifest-for "$ARTIFACT/codex-inference"
export KIRO_CODEX_INFERENCE_BIN="$ARTIFACT/codex-inference"
crew-unified doctor --route codex-login --json
```

The manifest helper requires Python 3.11 or later, hashes the supplied file and records the distribution's source/patch pins, toolchain and local platform. **You are asserting that you built that artifact from the prepared source.** It does not inspect a compiler trace or prove source provenance. An existing manifest is never overwritten automatically. Doctor checks its checksum and the executable's help contract; it does not log in, contact a model, or connect to Crew.

Keep using the official Codex login stored in your existing account setup. This workflow creates no API key, imports no credential, and never uses OpenCodex or an authentication proxy. Login availability and model entitlement require separate user verification.

## Undo and distribution

Preparation never changes global executables or Crew settings. Before making other source edits, undo just the shipped patch with:

```sh
git -C "$SOURCE" apply --reverse --check "$PRODUCT/patches/codex-inference.patch"
git -C "$SOURCE" apply --reverse "$PRODUCT/patches/codex-inference.patch"
```

Do not use a destructive reset to discard unrelated work. Remove the dedicated checkout/build/cache/artifact directories yourself only after confirming their contents. Unset `KIRO_CODEX_INFERENCE_BIN` to stop selecting this artifact.

Codex is Apache-2.0 licensed. Preserve its LICENSE, NOTICE and dependency notices when redistributing source or binaries, and mark modified source files. A local manifest is not a license inventory or signing mechanism. This project does not bundle the proprietary Claude CLI or promise compatibility with future CLI versions.
