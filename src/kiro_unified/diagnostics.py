"""Local, read-only diagnostics. Never authenticate or send inference requests."""
from __future__ import annotations

import hashlib
import importlib.util
import json
import os
from pathlib import Path
import platform
import re
import shutil
import subprocess

from .catalog import PROVIDERS, parse_route
from .antigravity import capability_status
from .providers import GEMINI_INFERENCE_CLI_VERSION
from .processes import native_argv


def _probe(binary: str, argument: str) -> str | None:
    try:
        result = subprocess.run(native_argv([binary, argument]), capture_output=True, text=True, timeout=10)
    except (OSError, ValueError, subprocess.SubprocessError, UnicodeError):
        return None
    return result.stdout[:131072] if result.returncode == 0 else None


def _manifest(binary: Path) -> dict:
    path = binary.with_name("manifest.json")
    if not path.exists():
        return {"identity": "unverified", "manifest_present": False, "ready": True}
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
        expected = data.get("sha256", data.get("binary_sha256"))
        if not isinstance(expected, str) or not re.fullmatch(r"[0-9a-f]{64}", expected):
            raise ValueError
        with binary.open("rb") as stream:
            digest = hashlib.file_digest(stream, "sha256").hexdigest()
        if digest != expected:
            return {"identity": "checksum_mismatch", "manifest_present": True, "ready": False}
        return {"identity": "artifact_checksum_verified", "manifest_present": True, "ready": True,
                "base_commit": data.get("base_commit"), "patch_sha256": data.get("patch_sha256"),
                "note": "Checksum matches adjacent metadata; issuer trust and live authentication are unverified."}
    except (OSError, ValueError, TypeError, AttributeError):
        return {"identity": "invalid_manifest", "manifest_present": True, "ready": False}


def direct_oauth_status(home: Path | None = None) -> dict:
    """Inspect only Crew-owned local status; never invoke login or inference."""
    home = Path(home) if home is not None else Path(os.environ.get('KIROCREW_HOME', str(Path.home() / '.kiro/crew')))
    try:
        from .google_oauth import GoogleOAuthManager
        value = GoogleOAuthManager(home).status()
        # A status helper is never a channel for arbitrary credential metadata.
        configured = value.get('configured') is True
        client = value.get('client_configured') is True
        auth = value.get('auth_status')
        if auth not in {'not_signed_in', 'expired', 'stored'}:
            auth = 'not_signed_in'
        code = value.get('code')
        if code not in {'setup_required', 'auth_required', 'configured'}:
            code = 'setup_required'
        source = value.get('registration_source')
        if source not in {'opencodex-compatibility-preset', 'custom-client', 'environment'}:
            source = 'unknown'
    except (ImportError, OSError, ValueError, TypeError, AttributeError):
        configured, client, auth, code = False, False, 'not_signed_in', 'setup_required'
        source = 'unknown'
    return {'configured': configured, 'client_configured': client, 'auth_status': auth, 'code': code,
            'registration_source': source,
            'credential_store': 'crew-owned', 'entitlement': 'unverified', 'policy_status': 'unverified',
            'network_requests': False}


