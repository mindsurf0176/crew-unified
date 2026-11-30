"""Explicit bridge to a patched Crew Python environment; no application bundle fallback."""
from __future__ import annotations
import hashlib
import json
import os
from pathlib import Path
import secrets
import subprocess
import sys
import threading

try:
    from .private_storage import private_directory, create_private
except ImportError:  # Executed directly by an existing Crew interpreter.
    sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
    from kiro_unified.private_storage import private_directory, create_private

KEY_ENV = {'openai-api': 'OPENAI_API_KEY', 'anthropic-api': 'ANTHROPIC_API_KEY', 'gemini-api': 'GEMINI_API_KEY'}


def _refuse_controlled_overlay(home: Path) -> None:
    path = home / 'config.local.json'
    if not path.exists() and not path.is_symlink():
        return
    try:
        if path.is_symlink() or path.stat().st_size > 2_000_000:
            raise ValueError
        value = json.loads(path.read_bytes())
        if not isinstance(value, dict) or not isinstance(value.get('agent', {}), dict):
            raise ValueError
    except (OSError, ValueError):
        raise ValueError('Crew config.local.json cannot be verified. Resolve the local overlay first.') from None
    if set(value.get('agent', {})) & {'acp_backend', 'model', 'unified_models', 'unified_env'}:
        raise ValueError('Crew config.local.json overrides provider settings. Resolve those local overrides before applying a dashboard selection.')


class CrewBridge:
    def __init__(self, home: Path, *, python: Path | None = None, source: Path | None = None):
        self.home = home
        self.python, self.source = python, source
        self.lock = threading.RLock()
        self.previews: dict[str, tuple[str, dict]] = {}
        if python is None:
            explicit = os.environ.get('KIRO_UNIFIED_CREW_PYTHON')
            if explicit:
                self.python = Path(explicit)
            else:
                try:
                    pointer = json.loads((home / 'live_target.json').read_text(encoding='utf-8'))
                    checkout = Path(pointer['checkout'])
                    setup_python = pointer.get('setup_python')
                    candidate = Path(setup_python) if isinstance(setup_python, str) and setup_python else checkout / '.venv' / ('Scripts/python.exe' if os.name == 'nt' else 'bin/python')
                    if candidate.is_absolute() and candidate.is_file():
                        self.python, self.source = candidate, checkout / 'src'
                except (OSError, ValueError, KeyError, TypeError):
                    pass

    def _call(self, operation: str, **payload) -> dict:
        if self.python is None or not self.python.is_absolute() or not self.python.is_file():
            raise ValueError('Set KIRO_UNIFIED_CREW_PYTHON to the normal Python environment containing patched Crew. See the source integration guide.')
        env = dict(os.environ)
        env['KIROCREW_HOME'] = str(self.home)
        if self.source:
            env['PYTHONPATH'] = str(self.source)
        request = json.dumps({'operation': operation, 'home': str(self.home), **payload})
        try:
            result = subprocess.run([str(self.python), str(Path(__file__).resolve()), '--bridge'],
                                    input=request, capture_output=True, text=True, encoding='utf-8', timeout=80 if operation == 'test_connection' else 20, env=env)
            value = json.loads(result.stdout) if result.returncode == 0 else None
            if not isinstance(value, dict) or not value.get('ok'):
                raise ValueError
            return value
        except (OSError, ValueError, subprocess.SubprocessError):
            note = 'The connection test could not complete. Check the Crew environment; the request may have reached the provider.' if operation == 'test_connection' else 'Crew bridge is unavailable. Verify the patched Crew environment; no login or inference was attempted.'
            raise ValueError(note) from None

    def status(self) -> dict:
        try:
            self._call('status')
            config = self._read_config()
            agent = config.get('agent', {})
            ready = agent.get('acp_backend') == 'unified'
            return {'available': True, 'ready': ready, 'applied_model': agent.get('model'),
                    'note': 'Patched Crew detected; running gateway adoption and live auth are unverified.' if ready else 'Complete the source integration setup before applying a model.'}
        except ValueError as error:
            return {'available': False, 'ready': False, 'applied_model': None, 'note': str(error)}

    def save_key(self, identifier: str, route: str, key: str) -> str:
        if route not in KEY_ENV:
            raise ValueError('This route does not use API keys.')
        name = 'crew-unified-' + identifier
        self._call('save_key', name=name, key=key)
        return 'secret://' + name

    def test_connection(self, profile: dict) -> dict:
        from kiro_unified.connection_tests import run_connection_test, validate_connection
        from kiro_unified.activity import result_record
        import asyncio
        import time
        route, model = validate_connection(profile)
        started = time.monotonic()
        try:
            if self.python is not None or profile.get('vault_ref'):
                return self._call('test_connection', profile=profile)['result']
            # Official CLI login/environment keys need no host bootstrap. A saved
            # vault reference is resolved only inside the Crew interpreter above.
            return asyncio.run(run_connection_test(profile, home=self.home))
        except (OSError, ValueError):
            return result_record(route, model, code='setup_required',
                                 latency_ms=round((time.monotonic() - started) * 1000),
                                 identifier=profile.get('id'), kind='connection_test')

    def _read_snapshot(self) -> tuple[dict, bytes]:
        _refuse_controlled_overlay(self.home)
        path = self.home / 'config.json'
        try:
            if path.is_symlink() or path.stat().st_size > 2_000_000:
                raise ValueError
            with path.open('rb') as stream:
                raw = stream.read(2_000_001)
            if len(raw) > 2_000_000:
                raise ValueError
            value = json.loads(raw)
            if not isinstance(value, dict) or not isinstance(value.get('agent', {}), dict):
                raise ValueError
            return value, raw
        except (OSError, ValueError):
            raise ValueError('Crew config.json is missing or invalid. Complete Crew setup first.') from None

    def _read_config(self) -> dict:
        return self._read_snapshot()[0]

    def preview(self, profile: dict) -> dict:
        status = self.status()
        selected = next((c for c in profile['connections'] if c['id'] == profile.get('selected_id')), None)
        if not selected:
            return {'ready': False, 'preview_id': None, 'changes': [], 'notes': ['Select a saved connection first.']}
        if not status['ready']:
            return {'ready': False, 'preview_id': None, 'changes': [], 'notes': [status['note']]}
        current, raw_snapshot = self._read_snapshot()
        agent = current['agent']
        model = selected['route'] + '/' + selected['model']
        models = list(dict.fromkeys([*agent.get('unified_models', []), *[c['route'] + '/' + c['model'] for c in profile['connections']]]))
        env = dict(agent.get('unified_env', {}))
        if selected['route'] in KEY_ENV and selected.get('vault_ref'):
            env[KEY_ENV[selected['route']]] = selected['vault_ref']
        changes = {'model': model, 'unified_models': models, 'unified_env': env}
        digest = hashlib.sha256(raw_snapshot).hexdigest()
        token = secrets.token_urlsafe(24)
        with self.lock:
            self.previews.clear()
            self.previews[token] = (digest, changes)
        return {'ready': True, 'preview_id': token,
                'changes': [{'field': 'agent.' + key, 'before': agent.get(key), 'after': value} for key, value in changes.items() if agent.get(key) != value],
                'notes': ['Only the selected model, model catalog and vault references change. Existing sessions may retain their current model.',
                          'Live authentication and model access have not been checked.']}

    def apply(self, token: str, directory: Path) -> dict:
        with self.lock:
            pending = self.previews.pop(token, None)
            if not pending:
                raise ValueError('Preview expired. Preview the changes again.')
            self._call('apply', expected_digest=pending[0], changes=pending[1])
        return {'applied': True, 'note': 'Crew model settings saved with a private backup. Existing sessions may retain their current model.'}


