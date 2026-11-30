"""Owned, clean OpenCodex profile lifecycle; no global client/account imports.

The supported external CLI remains responsible for its own account consent.
This module does not install it, start a service, acknowledge prompts or log in
for an agent. All profile writes are below Crew's masked auth-store-staging.
"""
from __future__ import annotations

import json
import os
from pathlib import Path
import re
import secrets
import shutil
import subprocess
import sys
import webbrowser

from .opencodex_config import (OpenCodexConfigError, configure_connection,
                               connection_path, load_connection)
from .private_storage import private_directory, read_private, create_private
from .processes import native_argv

# Source-pinned OpenCodex 2.100.8 src/cli/agent-driven.ts AGENT_ENV_VARS.
# Preserve values, including empty markers. Never strip a marker to appear human.
AGENT_MARKERS = (
    'CLAUDECODE', 'CLAUDE_CODE_ENTRYPOINT', 'CLAUDE_CODE_SSE_PORT',
    'CODEX_THREAD_ID', 'CODEX_SHELL', 'CODEX_CI', 'CODEX_SANDBOX', 'CODEX_SANDBOX_NETWORK_DISABLED',
    'CURSOR_TRACE_ID', 'CURSOR_SESSION_TOKEN', 'CURSOR_AGENT', 'AIDER_CHAT',
    'OPENCODE_BIN_PATH', 'GEMINI_CLI', 'REPL_ID', 'CI', 'GITHUB_ACTIONS',
    'GITLAB_CI', 'BUILDKITE', 'JENKINS_URL', 'TEAMCITY_VERSION', 'CODESPACES',
)
SAFE_ENV = {'PATH', 'SystemRoot', 'SYSTEMROOT', 'WINDIR', 'COMSPEC', 'PATHEXT',
            'LANG', 'LC_ALL', 'LC_CTYPE', 'TZ', 'TERM', 'COLORTERM', 'TMPDIR', 'TEMP', 'TMP'}
PROFILE_NAME = 'crew-unified-opencodex'


def _root(home: Path | None = None) -> Path:
    return connection_path(home).parent / 'runtime'


def _absolute(value: str | Path) -> Path:
    path = Path(value).expanduser()
    if not path.is_absolute() or path == Path(path.anchor):
        raise OpenCodexConfigError('Runtime paths must be absolute private directories, not filesystem roots.')
    return path


def _binary(value: str | Path | None) -> str:
    candidate = str(value) if value else shutil.which('ocx')
    if not candidate:
        raise OpenCodexConfigError('Install OpenCodex separately and pass --ocx-bin if it is absent from PATH.')
    try:
        path = Path(candidate).expanduser().resolve(strict=True)
        if not path.is_file() or (os.name != 'nt' and not os.access(path, os.X_OK)):
            raise ValueError
        return str(path)
    except (OSError, ValueError, RuntimeError):
        raise OpenCodexConfigError('The selected OpenCodex CLI executable is unavailable.') from None


def _config(port: int) -> dict:
    # Installed source: config/paths.ts, types/config.ts, schema/leaf-validators.ts.
    return {'port': port, 'hostname': '127.0.0.1', 'providers': {},
            'clientIntegrations': {'codex': False, 'grok': False, 'claude-desktop': False},
            'codexAutoStart': False, 'codexShimAutoRestore': False, 'syncResumeHistory': False,
            'claudeCode': {'enabled': False, 'injectAgents': False, 'systemEnv': False},
            'tokenGuardian': {'enabled': False}, 'telemetry': {'decision': 'declined'},
            'preferModelAliasIds': False, 'defaultModelAliases': False,
            'combos': {}, 'routingProfiles': {}, 'subagentModelFallbackByModel': {},
            'oauthAccountFailover': {'enabled': False},
            'fallback': {'model': False, 'provider': False, 'providers': {}, 'routes': {}, 'devices': {}}}


def _check_config(profile: dict, root: Path) -> None:
    value = json.loads(read_private(root / 'opencodex/config.json', max_bytes=2 * 1024 * 1024))
    expected = _config(profile['port'])
    def matches(actual, required):
        if type(actual) is not type(required):
            return False
        if isinstance(required, dict):
            if not required:
                return not actual  # Routing/fallback override maps must stay empty.
            return all(key in actual and matches(actual[key], value) for key, value in required.items())
        return actual == required
    if not isinstance(value, dict) or any(name != 'providers' and not matches(value.get(name), setting)
                                          for name, setting in expected.items()):
        raise OpenCodexConfigError('The owned OpenCodex isolation settings changed. Review them before starting or logging in.')


def load_profile(home: Path | None = None) -> dict:
    root = _root(home)
    try:
        value = json.loads(read_private(root / 'profile.json', max_bytes=8192))
        if not isinstance(value, dict) or set(value) != {'schema', 'binary', 'port', 'cache_home'} or type(value.get('schema')) is not int or value['schema'] != 1:
            raise ValueError
        if type(value['port']) is not int or not 1 <= value['port'] <= 65535:
            raise ValueError
        value['binary'] = _binary(value['binary'])
        _absolute(value['cache_home'])
        for directory in (root, *(root / name for name in ('home', 'opencodex', 'codex', 'xdg-config', 'xdg-data', 'owner-registry')), _absolute(value['cache_home'])):
            if not directory.is_dir():
                raise ValueError
            private_directory(directory)
        _check_config(value, root)
        connection = load_connection(home)
        if connection['base_url'] != f"http://127.0.0.1:{value['port']}/v1" or not connection.get('api_key'):
            raise ValueError
        return value
    except (OSError, ValueError, TypeError):
        raise OpenCodexConfigError('The owned OpenCodex runtime profile is missing or inconsistent. Prepare it explicitly before use.') from None


