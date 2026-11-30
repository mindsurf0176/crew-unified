"""Fixed setup operations executed only inside the newly installed Crew venv."""
from __future__ import annotations

import json
import os
from pathlib import Path
import sys
import uuid
from datetime import datetime, timezone
from copy import deepcopy

from .private_storage import private_directory, create_private, read_private

FIELDS = ('acp_backend', 'model', 'unified_models', 'sandbox', 'sandbox_readonly_paths')
MAX_CONFIG = 2_000_000
MANAGED_STUBS = ('kirocrew-core', 'kirocrew-cron', 'kirocrew-guide', 'kirocrew-mate')
BROKER_FIELDS = ('stub_servers', 'enabled', 'socket_path')


class ManagedBrokerOptOut(ValueError):
    pass


def _safe_config(home: Path) -> None:
    path = home / 'config.json'
    if path.is_symlink() or path.exists() and path.stat().st_size > MAX_CONFIG:
        raise ValueError('Unsafe configuration file.')
    overlay = home / 'config.local.json'
    if overlay.exists() or overlay.is_symlink():
        if overlay.is_symlink() or overlay.stat().st_size > MAX_CONFIG:
            raise ValueError('Unsafe local overlay.')
        value = json.loads(overlay.read_bytes())
        if (not isinstance(value, dict) or not isinstance(value.get('agent', {}), dict)
                or not isinstance(value.get('mcp_gateway', {}), dict)
                or set(value.get('agent', {})) & set(FIELDS)
                or set(value.get('mcp_gateway', {})) & set(BROKER_FIELDS)):
            raise ValueError('Local overlay overrides setup-owned fields.')
        overrides = value.get('mcp_gateway', {}).get('stub_overrides', {})
        if not isinstance(overrides, dict) or any(not isinstance(v, bool) for v in overrides.values()):
            raise ValueError('Invalid local MCP broker overrides.')
        if any(overrides.get(name) is False for name in MANAGED_STUBS):
            raise ManagedBrokerOptOut('Existing managed MCP routing opt-out is preserved.')


def change_fields(config: dict, changes: dict) -> tuple[dict, dict]:
    """Pure field projection shared by actual locked setup and regression tests."""
    agent = config.setdefault('agent', {})
    if not isinstance(agent, dict):
        raise ValueError('Invalid agent config.')
    before = {name: {'present': name in agent, 'value': agent.get(name)} for name in changes}
    agent.update(changes)
    return config, before


def restore_fields(config: dict, before: dict, applied: dict) -> tuple[dict, list[str], list[str]]:
    agent = config.setdefault('agent', {})
    if not isinstance(agent, dict):
        raise ValueError('Invalid agent config.')
    restored, preserved = [], []
    for name, expected in applied.items():
        if name not in FIELDS:
            raise ValueError('Invalid rollback field.')
        if name not in agent or agent[name] != expected:
            preserved.append(name)
            continue
        previous = before[name]
        if previous['present']:
            agent[name] = previous['value']
        else:
            agent.pop(name, None)
        restored.append(name)
    return config, restored, preserved




def change_broker_fields(config: dict, *, socket_path: str | None = None) -> tuple[dict, dict, dict, bool]:
    """Add managed host routes; own only changed leaf fields, never the section."""
    present = 'mcp_gateway' in config
    gateway = config.setdefault('mcp_gateway', {})
    if not isinstance(gateway, dict):
        raise ValueError('Invalid MCP gateway config.')
    legacy = gateway.get('poolable_servers', []) if gateway.get('enabled') is True else []
    roster = gateway.get('stub_servers', legacy)
    overrides = gateway.get('stub_overrides', {})
    if (not isinstance(roster, list) or len(roster) > 200 or any(not isinstance(v, str) for v in roster)
            or not isinstance(overrides, dict) or any(not isinstance(v, bool) for v in overrides.values())
            or 'enabled' in gateway and not isinstance(gateway['enabled'], bool)):
        raise ValueError('Invalid MCP broker fields.')
    if any(overrides.get(name) is False for name in MANAGED_STUBS):
        raise ManagedBrokerOptOut('Existing managed MCP routing opt-out is preserved.')
    desired = list(dict.fromkeys([*roster, *MANAGED_STUBS]))
    changes = {}
    if desired != roster or 'stub_servers' not in gateway:
        changes['stub_servers'] = desired
    # Routing does not imply pooling. Never enable sharing automatically and
    # preserve an existing operator's explicit pooling setting.
    if 'enabled' not in gateway:
        changes['enabled'] = False
    if socket_path is not None and not gateway.get('socket_path'):
        changes['socket_path'] = socket_path
    before = {name: {'present': name in gateway, 'value': gateway.get(name)} for name in changes}
    gateway.update(deepcopy(changes))
    return config, before, changes, present


