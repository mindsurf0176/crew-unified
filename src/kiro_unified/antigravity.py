"""Read-only Antigravity capability checks; no unverified subscription transport.

The signed-in CLI and the API-key SDK are different authentication paths. Do not
silently substitute the SDK's Gemini API endpoint for a subscription connection.
"""
from __future__ import annotations
import argparse
import json
from pathlib import Path
import re
import shutil
import subprocess

AUTH_DOC = 'https://antigravity.google/docs/install/'
SDK_SOURCE = 'https://github.com/google-antigravity/antigravity-sdk-python/blob/97c5c53d0741c601ea8c2401497cad3b5ee8dc98/google/antigravity/connections/local/local_connection_config.py'
POLICY_DOC = 'https://antigravity.google/docs/faq/'


def capability_status(*, binary: str | None = None, run=None) -> dict:
    run = run or subprocess.run
    binary = binary or shutil.which('agy')
    result = {'installed': bool(binary), 'version': None, 'ready': False,
              'code': 'cli_incompatible' if binary else 'setup_required',
              'auth_status': 'not_checked', 'network_requests': False,
              'inference_only_ceiling_verified': False, 'subscription_sdk_supported': False,
              'consumer_subscription_supported': False, 'policy_doc': POLICY_DOC,
              'note': 'Antigravity consumer plans do not support wrapping the CLI in third-party coding agents. This connection remains disabled; no inference or API fallback is attempted.'}
    if binary:
        try:
            report = run([binary, '--version'], capture_output=True, text=True,
                         encoding='utf-8', timeout=10)
            match = re.fullmatch(r'\s*(\d+\.\d+\.\d+)\s*', report.stdout)
            if report.returncode == 0 and match:
                result['version'] = match.group(1)
        except (OSError, subprocess.SubprocessError, UnicodeError):
            result['code'] = 'setup_required'
    return result


def available_models(*, binary: str | None = None, run=None) -> dict:
    """Explicit read-only catalog request; never expose identity/error output."""
    run = run or subprocess.run
    binary = binary or shutil.which('agy')
    result = {'models': [], 'catalog_access': 'unverified', 'auth_mode': 'unverified',
              'network_requests': bool(binary), 'inference_requests': 0,
              'note': 'Catalog access does not verify inference entitlement or an inference-only tool ceiling.'}
    if not binary:
        return result
    try:
        report = run([binary, 'models'], capture_output=True, text=True,
                     encoding='utf-8', timeout=30)
        if report.returncode:
            return result
        for line in report.stdout.splitlines():
            slug, separator, label = line.partition('\t')
            if separator and re.fullmatch(r'[a-zA-Z0-9][a-zA-Z0-9._-]{0,100}', slug) and slug not in result['models']:
                result['models'].append(slug)
            if len(result['models']) >= 100:
                break
        if result['models']:
            result['catalog_access'] = 'available'
    except (OSError, subprocess.SubprocessError, UnicodeError):
        pass
    return result


def require_subscription_ceiling() -> None:
    """Refuse before touching credentials, starting a model or changing billing."""
    from .providers import ProviderError
    raise ProviderError('Antigravity subscription inference is not enabled: consumer plans do not support third-party coding-agent wrappers, and a complete inference-only ceiling is unverified. The SDK API-key route is not used as a fallback.',
                        code='cli_incompatible')


def main(argv=None) -> int:
    parser = argparse.ArgumentParser(prog='crew-unified antigravity')
    parser.add_argument('--models', action='store_true', help='Explicitly request the official read-only model catalog; never send inference.')
    args = parser.parse_args(argv)
    report = capability_status()
    if args.models:
        report['catalog'] = available_models()
    print(json.dumps(report, ensure_ascii=True, allow_nan=False))
    return 0 if report['ready'] else 1


if __name__ == '__main__':
    raise SystemExit(main())
