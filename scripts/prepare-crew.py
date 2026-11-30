#!/usr/bin/env python3
"""Verify the pinned Crew source patch; change a separate checkout only with --apply."""
from __future__ import annotations

import argparse
import hashlib
import json
import os
import shlex
import subprocess
from pathlib import Path
from typing import Any

PRODUCT = Path(__file__).resolve().parents[1]


def git(checkout: Path, *args: str) -> str:
    result = subprocess.run(['git', '-C', str(checkout), *args], text=True, capture_output=True)
    if result.returncode:
        raise ValueError('Git check failed: ' + (result.stderr.strip() or ' '.join(args)))
    return result.stdout.strip()


def known_live_roots() -> set[Path]:
    """Read only source-target pointers, never tokens, credentials or transcripts."""
    homes = {Path.home() / '.kiro' / 'crew'}
    if os.environ.get('KIROCREW_HOME'):
        homes.add(Path(os.environ['KIROCREW_HOME']).expanduser())
    roots = set()
    if os.environ.get('KIROCREW_PROJECT_DIR'):
        roots.add(Path(os.environ['KIROCREW_PROJECT_DIR']).expanduser().resolve())
    for home in homes:
        pointer = home / 'live_target.json'
        if not pointer.exists():
            continue
        try:
            value = json.loads(pointer.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            raise ValueError('A source-target pointer cannot be verified; check it before preparing Crew.') from None
        checkout = value.get('checkout') if isinstance(value, dict) else None
        if isinstance(checkout, str):
            roots.add(Path(checkout).expanduser().resolve())
    return roots


def prepare(checkout: Path, patch: Path, manifest: dict[str, Any], *, apply: bool = False,
            live_roots: set[Path] | None = None) -> dict[str, Any]:
    checkout = checkout.expanduser().resolve()
    if not checkout.is_dir():
        raise ValueError('Pass an existing, separate upstream Crew checkout; this command never clones.')
    if checkout == PRODUCT or any(checkout == path.resolve() for path in (known_live_roots() if live_roots is None else live_roots)):
        raise ValueError('Refusing a known live or product checkout. Prepare a separate clean checkout.')
    top = Path(git(checkout, 'rev-parse', '--show-toplevel')).resolve()
    if top != checkout:
        raise ValueError('Pass the exact repository root, not a child directory.')
    if git(checkout, 'rev-parse', 'HEAD') != manifest['base_commit']:
        raise ValueError('Wrong Crew base. This patch requires ' + manifest['tag'] + ' at ' + manifest['base_commit'])
    if git(checkout, 'status', '--porcelain=v1', '--untracked-files=normal'):
        raise ValueError('Crew checkout is dirty; preserve its work and use a separate clean checkout.')
    if hashlib.sha256(patch.read_bytes()).hexdigest() != manifest['patch_sha256']:
        raise ValueError('Patch checksum differs from the reviewed integration manifest.')
    git(checkout, 'apply', '--check', '--whitespace=error-all', str(patch.resolve()))
    if apply:
        git(checkout, 'apply', '--whitespace=error-all', str(patch.resolve()))
    return {'checkout': str(checkout), 'base_commit': manifest['base_commit'],
            'patch_sha256': manifest['patch_sha256'], 'result': 'applied' if apply else 'verified-plan',
            'changed_checkout': apply}


def bootstrap_commands(checkout: Path, *, python: str = 'python3.12') -> list[str]:
    """Instructions only: no venv, network installation, config edit or service restart."""
    checkout = checkout.resolve()
    interpreter = checkout / '.venv' / ('Scripts/python.exe' if os.name == 'nt' else 'bin/python')
    q = (lambda value: "'" + value.replace("'", "''") + "'") if os.name == 'nt' else shlex.quote
    invoke = '& ' if os.name == 'nt' else ''
    return [
        f'{invoke}{q(python)} -m venv {q(str(checkout / ".venv"))}',
        f'{invoke}{q(str(interpreter))} -m pip install -e {q(str(PRODUCT))} -e {q(str(checkout))}',
        f'npm --prefix {q(str(checkout / "website"))} ci',
        f'npm --prefix {q(str(checkout / "website"))} run build',
        f'{invoke}{q(str(interpreter))} -m kiro_crew.frontend stage {q(str(checkout))}',
    ]


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('checkout', type=Path, help='separate, pristine upstream v0.13.1 checkout')
    parser.add_argument('--apply', action='store_true', help='apply only after all checks pass; default checks without writing')
    parser.add_argument('--python', default='python3.12', help='normal user-managed interpreter used in printed bootstrap commands')
    args = parser.parse_args()
    manifest = json.loads((PRODUCT / 'integrations/kiro-crew/manifest.json').read_text(encoding="utf-8"))
    try:
        result = prepare(args.checkout, PRODUCT / 'patches/kiro-crew.patch', manifest, apply=args.apply)
    except (OSError, ValueError, KeyError) as error:
        parser.exit(2, str(error) + '\n')
    result['bootstrap_commands'] = bootstrap_commands(args.checkout, python=args.python)
    result['not_done'] = ['dependency installation', 'frontend build', 'Crew configuration', 'MCP approvals',
                          'gateway or desktop restart', 'fresh desktop installation verification']
    print(json.dumps(result, indent=2))


if __name__ == '__main__':
    main()
