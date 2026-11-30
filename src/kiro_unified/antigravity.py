"""Read-only Antigravity capability checks; no unverified subscription transport.

The signed-in CLI and the API-key SDK are different authentication paths. Do not
silently substitute the SDK's Gemini API endpoint for a subscription connection.
"""
from __future__ import annotations
import argparse
import asyncio
import json
import os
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


def direct_status(home: Path | None = None) -> dict:
    from .google_oauth import GoogleOAuthManager
    result = GoogleOAuthManager(home).status()
    return {**result, 'route': 'antigravity-oauth', 'transport': 'direct-google-http',
            'experimental': True, 'consumer_subscription_supported': False,
            'policy_doc': POLICY_DOC, 'live_status': 'live_unverified'}


async def direct_available_models(home: Path | None = None) -> dict:
    from .google_oauth import GoogleOAuthManager
    from .antigravity_provider import AntigravityProvider
    return await AntigravityProvider(GoogleOAuthManager(home)).available_models()


def _client_config(path: Path):
    """Read an explicitly selected desktop registration, never an upstream login."""
    import stat
    from .google_oauth import OAuthConfig, OAuthError
    path = path.expanduser().absolute()
    if path.is_symlink():
        raise OAuthError('setup_required')
    fd = os.open(path, os.O_RDONLY | getattr(os, 'O_NOFOLLOW', 0))
    try:
        info = os.fstat(fd)
        if not stat.S_ISREG(info.st_mode) or info.st_nlink != 1 or info.st_size > 65536:
            raise OAuthError('setup_required')
        with os.fdopen(fd, 'rb', closefd=False) as stream:
            value = json.loads(stream.read(65537))
        return OAuthConfig.from_desktop_json(value)
    finally:
        os.close(fd)


def _callback_values(value):
    if not isinstance(value, dict):
        return None
    result = {}
    for name in ('requests', 'accepted', 'rejected'):
        count = value.get(name)
        if type(count) is not int or not 0 <= count <= 1_000_000:
            return None
        result[name] = count
    reasons = value.get('reasons')
    if not isinstance(reasons, dict):
        return None
    allowed = {'capacity', 'request_shape', 'callback_target', 'callback_peer', 'request_body',
               'unexpected_parameters', 'duplicate_parameters', 'state_mismatch', 'issuer_mismatch',
               'already_handled', 'provider_denied', 'invalid_code', 'malformed_http'}
    result['reasons'] = {name: reasons[name] for name in sorted(allowed) if name in reasons
                         and type(reasons[name]) is int and 0 <= reasons[name] <= 1_000_000}
    return result


def main(argv=None) -> int:
    parser = argparse.ArgumentParser(prog='crew-unified antigravity')
    parser.add_argument('command', nargs='?', choices=['status', 'login', 'configure', 'models', 'setup'], default='status')
    parser.add_argument('--home', type=Path)
    parser.add_argument('--client-config', type=Path, help='Optional downloaded Google desktop registration JSON, not an account token file.')
    parser.add_argument('--timeout', type=float, default=600, help='Bounded wait for explicit Google browser consent, at most 600 seconds.')
    parser.add_argument('--no-browser', action='store_true', help='Print the authorization link for this machine instead of launching a browser.')
    parser.add_argument('--browser', choices=['default', 'aside'], default='default', help='Choose the default browser or the installed Aside browser on macOS.')
    parser.add_argument('--models', action='store_true', help='Request the direct OAuth model catalog; never run model inference.')
    args = parser.parse_args(argv)
    from .google_oauth import GoogleOAuthManager, OAuthError
    from .providers import ProviderError
    try:
        if args.client_config and args.command not in ('login', 'configure'):
            parser.error('--client-config applies only to explicit configure or login.')
        manager = GoogleOAuthManager(args.home)
        if args.client_config:
            manager.configure(_client_config(args.client_config))
        if args.command == 'configure':
            if not args.client_config:
                parser.error('configure requires --client-config; default login uses the compatibility registration.')
            report = direct_status(args.home)
        elif args.command == 'login':
            if args.models:
                parser.error('Finish login before requesting the model catalog.')
            import sys
            import webbrowser
            if args.browser == 'aside' and (sys.platform != 'darwin' or not Path('/Applications/Aside.app').is_dir()):
                raise OAuthError('setup_required')
            def opener(url):
                # This URL has only public registration data, PKCE challenge and
                # temporary state. Never print the callback code or token reply.
                print('Open this Google sign-in link on this same machine:\n' + url, file=sys.stderr, flush=True)
                if not args.no_browser:
                    try:
                        if args.browser == 'aside':
                            subprocess.run(['/usr/bin/open', '-a', '/Applications/Aside.app', url],
                                           check=True, capture_output=True, timeout=10)
                        else:
                            webbrowser.open(url)
                    except (OSError, subprocess.SubprocessError, webbrowser.Error):
                        pass  # The displayed manual link remains usable.
                return True
            report = asyncio.run(manager.login(timeout=args.timeout, open_browser=opener))
        elif args.command == 'setup':
            from .antigravity_provider import AntigravityProvider
            report = asyncio.run(AntigravityProvider(manager).setup_project())
        elif args.command == 'models' or args.models:
            report = asyncio.run(direct_available_models(args.home))
        else:
            report = direct_status(args.home)
        print(json.dumps(report, ensure_ascii=True, allow_nan=False))
        return 0 if args.command == 'configure' or report.get('authenticated') or report.get('configured') or report.get('catalog_access') == 'available' else 1
    except (OAuthError, ProviderError) as error:
        from .activity import MESSAGES, classify_error, transport_values
        oauth_messages = {'auth_cancelled': 'Google OAuth sign-in was cancelled.',
                          'unsafe_storage': 'Google OAuth storage must be private and owner controlled.',
                          'timeout': 'The Google operation timed out.',
                          'setup_required': 'Check the Google OAuth registration, callback port and private storage.',
                          'auth_required': 'Sign in with cru login for this Crew connection.',
                          'project_required': 'Run cru antigravity setup to configure this connection project.'}
        raw_code = getattr(error, 'code', None)
        code = raw_code if isinstance(raw_code, str) and raw_code in oauth_messages else classify_error(error)
        result = {'route': 'antigravity-oauth', 'code': code,
                  'message': oauth_messages.get(code, MESSAGES.get(code, MESSAGES['provider_error'])),
                  'ready': False, 'live_status': 'live_unverified'}
        transport = transport_values(getattr(error, 'transport_diagnostics', None))
        if transport is not None:
            result['transport_diagnostics'] = transport
        callback = _callback_values(error.diagnostics) if isinstance(error, OAuthError) else None
        if callback is not None:
            result['callback_diagnostics'] = callback
        print(json.dumps(result))
        return 1
    except KeyboardInterrupt:
        print(json.dumps({'route': 'antigravity-oauth', 'code': 'auth_cancelled', 'ready': False}))
        return 130
    except (OSError, ValueError, UnicodeError):
        print(json.dumps({'route': 'antigravity-oauth', 'code': 'setup_required',
                          'message': 'The selected OAuth registration or private storage is unavailable.', 'ready': False}))
        return 1


if __name__ == '__main__':
    raise SystemExit(main())
