#!/usr/bin/env python3
"""Plan or explicitly apply the shipped Codex patch. Never build or authenticate."""
from __future__ import annotations

import argparse
import hashlib
import json
import os
from pathlib import Path
import platform
import subprocess
import sys

ROOT = Path(__file__).resolve().parents[1]


class PreparationError(Exception):
    pass


def checked_path(value: str, *, directory: bool = False) -> Path:
    path = Path(os.path.abspath(os.path.expanduser(value)))
    if any(part.is_symlink() or (getattr(part, "is_junction", lambda: False)()) for part in (path, *path.parents)):
        raise PreparationError("Symlink paths are refused; choose a real checkout or artifact directory.")
    if not (path.is_dir() if directory else path.is_file()):
        raise PreparationError("Expected an existing directory." if directory else "Expected an existing regular binary file.")
    return path


def load_pin(root: Path = ROOT) -> tuple[dict, Path]:
    try:
        pin = json.loads((root / "upstreams.json").read_text(encoding="utf-8"))["codex"]
        patch = root / pin["patch"]
        if patch.resolve().is_relative_to(root.resolve()) is False:
            raise PreparationError("Patch path escapes the distribution directory.")
        digest = hashlib.sha256(patch.read_bytes()).hexdigest()
        if digest != pin["patch_sha256"]:
            raise PreparationError("Patch checksum mismatch; no checkout was modified.")
        if len(pin["base_commit"]) != 40 or any(c not in "0123456789abcdef" for c in pin["base_commit"]):
            raise PreparationError("Invalid pinned base commit.")
        return pin, patch
    except (OSError, ValueError, KeyError, TypeError) as error:
        raise PreparationError("Missing or invalid upstream pin/patch files.") from error


def git(checkout: Path, *args: str) -> str:
    try:
        result = subprocess.run(["git", "-C", str(checkout), *args], capture_output=True, text=True, timeout=30)
    except (OSError, subprocess.SubprocessError) as error:
        raise PreparationError("Git could not complete the local preparation check.") from error
    if result.returncode:
        raise PreparationError("Git check failed; verify the pinned checkout and patch compatibility.")
    return result.stdout.strip()


def verify_checkout(checkout: Path, pin: dict, patch: Path) -> None:
    if Path(git(checkout, "rev-parse", "--show-toplevel")).resolve() != checkout.resolve():
        raise PreparationError("--checkout must name the repository root, not an arbitrary subdirectory.")
    if git(checkout, "rev-parse", "HEAD") != pin["base_commit"]:
        raise PreparationError("Checkout HEAD does not match the pinned base commit.")
    if git(checkout, "status", "--porcelain", "--untracked-files=all"):
        raise PreparationError("Checkout is dirty; tracked, staged and untracked changes must be absent.")
    git(checkout, "apply", "--check", str(patch))


def write_manifest(binary: Path, pin: dict) -> Path:
    with binary.open("rb") as stream:
        digest = hashlib.file_digest(stream, "sha256").hexdigest()
    target = binary.with_name("manifest.json")
    manifest = {"schema": 1, "sha256": digest, "base_commit": pin["base_commit"],
                "patch_sha256": pin["patch_sha256"], "toolchain": pin["rust_toolchain"],
                "platform": {"system": platform.system(), "machine": platform.machine()},
                "source_provenance": "user_asserted_build_of_pinned_patch",
                "verification": "Local checksum metadata only; build provenance, issuer trust and live authentication are unverified."}
    # Do not replace a manifest for another artifact accidentally.
    try:
        with target.open("x") as stream:
            json.dump(manifest, stream, indent=2)
            stream.write("\n")
    except FileExistsError as error:
        raise PreparationError("Adjacent manifest.json already exists; inspect it before replacing it manually.") from error
    return target


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--checkout", help="Existing clean repository root at the pinned commit.")
    parser.add_argument("--apply", action="store_true", help="Explicitly apply the checked patch; never build.")
    parser.add_argument("--manifest-for", metavar="BINARY", help="Explicitly write adjacent checksum metadata for your separately built binary.")
    args = parser.parse_args(argv)
    if args.apply and not args.checkout:
        parser.error("--apply requires --checkout")
    if args.manifest_for and (args.apply or args.checkout):
        parser.error("--manifest-for is a separate post-build step")
    try:
        pin, patch = load_pin()
        if args.manifest_for:
            target = write_manifest(checked_path(args.manifest_for), pin)
            print(f"Wrote {target}; checksum metadata does not verify the build or authentication.")
            return 0
        checkout = checked_path(args.checkout, directory=True) if args.checkout else None
        if checkout:
            verify_checkout(checkout, pin, patch)
        if args.apply:
            # Recheck immediately before the explicit mutation.
            verify_checkout(checkout, pin, patch)
            git(checkout, "apply", str(patch))
            print("Pinned patch applied. No build, toolchain installation or authentication was run.")
            print("To undo only this patch before other edits: git apply --reverse --check PATCH, then git apply --reverse PATCH.")
        else:
            print(json.dumps({"mode": "plan", "repository": pin["repository"], "base_commit": pin["base_commit"],
                              "patch": str(patch), "patch_sha256": pin["patch_sha256"],
                              "checkout_verified": checkout is not None,
                              "next": "Pass --checkout PATH --apply to explicitly apply. Follow docs/codex-build.md to build separately.",
                              "modified": False}, indent=2))
        return 0
    except (PreparationError, OSError) as error:
        print(f"Preparation refused: {error}", file=sys.stderr)
        return 1


if __name__ == "__main__":
    raise SystemExit(main())
