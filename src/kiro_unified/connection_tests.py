"""Explicit, bounded model connection probes. No automatic login or fallback."""
from __future__ import annotations
import argparse
import asyncio
import json
import os
from pathlib import Path
import tempfile
import time

from .activity import ActivityStore, ObservedProvider, classify_error, result_record, safe_model, transport_values
from .catalog import parse_route

TEST_TIMEOUT = 45
TEST_MESSAGES = [{'role': 'user', 'content': 'Connection check only. Return the final text CREW_UNIFIED_OK. Do not request or execute tools.'}]


def validate_connection(profile: dict) -> tuple[str, str]:
    if not isinstance(profile, dict) or set(profile) - {'id', 'route', 'model', 'label', 'vault_ref', 'updated_at'}:
        raise ValueError('Choose a saved model connection.')
    route, model = profile.get('route'), profile.get('model')
    if not isinstance(route, str) or safe_model(model) != model:
        raise ValueError('Choose a valid provider and model identifier.')
    parse_route(route + '/' + model)
    reference = profile.get('vault_ref')
    if reference is not None and (not isinstance(reference, str) or not reference.startswith('secret://') or len(reference) > 200):
        raise ValueError('The saved credential reference is invalid.')
    return route, model


async def run_connection_test(profile: dict, *, credentials=None, home: Path | None = None,
                              provider_factory=None, timeout: float = TEST_TIMEOUT) -> dict:
    """One fixed no-tool inference, with all output/errors replaced by safe metadata."""
    from .providers import make_provider
    route, model = validate_connection(profile)
    started, code, usage, auth_binding = time.monotonic(), 'ok', None, None
    provider, transport = None, None
    try:
        async with asyncio.timeout(timeout):
            if route == 'antigravity-oauth' and provider_factory is None:
                from .google_oauth import GoogleOAuthManager
                from .antigravity_provider import AntigravityProvider
                manager = GoogleOAuthManager(home)
                auth_binding = (await manager.credential_snapshot())['binding']
                provider = AntigravityProvider(manager)
            elif route == 'opencodex' and provider_factory is None:
                from .opencodex_provider import OpenCodexProvider
                provider = OpenCodexProvider(home)
            else:
                provider = (provider_factory or make_provider)(route, credentials=credentials)
            if isinstance(provider, ObservedProvider):
                provider.record_activity = False  # Store the final probe verdict exactly once below.
            with tempfile.TemporaryDirectory(prefix='crew-connection-test-', dir=os.environ.get('KIRO_UNIFIED_SCRATCH')) as work:
                action = await provider.generate(TEST_MESSAGES, [], model=model, cwd=work)
                usage = getattr(provider, 'latest_usage', None)
                if auth_binding is not None:
                    await manager.validate_snapshot(auth_binding)
                if getattr(action, 'tool', None) or not isinstance(getattr(action, 'text', None), str) or not action.text.strip():
                    code = 'invalid_response'
    except asyncio.CancelledError:
        raise
    except Exception as error:
        code = classify_error(error)
        transport = transport_values(getattr(error, 'transport_diagnostics', None))
    if transport is None and provider is not None:
        transport = transport_values(getattr(provider, 'latest_transport', None))
    result = result_record(route, model, code=code, latency_ms=round((time.monotonic() - started) * 1000),
                           usage=usage, identifier=profile.get('id'), kind='connection_test', auth_binding=auth_binding,
                           transport_diagnostics=transport)
    if home is not None:
        try:
            ActivityStore(home).append(result)
            result['activity_saved'] = True
        except (OSError, ValueError, TypeError):
            result['activity_saved'] = False
    return result


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog='crew-unified test')
    parser.add_argument('--route', required=True, help='Explicit provider/model ID; no provider fallback.')
    parser.add_argument('--confirm', action='store_true', help='Send one real bounded request using existing credentials; API billing may apply.')
    parser.add_argument('--home', type=Path, help='Store only safe activity metadata under this Crew home.')
    parser.add_argument('--json', action='store_true', help='Print the sanitized JSON result (also the default).')
    args = parser.parse_args(argv)
    if not args.confirm:
        parser.error('Pass --confirm to send one real request. No login or inference was attempted.')
    try:
        route, model = parse_route(args.route)
        result = asyncio.run(run_connection_test({'route': route, 'model': model}, home=args.home))
    except (ValueError, OSError):
        parser.exit(2, 'Choose a valid provider/model connection and a writable private home.\n')
    print(json.dumps(result, ensure_ascii=True, allow_nan=False))
    return 0 if result['status'] == 'success' else 1


if __name__ == '__main__':
    raise SystemExit(main())
