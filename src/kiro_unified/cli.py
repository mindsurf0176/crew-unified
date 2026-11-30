"""Human-facing commands, separate from the ACP stdio entry point."""
from __future__ import annotations

import argparse
import json
import sys

from .catalog import PROVIDERS, parse_route
from .diagnostics import doctor


def main(argv: list[str] | None = None) -> int:
    arguments = list(sys.argv[1:] if argv is None else argv)
    if arguments and arguments[0] in {'login', 'status', 'models'}:
        from .opencodex_cli import main as opencodex_main
        target = 'open' if arguments[0] == 'login' else arguments[0]
        return opencodex_main([target, *arguments[1:]])
    if arguments and arguments[0] == 'opencodex':
        from .opencodex_cli import main as opencodex_main
        return opencodex_main(arguments[1:])
    # Let the existing ACP parser own its options and preserve clean protocol stdout.
    if arguments and arguments[0] == "acp":
        from . import server
        previous = sys.argv
        try:
            sys.argv = ["kiro-unified", *arguments[1:]]
            server.main()
        finally:
            sys.argv = previous
        return 0
    if arguments and arguments[0] == "antigravity":
        from .antigravity import main as antigravity_main
        return antigravity_main(arguments[1:])
    if arguments and arguments[0] == "setup":
        from .installer import main as setup_main
        return setup_main(arguments[1:])
    if arguments and arguments[0] == "test":
        from .connection_tests import main as test_main
        return test_main(arguments[1:])
    if arguments and arguments[0] == "dashboard":
        from .dashboard import main as dashboard_main
        return dashboard_main(arguments[1:])
    parser = argparse.ArgumentParser(prog="crew-unified")
    commands = parser.add_subparsers(dest="command", required=True)
    providers = commands.add_parser("providers", help="List supported transport routes.")
    providers.add_argument("--json", action="store_true")
    diagnostics = commands.add_parser("doctor", help="Check local prerequisites without authentication or inference.")
    diagnostics.add_argument("--json", action="store_true")
    diagnostics.add_argument("--route", help="Select route/model-id (login routes also accept route alone).")
    commands.add_parser("acp", help="Run the ACP stdio server; accepts --standalone.")
    commands.add_parser("dashboard", help="Open the local connection dashboard.")
    commands.add_parser("opencodex", help="Configure a local OpenCodex proxy, inspect local status or read its model catalog.")
    commands.add_parser("antigravity", help="Separate Google OAuth login, local status and direct model catalog.")
    commands.add_parser("login", help="Open the isolated OpenCodex dashboard to manage provider sign-in.")
    commands.add_parser("status", help="Show the local OpenCodex connection without network requests.")
    commands.add_parser("models", help="Fetch the local OpenCodex model catalog; no inference.")
    commands.add_parser("setup", help="Plan or install an isolated Crew environment; accepts --install.")
    commands.add_parser("test", help="Test one provider connection with an explicitly confirmed inference request.")
    if not arguments:
        parser.print_help()
        return 0
    args = parser.parse_args(arguments)
    if args.command == "providers":
        if args.json:
            print(json.dumps({"schema": 1, "providers": PROVIDERS}, ensure_ascii=False))
        else:
            for item in PROVIDERS:
                print(f"{item['route']}/{item['model']}  {item['auth']}")
            print("Model access depends on your existing account. Use doctor --route to check local prerequisites.")
        return 0
    if args.route:
        try:
            parse_route(args.route)
        except ValueError as error:
            parser.error(str(error))
    report = doctor(args.route)
    if args.json:
        print(json.dumps(report, ensure_ascii=False))
    else:
        for item in report["providers"]:
            print(f"{item['route']}: {item['readiness']} (live_unverified)")
            print(f"  {item['note']}")
        print(f"Crew unified registration: {report['crew']['unified_registration_detected']}; host connection unverified.")
        print(report["note"])
    return 0 if report["ready"] else 1


if __name__ == "__main__":
    raise SystemExit(main())