def restore_broker_fields(config: dict, before: dict, applied: dict, section_present: bool) -> tuple[dict, list[str], list[str]]:
    if not applied:
        return config, [], []
    gateway = config.get('mcp_gateway')
    if gateway is None:
        return config, [], ['mcp_gateway.' + name for name in applied]
    if not isinstance(gateway, dict):
        raise ValueError('Invalid MCP gateway config.')
    restored, preserved = [], []
    for name, expected in applied.items():
        if name not in BROKER_FIELDS:
            raise ValueError('Invalid broker rollback field.')
        full_name = 'mcp_gateway.' + name
        if name not in gateway or gateway[name] != expected:
            preserved.append(full_name); continue
        previous = before[name]
        if previous['present']:
            gateway[name] = previous['value']
        else:
            gateway.pop(name, None)
        restored.append(full_name)
    if not section_present and not gateway:
        config.pop('mcp_gateway', None)
    return config, restored, preserved


def _seed_initial_profile(home: Path, model: str) -> bool:
    """Populate only an absent profile file; existing user choices are retained."""
    from .catalog import parse_route, PROVIDERS
    directory = home / 'auth-store-staging/crew-unified-dashboard'
    path = directory / 'profiles.json'
    if path.exists() or path.is_symlink():
        return False
    private_directory(directory)
    route, native = parse_route(model)
    identifier = str(uuid.uuid4())
    entry = {'id': identifier, 'route': route, 'model': native,
             'label': next(item['name'] for item in PROVIDERS if item['route'] == route),
             'updated_at': datetime.now(timezone.utc).isoformat()}
    try:
        create_private(path, json.dumps({'connections': [entry], 'selected_id': identifier}).encode())
    except FileExistsError:
        return False  # An owner-created profile won the race; never replace it.
    return True


def configure(home: Path, root: Path, model: str, codex_bin: str | None, *, record_path: Path | None = None) -> dict:
    from kiro_crew.config.loader_document import update_config_locked
    from kiro_crew.acp.harness.unified import UnifiedHarness
    from .catalog import parse_route
    parse_route(model)
    if not home.is_dir():
        home.mkdir(parents=True, mode=0o700)
    directory = private_directory(home / 'auth-store-staging' / 'crew-unified-setup')
    target = record_path or directory / ('rollback-' + uuid.uuid4().hex + '.json')
    import re
    if target.parent != directory or not re.fullmatch(r'rollback-[a-f0-9]{32}\.json', target.name):
        raise ValueError('Invalid configuration transaction journal.')
    from .installer import broker_socket_path
    socket_path = broker_socket_path(home)
    record = {}
    required = [str(root), *[str(path) for path in UnifiedHarness._runtime_paths()]]

    def mutate(config):
        _safe_config(home)
        current = config.get('agent', {})
        if not isinstance(current, dict) or current.get('sandbox') == 'off':
            raise ValueError('Setup will not weaken a disabled or invalid sandbox.')
        existing = current.get('sandbox_readonly_paths', [])
        if not isinstance(existing, list) or any(not isinstance(value, str) for value in existing):
            raise ValueError('Invalid protected runtime paths.')
        paths = list(dict.fromkeys([*existing, *required]))
        models = current.get('unified_models', [])
        if not isinstance(models, list):
            raise ValueError('Invalid model catalog.')
        changes = {'acp_backend': 'unified', 'model': model,
                   'unified_models': list(dict.fromkeys([*models, model])),
                   'sandbox': current.get('sandbox', 'strict'), 'sandbox_readonly_paths': paths}
        result, broker_before, broker_applied, broker_present = change_broker_fields(config, socket_path=str(socket_path))
        result, before = change_fields(result, changes)
        record.update(schema=2, home=str(home), root=str(root), before=before, applied=changes,
                      broker_before=broker_before, broker_applied=broker_applied, broker_section_present=broker_present)
        create_private(target, json.dumps(record).encode('utf-8'), max_bytes=MAX_CONFIG)
        if os.name != 'nt':
            fd = os.open(directory, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW)
            try:
                os.fsync(fd)  # Persist the journal name before committing config.
            finally:
                os.close(fd)
        return result

    update_config_locked(home / 'config.json', mutate=mutate, fsync=True)
    # The dashboard's read-only source detector can now locate this isolated env.
    pointer = home / 'live_target.json'
    if pointer.exists() or pointer.is_symlink():
        # Existing user source pointers are never replaced by a setup helper.
        pass
    else:
        # Crew checkout's .venv locator is not assumed: setup uses an explicit
        # interpreter in its generated dashboard launcher below.
        create_private(pointer, json.dumps({'checkout': str(root / 'crew-source'),
                                           'setup_python': str(root / 'venv/bin/python')}).encode())
    seeded = _seed_initial_profile(home, model)
    return {'ok': True, 'rollback_record': str(target), 'fields': list(record['applied']), 'profile_seeded': seeded}


