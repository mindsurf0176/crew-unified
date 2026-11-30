import hashlib
import json
from pathlib import Path
from types import SimpleNamespace

import pytest

from kiro_unified import cli, diagnostics
from kiro_unified.catalog import PROVIDERS


@pytest.fixture(autouse=True)
def local_only(monkeypatch):
    for key in ("OPENAI_API_KEY", "ANTHROPIC_API_KEY", "GEMINI_API_KEY", "GOOGLE_API_KEY", "KIRO_CODEX_INFERENCE_BIN"):
        monkeypatch.delenv(key, raising=False)
    monkeypatch.setattr(diagnostics.shutil, "which", lambda name: None)
    monkeypatch.setattr(diagnostics.importlib.util, "find_spec", lambda name: None)
    monkeypatch.setattr(diagnostics.subprocess, "run", lambda *a, **kw: pytest.fail("Unexpected subprocess"))


def test_catalog_has_explicit_independent_oauth_route(capsys):
    assert cli.main(["providers", "--json"]) == 0
    report = json.loads(capsys.readouterr().out)
    assert {item["route"] for item in report["providers"]} == {
        "codex-login", "claude-login", "gemini-login", "antigravity-oauth", "opencodex", "openai-api", "anthropic-api", "gemini-api"}


def test_optional_routes_do_not_fail_default_doctor(capsys):
    assert cli.main(["doctor", "--json"]) == 0
    report = json.loads(capsys.readouterr().out)
    assert not report["network_requests"]
    assert all(not item["ready"] for item in report["providers"])
    assert report["crew"]["host_connection"] == "unverified"


@pytest.mark.parametrize("route,key", [("openai-api", "OPENAI_API_KEY"), ("anthropic-api", "ANTHROPIC_API_KEY"),
                                         ("gemini-api", "GEMINI_API_KEY"), ("gemini-api", "GOOGLE_API_KEY")])
def test_api_presence_only_no_secret(monkeypatch, capsys, route, key):
    assert cli.main(["doctor", "--route", route + "/example", "--json"]) == 1
    capsys.readouterr()
    monkeypatch.setenv(key, "never-print-this-secret")
    assert cli.main(["doctor", "--route", route + "/example", "--json"]) == 0
    output = capsys.readouterr().out
    assert "never-print-this-secret" not in output
    report = json.loads(output)
    assert report["providers"][0]["readiness"] == "configured"
    assert report["live_status"] == "live_unverified"


@pytest.mark.parametrize("route", ["nonsense", "openai-api", "anthropic-api/auto", "codex-login/"])
def test_bad_routes_exit_two(route):
    with pytest.raises(SystemExit) as error:
        cli.main(["doctor", "--route", route])
    assert error.value.code == 2


def test_gemini_unknown_version_is_not_compatible(monkeypatch):
    monkeypatch.setattr(diagnostics.shutil, "which", lambda name: "/official/gemini")
    calls = []
    def run(argv, **kwargs):
        calls.append(argv)
        return SimpleNamespace(returncode=0, stdout="0.47.0\n")
    monkeypatch.setattr(diagnostics.subprocess, "run", run)
    result = diagnostics.doctor("gemini-login")
    assert not result["ready"]
    assert calls == [["/official/gemini", "--version"]]


def test_gemini_known_version_is_local_only(monkeypatch):
    monkeypatch.setattr(diagnostics.shutil, "which", lambda name: "/official/gemini")
    monkeypatch.setattr(diagnostics.subprocess, "run", lambda *a, **kw: SimpleNamespace(returncode=0, stdout="0.46.0\n"))
    result = diagnostics.doctor("gemini-login")
    assert result["ready"]
    assert result["providers"][0]["readiness"] == "locally_verified"
    assert result["live_status"] == "live_unverified"