def _bridge_main() -> int:
    try:
        raw = sys.stdin.buffer.read(32769)
        if len(raw) > 32768:
            raise ValueError
        request = json.loads(raw)
        from kiro_crew.agent_sdk.backends import ACP_BACKEND_UNIFIED
        from kiro_crew.secrets.vault import SecretVault
        if ACP_BACKEND_UNIFIED != 'unified':
            raise ValueError
        if request['operation'] == 'test_connection':
            import asyncio
            from kiro_unified.connection_tests import run_connection_test, validate_connection
            from kiro_crew.config import KiroCrewConfig
            from kiro_crew.mcp_gateway.secret_uri import resolve_secret_uris
            profile, home = request['profile'], Path(request['home'])
            route, _ = validate_connection(profile)
            names = {KEY_ENV[route]} if route in KEY_ENV else set()
            if route == 'gemini-api':
                names.add('GOOGLE_API_KEY')
            mapping = getattr(KiroCrewConfig.load().agent, 'unified_env', {})
            selected = {name: value for name, value in mapping.items() if name in names}
            if profile.get('vault_ref'):
                if route not in KEY_ENV:
                    raise ValueError
                selected = {KEY_ENV[route]: profile['vault_ref']}
            if any(not isinstance(value, str) or not value.startswith('secret://') for value in selected.values()):
                raise ValueError
            credentials, _ = resolve_secret_uris(selected, home, subject='crew-unified connection test')
            result = asyncio.run(run_connection_test(profile, credentials=credentials, home=home))
            print(json.dumps({'ok': True, 'result': result}, ensure_ascii=True, allow_nan=False))
            return 0
        if request['operation'] == 'save_key':
            name, key = request['name'], request['key']
            import re
            if not re.fullmatch(r'crew-unified-[a-zA-Z0-9-]{1,64}', name) or not isinstance(key, str) or not 0 < len(key) <= 16384:
                raise ValueError
            SecretVault(Path(request['home'])).set_sync(name, key)
        elif request['operation'] == 'apply':
            from kiro_crew.config.loader_document import update_config_locked
            home = Path(request['home'])
            path = home / 'config.json'
            changes = request['changes']
            if not isinstance(changes, dict) or set(changes) != {'model', 'unified_models', 'unified_env'}:
                raise ValueError
            directory = home / 'auth-store-staging' / 'crew-unified-dashboard'
            private_directory(directory)

            def mutate(config):
                # Crew calls this while holding its authoritative config.json.lock.
                _refuse_controlled_overlay(home)
                if path.is_symlink():
                    raise ValueError
                raw = path.read_bytes()
                if hashlib.sha256(raw).hexdigest() != request['expected_digest']:
                    raise ValueError
                if config.get('agent', {}).get('acp_backend') != 'unified':
                    raise ValueError
                backup = directory / ('config-backup-' + secrets.token_hex(8) + '.json')
                create_private(backup, raw, max_bytes=2_000_000)
                config['agent'].update(changes)
                return config

            update_config_locked(path, mutate=mutate, fsync=True)
        elif request['operation'] != 'status':
            raise ValueError
        print(json.dumps({'ok': True}))
        return 0
    except Exception:
        # Never echo key input or third-party exception contents.
        print(json.dumps({'ok': False}))
        return 1


if __name__ == '__main__':
    raise SystemExit(_bridge_main())
