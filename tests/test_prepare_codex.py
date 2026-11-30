import hashlib
import importlib.util
import json
from pathlib import Path
import subprocess

import pytest


@pytest.fixture
def prepare():
    path = Path(__file__).resolve().parents[1] / "scripts" / "prepare-codex.py"
    spec = importlib.util.spec_from_file_location("prepare_codex", path)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def git(path, *arguments):
    return subprocess.check_output(["git", "-C", str(path), *arguments], text=True).strip()


@pytest.fixture
def pinned(tmp_path, prepare, monkeypatch):
    source = tmp_path / "source"
    source.mkdir()
    git(source, "init", "-q")
    target = source / "example.txt"
    target.write_text("original\n", newline="")
    git(source, "add", "example.txt")
    git(source, "-c", "user.name=Fixture", "-c", "user.email=fixture@example.invalid", "commit", "-qm", "base")
    base = git(source, "rev-parse", "HEAD")
    target.write_text("inference only\n", newline="")
    patch_text = git(source, "diff") + "\n"
    git(source, "checkout", "--", "example.txt")
    distribution = tmp_path / "distribution"
    distribution.mkdir()
    patch = distribution / "inference.patch"
    patch.write_text(patch_text, newline="")
    pin = {"base_commit": base, "patch": patch.name,
           "patch_sha256": hashlib.sha256(patch.read_bytes()).hexdigest(),
           "rust_toolchain": "1.99.1", "repository": "https://example.invalid/upstream.git"}
    (distribution / "upstreams.json").write_text(json.dumps({"codex": pin}))
    original = prepare.load_pin
    monkeypatch.setattr(prepare, "load_pin", lambda: original(distribution))
    return source, distribution, pin


def test_default_plan_does_not_run_git_build_or_clone(prepare, monkeypatch, capsys):
    monkeypatch.setattr(prepare.subprocess, "run", lambda *a, **kw: pytest.fail("Plan must not launch a process"))
    assert prepare.main([]) == 0
    result = json.loads(capsys.readouterr().out)
    assert result["mode"] == "plan"
    assert result["modified"] is False


def test_pinned_checkout_plan_is_read_only_then_explicit_apply(prepare, pinned, capsys):
    source, distribution, pin = pinned
    assert prepare.main(["--checkout", str(source)]) == 0
    assert (source / "example.txt").read_text() == "original\n"
    assert git(source, "status", "--porcelain") == ""
    assert prepare.main(["--checkout", str(source), "--apply"]) == 0
    assert (source / "example.txt").read_text() == "inference only\n"
    assert prepare.main(["--checkout", str(source), "--apply"]) == 1
    git(source, "apply", "--reverse", str(distribution / pin["patch"]))
    assert git(source, "status", "--porcelain") == ""


@pytest.mark.parametrize("kind", ["tracked", "staged", "untracked"])
def test_dirty_checkout_refused(prepare, pinned, kind):
    source, _, _ = pinned
    if kind == "untracked":
        (source / "untracked.txt").write_text("keep me")
    else:
        (source / "example.txt").write_text("user changes\n")
        if kind == "staged":
            git(source, "add", "example.txt")
    before = git(source, "status", "--porcelain")
    assert prepare.main(["--checkout", str(source), "--apply"]) == 1
    assert git(source, "status", "--porcelain") == before


def test_wrong_commit_refused(prepare, pinned):
    source, _, _ = pinned
    (source / "example.txt").write_text("new commit\n")
    git(source, "add", "example.txt")
    git(source, "-c", "user.name=Fixture", "-c", "user.email=fixture@example.invalid", "commit", "-qm", "other")
    assert prepare.main(["--checkout", str(source), "--apply"]) == 1


def test_patch_hash_refused_before_checkout_process(prepare, pinned, monkeypatch):
    source, distribution, _ = pinned
    (distribution / "inference.patch").write_text("tampered patch")
    monkeypatch.setattr(prepare.subprocess, "run", lambda *a, **kw: pytest.fail("Checksum must gate Git"))
    assert prepare.main(["--checkout", str(source), "--apply"]) == 1


def test_symlink_and_arbitrary_subdirectory_refused(prepare, pinned, tmp_path):
    source, _, _ = pinned
    link = tmp_path / "symlink"
    link.symlink_to(source, target_is_directory=True)
    assert prepare.main(["--checkout", str(link), "--apply"]) == 1
    child = source / "subdir"
    child.mkdir()
    assert prepare.main(["--checkout", str(child), "--apply"]) == 1
    arbitrary = tmp_path / "not-a-repository"
    arbitrary.mkdir()
    assert prepare.main(["--checkout", str(arbitrary), "--apply"]) == 1


def test_patch_compatibility_refusal_never_applies(prepare, pinned):
    source, distribution, pin = pinned
    patch = distribution / "inference.patch"
    patch.write_text(patch.read_text().replace("-original", "-not-original"))
    pin["patch_sha256"] = hashlib.sha256(patch.read_bytes()).hexdigest()
    (distribution / "upstreams.json").write_text(json.dumps({"codex": pin}))
    assert prepare.main(["--checkout", str(source), "--apply"]) == 1
    assert (source / "example.txt").read_text() == "original\n"


def test_manifest_records_checksum_without_build_provenance_claim(prepare, pinned, tmp_path):
    _, _, pin = pinned
    artifact = tmp_path / "codex-inference"
    artifact.write_bytes(b"user-built artifact")
    assert prepare.main(["--manifest-for", str(artifact)]) == 0
    manifest_path = artifact.with_name("manifest.json")
    data = json.loads(manifest_path.read_text())
    assert data["sha256"] == hashlib.sha256(artifact.read_bytes()).hexdigest()
    assert data["base_commit"] == pin["base_commit"]
    assert data["patch_sha256"] == pin["patch_sha256"]
    assert data["source_provenance"] == "user_asserted_build_of_pinned_patch"
    assert prepare.main(["--manifest-for", str(artifact)]) == 1
    assert json.loads(manifest_path.read_text()) == data


def test_apply_requires_checkout_and_manifest_is_separate(prepare):
    with pytest.raises(SystemExit) as error:
        prepare.main(["--apply"])
    assert error.value.code == 2
    with pytest.raises(SystemExit):
        prepare.main(["--manifest-for", "binary", "--checkout", "source"])
