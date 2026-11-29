#!/usr/bin/env python3
"""Validate public source/artifacts without printing matched secret values."""
from __future__ import annotations
import argparse
import hashlib
import io
import json
from pathlib import Path, PurePosixPath
import re
import subprocess
import tarfile
import zipfile

RULES = {
    "maintainer_home": re.compile(r"/Users/" + "minseo" + r"(?:/|\b)"),
    "maintainer_volume": re.compile("/Volumes/" + "ProjectsSSD"),
    "private_email": re.compile("mindsurf" + "0176" + r"@"),
    "api_key": re.compile(r"(?<![\w-])sk-(?:proj-)?[A-Za-z0-9_-]{24,}"),
    "private_key": re.compile(r"-----BEGIN (?:RSA |EC |OPENSSH )?PRIVATE KEY-----"),
}
FORBIDDEN = {".env", "auth.json", "credentials.json", "oauth_creds.json", ".local_secret"}
SKIP = {".git", ".venv", ".pytest_cache", "__pycache__", "dist"}
MAX_FILE = 8 * 1024 * 1024


def scan(name: str, data: bytes) -> list[str]:
    path = PurePosixPath(name)
    errors = []
    if path.is_absolute() or ".." in path.parts:
        errors.append(f"{name}: unsafe archive path")
    if path.name in FORBIDDEN or path.suffix in {".fernet", ".key", ".pyc"}:
        errors.append(f"{name}: private/generated file")
    if len(data) > MAX_FILE:
        return errors + [f"{name}: oversized public source"]
    text = data.decode("utf-8", errors="replace")
    for rule, pattern in RULES.items():
        if pattern.search(text):
            errors.append(f"{name}: {rule}")
    return errors


def source_files(root: Path):
    result = subprocess.run(["git", "-C", str(root), "ls-files", "--cached", "--others", "--exclude-standard", "-z"], capture_output=True)
    if result.returncode == 0:
        names = sorted(set(result.stdout.decode().split("\0")) - {""})
        return [root / name for name in names]
    return [p for p in root.rglob("*") if p.is_file() and not set(p.relative_to(root).parts) & SKIP]


def artifacts(directory: Path) -> list[str]:
    errors = []
    archives = sorted([*directory.glob("*.whl"), *directory.glob("*.tar.gz")])
    if not archives:
        return ["artifacts: no wheel or sdist found"]
    for archive in archives:
        names = []
        if archive.name.endswith(".whl"):
            with zipfile.ZipFile(archive) as handle:
                for item in handle.infolist():
                    if item.is_dir(): continue
                    names.append(item.filename)
                    if item.file_size > MAX_FILE:
                        errors.append(f"{archive.name}/{item.filename}: oversized member");continue
                    errors += scan(item.filename, handle.read(item))
        else:
            with tarfile.open(archive, "r:gz") as handle:
                for item in handle:
                    if item.isdir(): continue
                    names.append(item.name)
                    if not item.isfile() or item.size > MAX_FILE:
                        errors.append(f"{archive.name}/{item.name}: unsupported archive member");continue
                    stream = handle.extractfile(item)
                    errors += scan(item.name, stream.read() if stream else b"")
        for required in ["LICENSE", "NOTICE", "third_party/codex/LICENSE", "third_party/codex/NOTICE", "third_party/kiro-crew/LICENSE", "third_party/kiro-crew/NOTICE"]:
            if not any(name == required or name.endswith("/" + required) for name in names):
                errors.append(f"{archive.name}: missing {required}")
    return errors


def check(root: Path) -> list[str]:
    errors = []
    for path in source_files(root):
        name = path.relative_to(root).as_posix()
        if path.is_symlink():
            errors.append(f"{name}: symlink in public source");continue
        if path.is_file(): errors += scan(name, path.read_bytes())
    lock_path = root / "upstreams.json"
    if lock_path.exists():
        lock = json.loads(lock_path.read_text())
        for entry in [lock["codex"], lock["allowed_commands"]]:
            name = entry.get("patch", entry.get("vendored"))
            expected = entry.get("patch_sha256", entry.get("sha256"))
            target = root / name
            if not target.is_file() or hashlib.sha256(target.read_bytes()).hexdigest() != expected:
                errors.append(f"{name}: source lock checksum mismatch")
    return errors


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--root", type=Path, default=Path(__file__).resolve().parents[1])
    parser.add_argument("--artifacts", type=Path)
    args = parser.parse_args()
    try:
        errors = check(args.root.resolve())
        if args.artifacts: errors += artifacts(args.artifacts)
    except (OSError, ValueError, KeyError) as error:
        print("Public validation could not complete:", type(error).__name__)
        return 1
    if errors:
        print("\n".join(errors));return 1
    print("Public source and selected artifacts passed local validation.")
    return 0


if __name__ == "__main__": raise SystemExit(main())
