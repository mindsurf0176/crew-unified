"""Explicit OpenCodex setup; never starts the proxy or imports its accounts."""
from __future__ import annotations

import argparse
import asyncio
import json
from pathlib import Path
import sys

from .opencodex_config import OpenCodexConfigError, configure_connection, connection_status, fetch_models


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog='cru opencodex')
    commands = parser.add_subparsers(dest='command', required=True)
    configure = commands.add_parser('configure', help='Save an explicit loopback OpenCodex connection without starting it.')
    configure.add_argument('--base-url', required=True, help='http://127.0.0.1:PORT/v1')
    configure.add_argument('--replace', action='store_true', help='Explicitly replace a different saved connection.')
    credentials = configure.add_mutually_exclusive_group()
    credentials.add_argument('--api-key-stdin', action='store_true', help='Read the local proxy key from stdin, never a command-line argument.')
    credentials.add_argument('--clear-api-key', action='store_true', help='Explicitly remove a previously stored local proxy key.')
    commands.add_parser('status', help='Inspect only Crew-owned local connection metadata; no network request.')
    commands.add_parser('models', help='Read the configured local proxy model catalog; no inference or login.')
    prepare = commands.add_parser('prepare', help='Create a new isolated OpenCodex profile; never imports existing accounts or changes global clients.')
    prepare.add_argument('--port', type=int, required=True)
    prepare.add_argument('--ocx-bin', type=Path, help='Installed external OpenCodex CLI executable.')
    prepare.add_argument('--cache-home', type=Path, help='Explicit private cache directory; the choice is persisted. Use an approved SSD path for large downloads.')
    commands.add_parser('start', help='Start only this isolated profile in the foreground; preserves agent/CI markers and accepts no prompts.')
    commands.add_parser('stop', help='Use official ocx stop for this isolated profile only.')
    commands.add_parser('open', help='Open the configured dashboard without starting a proxy or accepting prompts.')
    login = commands.add_parser('login', help='Human terminal only: separate login in this profile. Agent/CI Google login is refused; no risk/consent flags are supplied.')
    login.add_argument('provider', help='Explicit OpenCodex provider, for example google-antigravity. The person must review every consent prompt.')
    for name, command in commands.choices.items():
        command.add_argument('--home', type=Path, help='Crew home; defaults to KIROCREW_HOME or ~/.kiro/crew.')
        if name not in {'start', 'login'}:
            command.add_argument('--json', action='store_true')
    args = parser.parse_args(argv)
    try:
        if args.command in {'prepare', 'start', 'stop', 'open', 'login'}:
            from .opencodex_runtime import prepare_profile, run_profile, open_profile
            if args.command == 'prepare':
                report = prepare_profile(home=args.home, port=args.port, ocx_bin=args.ocx_bin, cache_home=args.cache_home)
            elif args.command == 'open':
                report = open_profile(args.home)
            else:
                return run_profile(args.command, home=args.home, provider=getattr(args, 'provider', None))
        elif args.command == 'configure':
            key = '' if args.clear_api_key else None
            if args.api_key_stdin:
                key = sys.stdin.read(4098)
                if key.endswith('\n'):
                    key = key[:-1]
                    if key.endswith('\r'):
                        key = key[:-1]
            report = configure_connection(args.base_url, api_key=key, home=args.home, replace=args.replace)
        elif args.command == 'status':
            report = connection_status(args.home)
            from .opencodex_runtime import profile_status, _root
            marker = _root(args.home) / 'profile.json'
            if marker.exists() or marker.is_symlink():
                try:
                    report['runtime'] = profile_status(args.home)
                except OpenCodexConfigError:
                    report['runtime'] = {'configured': False, 'code': 'setup_required', 'owned_profile': True}

        else:
            report = asyncio.run(fetch_models(args.home))
    except (OpenCodexConfigError, OSError, ValueError) as error:
        code = getattr(error, 'code', 'setup_required')
        if code not in {'setup_required', 'auth_required', 'network_error', 'provider_error', 'human_action_required'}:
            code = 'setup_required'
        print(json.dumps({'ok': False, 'code': code,
                          'note': str(error) if isinstance(error, OpenCodexConfigError) else 'Check the private Crew connection store. No upstream login, proxy startup or inference was attempted.'}))
        return 1
    if args.json:
        print(json.dumps(report, ensure_ascii=False))
    elif args.command == 'models':
        for model in report['models']:
            print('opencodex/' + model)
        print('Read the local model catalog only. Model availability does not prove provider authentication or inference access.')
    elif args.command == 'open':
        print('Configured OpenCodex dashboard opened.' if report['opened'] else 'Open the configured OpenCodex dashboard in your browser.')
        print('No proxy was started; login and consent are human actions.')
    else:
        print('OpenCodex connection: ' + ('configured' if report['configured'] else 'setup required'))
        if report.get('base_url'):
            print(report['base_url'])
        if report.get('cache_home'):
            print('Runtime cache: ' + report['cache_home'])
        print('OpenCodex manages upstream accounts. No network request or inference was made.')
    return 0 if report.get('configured', args.command in {'models', 'open'}) else 1


if __name__ == '__main__':
    raise SystemExit(main())