def prepare_profile(*, home: Path | None = None, port: int, ocx_bin: str | Path | None = None,
                    cache_home: str | Path | None = None) -> dict:
    if type(port) is not int or not 1 <= port <= 65535:
        raise OpenCodexConfigError('Choose an explicit local proxy port from 1 through 65535.')
    root = _root(home)
    marker = root / 'profile.json'
    if marker.exists() or marker.is_symlink():
        profile = load_profile(home)
        if profile['port'] != port or (ocx_bin and _binary(ocx_bin) != profile['binary']) or (cache_home and str(_absolute(cache_home)) != profile['cache_home']):
            raise OpenCodexConfigError('An owned runtime already exists with different paths or port; it was preserved.')
        return profile_status(home)
    # A partial/unrecognized directory is never adopted as a fresh account home.
    if root.exists() or root.is_symlink():
        raise OpenCodexConfigError('The runtime directory already exists without an ownership record; it was preserved.')
    path = connection_path(home)
    if path.exists() or path.is_symlink():
        raise OpenCodexConfigError('A proxy connection already exists. Keep it or select a separate Crew home for a fresh runtime.')
    binary = _binary(ocx_bin)
    cache = _absolute(cache_home) if cache_home is not None else _absolute(os.environ['KIRO_UNIFIED_SCRATCH']) / PROFILE_NAME if os.environ.get('KIRO_UNIFIED_SCRATCH') else root / 'scratch'
    private_directory(root)
    for name in ('home', 'opencodex', 'codex', 'xdg-config', 'xdg-data', 'owner-registry'):
        private_directory(root / name)
    private_directory(cache)
    create_private(root / 'opencodex/config.json', json.dumps(_config(port), allow_nan=False).encode())
    profile = {'schema': 1, 'binary': binary, 'port': port, 'cache_home': str(cache)}
    # New proxy-only key; never copy global OpenCodex/Codex/Google credentials.
    configure_connection(f'http://127.0.0.1:{port}/v1', api_key=secrets.token_urlsafe(32), home=home)
    create_private(marker, json.dumps(profile, allow_nan=False).encode())
    return profile_status(home)


def profile_status(home: Path | None = None) -> dict:
    profile = load_profile(home)
    return {'configured': True, 'owned_profile': True, 'port': profile['port'],
            'profile_home': str(_root(home)), 'cache_home': profile['cache_home'],
            'binary': profile['binary'], 'process_status': 'unverified',
            'network_requests': False, 'inference_requests': 0, 'account_imports': False}


def build_environment(home: Path | None = None, *, inherited: dict | None = None,
                      agent_owned: bool = True) -> dict[str, str]:
    profile = load_profile(home)
    original = os.environ if inherited is None else inherited
    env = {name: original[name] for name in SAFE_ENV | set(AGENT_MARKERS) if name in original}
    root = _root(home)
    env.update({'HOME': str(root / 'home'), 'USERPROFILE': str(root / 'home'),
                'OPENCODEX_HOME': str(root / 'opencodex'), 'CODEX_HOME': str(root / 'codex'),
                'XDG_CONFIG_HOME': str(root / 'xdg-config'), 'XDG_DATA_HOME': str(root / 'xdg-data'),
                'XDG_CACHE_HOME': profile['cache_home'], 'OCX_OWNER_REGISTRY_DIR': str(root / 'owner-registry'),
                'OPENCODEX_CODEX_SHIM_AUTO_RESTORE': '0', 'OCX_TELEMETRY': '0', 'DO_NOT_TRACK': '1',
                'OPENCODEX_API_AUTH_TOKEN': load_connection(home)['api_key']})
    if agent_owned and not str(env.get('CODEX_CI', '')).strip():
        env['CODEX_CI'] = '1'
    return env


def run_profile(command: str, *, home: Path | None = None, provider: str | None = None) -> int:
    if command not in {'start', 'stop', 'login'}:
        raise OpenCodexConfigError('Choose start, stop or a human login handoff.')
    inherited = dict(os.environ)
    human_login = command == 'login'
    if human_login:
        if not provider or not re.fullmatch(r'[a-z][a-z0-9-]{0,63}', provider):
            raise OpenCodexConfigError('Choose an explicit OpenCodex provider for a human login.')
        if any(str(inherited.get(name, '')).strip() for name in AGENT_MARKERS) or not sys.stdin.isatty() or not sys.stdout.isatty():
            raise OpenCodexConfigError('Login must be run by a person in a terminal or the isolated OpenCodex dashboard. Agent/CI login is refused; no risk, star or telemetry prompt was accepted.', code='human_action_required')
    profile = load_profile(home)
    argv = [profile['binary'], command]
    if command == 'start':
        argv += ['--port', str(profile['port'])]
    if command == 'stop':
        argv += ['--json']
    if human_login:
        argv += [provider]
    result = subprocess.run(native_argv(argv), cwd=_root(home),
                            env=build_environment(home, inherited=inherited, agent_owned=not human_login),
                            check=False)
    return result.returncode


def open_profile(home: Path | None = None) -> dict:
    # Both owned and explicitly configured existing proxies use the connection
    # origin. An old owned lifecycle marker must not redirect an external login.
    connection = load_connection(home)
    origin = connection['base_url'].removesuffix('/v1')
    owned = False
    try:
        load_profile(home)
        owned = True
    except OpenCodexConfigError:
        pass
    opened = webbrowser.open(origin + '/', new=2)
    return {'opened': bool(opened), 'started': False, 'owned_profile': owned}