def rollback(home: Path, record_path: Path) -> dict:
    from kiro_crew.config.loader_document import update_config_locked
    allowed = home / 'auth-store-staging/crew-unified-setup'
    if record_path.parent != allowed or not record_path.name.startswith('rollback-'):
        raise ValueError('Invalid rollback record location.')
    try:
        record = json.loads(read_private(record_path, max_bytes=MAX_CONFIG))
    except FileNotFoundError:
        return {'ok': True, 'restored_fields': [], 'preserved_changed_fields': [], 'note': 'Configuration transaction never created its journal; no config fields changed.'}
    if record.get('home') != str(home):
        raise ValueError('Rollback record belongs to another home.')
    restored, preserved = [], []
    def mutate(config):
        _safe_config(home)
        result, restored_fields, preserved_fields = restore_fields(config, record['before'], record['applied'])
        result, broker_restored, broker_preserved = restore_broker_fields(result, record.get('broker_before', {}),
                record.get('broker_applied', {}), record.get('broker_section_present', True))
        restored.extend([*restored_fields, *broker_restored]); preserved.extend([*preserved_fields, *broker_preserved])
        return result
    update_config_locked(home / 'config.json', mutate=mutate, fsync=True)
    return {'ok': True, 'restored_fields': restored, 'preserved_changed_fields': preserved}


def preflight() -> dict:
    if os.name == 'nt':
        raise ValueError('Native Windows full host has no OS credential isolation.')
    from kiro_crew.acp.launch import _sandbox_preflight
    hidden = _sandbox_preflight('unified', 'strict')
    if not hidden:
        raise ValueError('Unified credential masks were not resolved.')
    return {'ok': True, 'sandbox_preflight': True}


def main(argv=None) -> int:
    args = sys.argv[1:] if argv is None else argv
    try:
        raw = sys.stdin.buffer.read(MAX_CONFIG + 1)
        if len(raw) > MAX_CONFIG or len(args) != 1:
            raise ValueError
        value = json.loads(raw)
        home = Path(value['home'])
        if not home.is_absolute():
            raise ValueError
        if args[0] == 'preflight':
            response = preflight()
        elif args[0] == 'configure':
            response = configure(home, Path(value['root']), value['model'], value.get('codex_bin'),
                                 record_path=Path(value['rollback_record']) if value.get('rollback_record') else None)
        elif args[0] == 'rollback':
            response = rollback(home, Path(value['rollback_record']))
        else:
            raise ValueError
        print(json.dumps(response))
        return 0
    except Exception as error:
        response = {'ok': False}
        if isinstance(error, ManagedBrokerOptOut):
            response['code'] = 'managed_mcp_opt_out'
        print(json.dumps(response))
        return 1


if __name__ == '__main__':
    raise SystemExit(main())