def test_claude_requires_safe_options(monkeypatch):
    monkeypatch.setattr(diagnostics.shutil, "which", lambda name: "/official/claude")
    calls = []
    def run(argv, **kwargs):
        calls.append(argv[-1])
        return SimpleNamespace(returncode=0, stdout="2.1.328" if argv[-1] == "--version" else "--tools --json-schema")
    monkeypatch.setattr(diagnostics.subprocess, "run", run)
    assert not diagnostics.doctor("claude-login")["ready"]
    assert calls == ["--version", "--help"]


def test_codex_relative_path_refused_without_execution(monkeypatch):
    monkeypatch.setenv("KIRO_CODEX_INFERENCE_BIN", "./codex")
    assert not diagnostics.doctor("codex-login")["ready"]


def make_binary(tmp_path, monkeypatch):
    binary = tmp_path / "codex-inference"
    binary.write_bytes(b"fixture executable")
    binary.chmod(0o700)
    monkeypatch.setenv("KIRO_CODEX_INFERENCE_BIN", str(binary))
    return binary


def test_codex_help_marker_without_manifest_is_identity_unverified(tmp_path, monkeypatch):
    binary = make_binary(tmp_path, monkeypatch)
    calls = []
    def run(argv, **kwargs):
        calls.append(argv)
        return SimpleNamespace(returncode=0, stdout="--kiro-inference-only")
    monkeypatch.setattr(diagnostics.subprocess, "run", run)
    result = diagnostics.doctor("codex-login")
    assert result["ready"]
    assert result["providers"][0]["artifact"]["identity"] == "unverified"
    assert calls == [[str(binary), "--help"]]


@pytest.mark.parametrize("manifest", [{}, {"sha256": "0" * 64}, []])
def test_bad_manifest_prevents_executable_probe(tmp_path, monkeypatch, manifest):
    binary = make_binary(tmp_path, monkeypatch)
    binary.with_name("manifest.json").write_text(json.dumps(manifest))
    assert not diagnostics.doctor("codex-login")["ready"]


def test_matching_artifact_checksum_is_not_issuer_trust(tmp_path, monkeypatch):
    binary = make_binary(tmp_path, monkeypatch)
    binary.with_name("manifest.json").write_text(json.dumps({
        "sha256": hashlib.sha256(binary.read_bytes()).hexdigest(), "base_commit": "abc", "patch_sha256": "def"}))
    monkeypatch.setattr(diagnostics.subprocess, "run", lambda *a, **kw: SimpleNamespace(returncode=0, stdout="--kiro-inference-only"))
    status = diagnostics.doctor("codex-login")["providers"][0]
    assert status["artifact"]["identity"] == "artifact_checksum_verified"
    assert "issuer trust" in status["artifact"]["note"]


def test_subprocess_failure_is_safe_actionable_state(monkeypatch):
    monkeypatch.setattr(diagnostics.shutil, "which", lambda name: "/official/gemini")
    def fail(*args, **kwargs):
        raise OSError("sensitive stderr must not be printed")
    monkeypatch.setattr(diagnostics.subprocess, "run", fail)
    assert not diagnostics.doctor("gemini-login")["ready"]


def test_crew_source_detection_does_not_import_or_connect(tmp_path, monkeypatch):
    target = tmp_path / "agent_sdk" / "backends.py"
    target.parent.mkdir()
    target.write_text('ACP_BACKEND_UNIFIED = "unified"\n')
    monkeypatch.setattr(diagnostics.importlib.util, "find_spec", lambda name: SimpleNamespace(submodule_search_locations=[str(tmp_path)]))
    result = diagnostics.crew_status()
    assert result["unified_registration_detected"]
    assert result["host_connection"] == "unverified"


def test_acp_passes_options_and_restores_argv(monkeypatch):
    from kiro_unified import server
    import sys
    original = sys.argv
    received = []
    monkeypatch.setattr(server, "main", lambda: received.extend(sys.argv))
    assert cli.main(["acp", "--standalone"]) == 0
    assert received == ["kiro-unified", "--standalone"]
    assert sys.argv is original