def provider_status(item: dict, *, home: Path | None = None) -> dict:
    result = {"route": item["route"], "ready": False, "readiness": "unconfigured", "live_status": "live_unverified"}
    if item['route'] == 'opencodex':
        from .opencodex_config import connection_status
        local = connection_status(home)
        result.update(local, ready=local['configured'],
                      readiness='configured' if local['configured'] else 'unconfigured',
                      configure_command='cru opencodex configure --base-url http://127.0.0.1:PORT/v1',
                      note='Only the Crew-owned loopback connection is inspected. OpenCodex owns provider login. No proxy request, credential import, inference or global Codex change was made.')
        return result
    if item['route'] == 'antigravity-oauth':
        local = direct_oauth_status(home)
        result.update(local, ready=local['configured'] and local['client_configured'] and local['auth_status'] == 'stored',
                      readiness='configured' if local['configured'] else 'unconfigured',
                      experimental=True, consumer_subscription_supported=False, consumer_policy_supported=False,
                      login_command='crew-unified antigravity login',
                      note='Separate Crew OAuth credentials only. The default uses the public OpenCodex compatibility client registration; you can configure your own desktop client. This preset does not imply Google approval. Local configuration does not verify model entitlement or permitted service use; consumer subscription support is not established.')
        return result
    if item["key_env"]:
        result["key_present"] = any(bool(os.environ.get(name, "").strip()) for name in item["key_env"])
        result.update(ready=result["key_present"], readiness="configured" if result["key_present"] else "unconfigured",
                      note="Only environment key presence checked; validity, model access and billing are unverified. Crew Vault credentials are not inspected.")
        return result
    if item["route"] == "codex-login":
        configured = os.environ.get("KIRO_CODEX_INFERENCE_BIN", "")
        binary = Path(configured)
        if not configured or not binary.is_absolute() or not binary.is_file() or not os.access(binary, os.X_OK):
            result["note"] = "Set KIRO_CODEX_INFERENCE_BIN to an absolute executable path from the inference-only build kit."
            return result
        identity = _manifest(binary)
        result["artifact"] = identity
        result["readiness"] = "configured"
        if not identity["ready"]:
            result["note"] = "Artifact manifest check failed; executable was not run."
            return result
        help_text = _probe(str(binary), "--help")
        result["ready"] = bool(help_text and "--kiro-inference-only" in help_text)
        result["note"] = "Help contract checked; login, model entitlement and host connection are unverified."
    else:
        binary = shutil.which(item["cli"])
        if not binary:
            result["note"] = "Install the official CLI separately; no login was attempted."
            return result
        result["readiness"] = "configured"
        version = _probe(binary, "--version")
        match = re.search(r"\b\d+\.\d+\.\d+\b", version or "")
        result["version"] = match.group(0) if match else None
        if item["route"] == "gemini-login":
            result["required_version"] = GEMINI_INFERENCE_CLI_VERSION
            result["ready"] = result["version"] == GEMINI_INFERENCE_CLI_VERSION
        else:
            help_text = _probe(binary, "--help") or ""
            required = ("--safe-mode", "--tools", "--strict-mcp-config", "--json-schema", "--no-session-persistence")
            result["ready"] = bool(match) and all(flag in help_text for flag in required)
        result["note"] = "CLI version/option compatibility only; login, model entitlement and host connection are unverified."
    if result["ready"]:
        result["readiness"] = "locally_verified"
    return result


def crew_status() -> dict:
    # Locate source without importing Crew, whose application imports can have side effects.
    try:
        spec = importlib.util.find_spec("kiro_crew")
        roots = list(spec.submodule_search_locations or []) if spec else []
        patched = False
        for root in roots:
            path = Path(root) / "agent_sdk" / "backends.py"
            if path.is_file() and path.stat().st_size < 2_000_000:
                patched = bool(re.search(r'ACP_BACKEND_UNIFIED\s*=\s*[\"\']unified[\"\']', path.read_text(encoding="utf-8")))
                if patched:
                    break
        return {"installed": bool(spec), "unified_registration_detected": patched,
                "host_connection": "unverified", "note": "Source registration detection only; patch completeness and running host adoption are unverified."}
    except (ImportError, ValueError, OSError, UnicodeError):
        return {"installed": False, "unified_registration_detected": False, "host_connection": "unverified"}


def doctor(route: str | None = None, *, home: Path | None = None) -> dict:
    selected, model = parse_route(route) if route else (None, None)
    statuses = [provider_status(item, home=home) for item in PROVIDERS if selected is None or item["route"] == selected]
    return {"schema": 1, "selected_route": selected, "model": model,
            "providers": statuses, "crew": crew_status(),
            "platform": {"system": platform.system(), "read_only_hook_sandbox_supported": platform.system() == "Darwin" and Path("/usr/bin/sandbox-exec").is_file()},
            "antigravity": capability_status() if selected is None else None,
            "live_status": "live_unverified", "network_requests": False,
            "ready": all(item["ready"] for item in statuses) if selected else True,
            "note": "Read-only local checks; no authentication, inference, Crew connection or API credential validation performed."}
