"""Explicit, isolated source installation with pinned inputs and reversible settings."""
from __future__ import annotations

import argparse
import base64
import csv
import hashlib
import importlib.metadata
from importlib.resources import files
import io
import json
import os
from pathlib import Path
import platform
import re
import shlex
import shutil
import subprocess
import sys
import tempfile
import uuid
import zipfile

from . import __version__
from .catalog import parse_route
from .private_storage import private_directory, read_private, write_private, create_private
from .sandbox import tool_env


class InstallError(ValueError):
    pass


def checked_path(value: Path) -> Path:
    path = Path(os.path.abspath(value.expanduser()))
    if any(item.is_symlink() or getattr(item, 'is_junction', lambda: False)() for item in (path, *path.parents)):
        raise InstallError('Installation paths must be real directories, not symlinks or junctions.')
    return path


def integration_files() -> tuple[dict, bytes]:
    source = Path(__file__).resolve().parents[2]
    if (source / 'patches/kiro-crew.patch').is_file():
        manifest = json.loads((source / 'integrations/kiro-crew/manifest.json').read_text(encoding='utf-8'))
        patch = (source / 'patches/kiro-crew.patch').read_bytes()
    else:
        resources = files('kiro_unified').joinpath('_integration')
        manifest = json.loads(resources.joinpath('manifest.json').read_text(encoding='utf-8'))
        patch = resources.joinpath('kiro-crew.patch').read_bytes()
    if hashlib.sha256(patch).hexdigest() != manifest['patch_sha256']:
        raise InstallError('The packaged Crew patch checksum does not match its pin.')
    return manifest, patch


def broker_socket_path(home: Path) -> Path:
    """Use a compact socket within the existing protected private home."""
    path = home / 'm.sock'
    if os.name != 'nt':
        limit = 104 if sys.platform == 'darwin' else 108
        if len(os.fsencode(path)) + 1 > limit:
            raise InstallError('Crew home is too long for its Unix broker socket. Select a shorter absolute --home path.')
    return path


def installation_plan(root: Path, *, home: Path | None = None, model: str = 'codex-login/auto',
                      codex_bin: Path | None = None, build_codex: bool = False, reuse_global_mcp_settings: bool = False) -> dict:
    root = checked_path(root)
    home = checked_path(home or root / 'home')
    socket_path = broker_socket_path(home)
    if root == Path.home() or root == Path(root.anchor):
        raise InstallError('Choose a dedicated installation directory.')
    if root.exists() and (not root.is_dir() or any(root.iterdir())):
        raise InstallError('Installation root must be absent or empty. Existing files are never replaced; choose a new root.')
    if len(model) > 200 or any(ord(value) < 32 for value in model):
        raise InstallError('Model identifier must be bounded plain text.')
    route, native = parse_route(model)
    if build_codex and codex_bin:
        raise InstallError('Select --build-codex or --codex-bin, not both.')
    if build_codex and route != 'codex-login':
        raise InstallError('--build-codex applies only to a codex-login model.')
    if codex_bin:
        codex_bin = checked_path(codex_bin)
    global_kiro_home = None
    if reuse_global_mcp_settings:
        global_kiro_home = str(Path(os.environ.get('KIRO_HOME') or str(Path.home() / '.kiro')).expanduser().resolve())
    pin, _patch = integration_files()
    return {'schema': 1, 'root': str(root), 'home': str(home), 'model': route + '/' + native,
            'codex_bin': str(codex_bin) if codex_bin else None, 'build_codex': build_codex, 'broker_socket_path': str(socket_path),
            'reuse_global_mcp_settings': reuse_global_mcp_settings, 'global_kiro_home': global_kiro_home,
            'crew_source': str(root / 'crew-source'), 'python': str(root / 'venv/bin/python'),
            'upstream': pin['upstream'], 'base_commit': pin['base_commit'],
            'patch_sha256': pin['patch_sha256'], 'version': __version__,
            'will': ['route managed Core/cron/guide/mate through the host broker without enabling sharing', 'fetch the exact upstream source commit', 'apply the bundled checked patch',
                     'install Python dependencies in a private virtual environment',
                     'build and stage the upstream frontend', 'validate the host sandbox',
                     'save selected agent fields with a private rollback record', 'write local launch commands'],
            'will_not': ['change a signed desktop app or existing service', 'log in or run model inference',
                         'disable the OS sandbox', 'delete source or credentials on rollback'],
            'authentication': 'Existing credentials are not imported. Configure API keys/login in the new home explicitly.',
            'installed': False, 'requires_wsl': os.name == 'nt'}


def _run(argv: list[str], *, env: dict, cwd: Path | None = None, log=None, timeout=1800) -> subprocess.CompletedProcess:
    # Setup arguments contain paths/model IDs only; never credentials. Detailed
    # dependency output stays in an owner-only install log, not the dashboard.
    try:
        result = subprocess.run(argv, cwd=cwd, env=env, stdin=subprocess.DEVNULL,
                                stdout=log if log else subprocess.PIPE,
                                stderr=subprocess.STDOUT if log else subprocess.PIPE,
                                text=True, encoding='utf-8', errors='replace', timeout=timeout)
    except (OSError, subprocess.SubprocessError):
        raise InstallError('A setup command could not complete. See the private install log; no provider fallback was used.') from None
    if result.returncode:
        raise InstallError('A setup command failed. See the private install log; keep the installation directory for diagnosis.')
    return result


def _json_call(python: Path, operation: str, request: dict, *, env: dict) -> dict:
    try:
        result = subprocess.run([str(python), '-I', '-m', 'kiro_unified.installer_host', operation],
                                input=json.dumps(request), stdout=subprocess.PIPE, stderr=subprocess.PIPE,
                                text=True, encoding='utf-8', env=env, cwd=python.parent, timeout=120)
        response = json.loads(result.stdout)
        if response.get('code') == 'managed_mcp_opt_out':
            raise InstallError('Existing MCP settings explicitly disable required managed host routes. Choose a new home or configure those routes explicitly; the opt-out was not overwritten.')
        if result.returncode or response.get('ok') is not True:
            raise ValueError
        return response
    except InstallError:
        raise
    except (OSError, ValueError, subprocess.SubprocessError):
        raise InstallError('The isolated Crew environment could not verify or apply setup. Check sandbox availability and config.local.json conflicts.') from None


def _own_wheel(destination: Path) -> Path:
    """Repackage the running installed distribution for its isolated host venv.

    This is a local copy, not a registry upload. It preserves installed license
    files and records fresh wheel hashes; no external module is copied.
    """
    package = Path(__file__).resolve().parent
    dist = importlib.metadata.distribution('crew-unified')
    info = 'crew_unified-' + __version__ + '.dist-info'
    target = destination / ('crew_unified-' + __version__ + '-py3-none-any.whl')
    members: dict[str, bytes] = {}
    for path in package.rglob('*'):
        if path.is_file() and '__pycache__' not in path.parts and path.suffix != '.pyc':
            members['kiro_unified/' + path.relative_to(package).as_posix()] = path.read_bytes()
    # Source editable installations need the bundled patch added explicitly.
    pin, patch = integration_files()
    members['kiro_unified/_integration/manifest.json'] = json.dumps(pin).encode()
    members['kiro_unified/_integration/kiro-crew.patch'] = patch
    source = package.parents[1]
    for name, relative in [('codex-inference.patch', 'patches/codex-inference.patch'), ('upstreams.json', 'upstreams.json')]:
        candidate = source / relative
        if candidate.is_file():
            members['kiro_unified/_integration/' + name] = candidate.read_bytes()
        elif package.joinpath('_integration', name).is_file():
            members['kiro_unified/_integration/' + name] = package.joinpath('_integration', name).read_bytes()
    metadata = dist.read_text('METADATA')
    if not metadata:
        raise InstallError('Installed package metadata is unavailable; install Crew Unified before setup.')
    members[info + '/METADATA'] = re.sub(r'^Version: .*$', 'Version: ' + __version__, metadata, flags=re.M).encode()
    members[info + '/WHEEL'] = b'Wheel-Version: 1.0\nGenerator: crew-unified-setup\nRoot-Is-Purelib: true\nTag: py3-none-any\n'
    entry = dist.read_text('entry_points.txt')
    if not entry:
        raise InstallError('Installed entry-point metadata is unavailable.')
    members[info + '/entry_points.txt'] = entry.encode()
    for member in dist.files or []:
        parts = member.parts
        if len(parts) > 1 and parts[0].endswith('.dist-info') and 'licenses' in parts:
            members[info + '/' + '/'.join(parts[1:])] = Path(dist.locate_file(member)).read_bytes()
    if not any('/licenses/' in name for name in members):
        # Editable distributions may retain license sources only in the checkout.
        source = package.parents[1]
        for name in ('LICENSE', 'NOTICE'):
            path = source / name
            if not path.is_file():
                raise InstallError('Package legal notices are unavailable; refusing an incomplete local wheel.')
            members[info + '/licenses/' + name] = path.read_bytes()
        for path in (source / 'third_party').rglob('*'):
            if path.is_file() and path.name in ('LICENSE', 'NOTICE'):
                members[info + '/licenses/' + path.relative_to(source).as_posix()] = path.read_bytes()
    records = []
    with zipfile.ZipFile(target, 'w', zipfile.ZIP_DEFLATED) as archive:
        for name, data in sorted(members.items()):
            archive.writestr(name, data)
            digest = base64.urlsafe_b64encode(hashlib.sha256(data).digest()).rstrip(b'=').decode()
            records.append((name, 'sha256=' + digest, str(len(data))))
        records.append((info + '/RECORD', '', ''))
        stream = io.StringIO(newline=''); csv.writer(stream).writerows(records)
        archive.writestr(info + '/RECORD', stream.getvalue())
    return target


def setup_environment(root: Path, home: Path, *, codex_bin: str | None = None, global_kiro_home: str | None = None) -> dict[str, str]:
    env = tool_env()
    env.update(KIROCREW_HOME=str(home), KIRO_HOME=str(home / 'kiro'), KIRO_UNIFIED_BIN=str(root / 'venv/bin/kiro-unified'),
               KIRO_UNIFIED_SCRATCH=str(root / 'scratch'), PYTHONUTF8='1', PYTHONIOENCODING='utf-8')
    env['PATH'] = str(root / 'venv/bin') + os.pathsep + env.get('PATH', '')
    if global_kiro_home:
        env['KIRO_UNIFIED_GLOBAL_KIRO_HOME'] = global_kiro_home
    else:
        env.pop('KIRO_UNIFIED_GLOBAL_KIRO_HOME', None)
    if codex_bin:
        env['KIRO_CODEX_INFERENCE_BIN'] = codex_bin
    else:
        env.pop('KIRO_CODEX_INFERENCE_BIN', None)
    # Source/python injections from a caller must not replace the pinned host.
    env.pop('PYTHONPATH', None)
    env.pop('KIROCREW_PROJECT_DIR', None)
    return env



def build_environment(root: Path, home: Path, *, codex_bin: str | None = None) -> dict[str, str]:
    env = setup_environment(root, home, codex_bin=codex_bin)
    build_home = root / 'build-home'
    env.update(HOME=str(build_home), XDG_CONFIG_HOME=str(build_home / '.config'),
               CARGO_HOME=str(root / 'build-cache/cargo'),
               npm_config_cache=str(root / 'build-cache/npm'),
               PIP_CACHE_DIR=str(root / 'build-cache/pip'),
               TMPDIR=str(root / 'build-temp'),
               GIT_CONFIG_NOSYSTEM='1', GIT_CONFIG_GLOBAL=os.devnull)
    rustup = os.environ.get('RUSTUP_HOME') or str(Path.home() / '.rustup')
    if Path(rustup).is_dir():
        env['RUSTUP_HOME'] = rustup
    # Every dependency process uses a fresh HOME/config and an allowlisted env.
    # Provider tokens, GitHub tokens and Node/Python/pip injection variables are
    # never inherited. The separately generated runtime launchers may use keys
    # explicitly exported by their owner after installation.
    return env


def install(plan: dict, *, run=_run, json_call=_json_call) -> dict:
    if os.name == 'nt':
        raise InstallError('The full Crew host requires an OS sandbox. Use setup --wsl on Windows; native dashboard use remains supported.')
    root, home = checked_path(Path(plan['root'])), checked_path(Path(plan['home']))
    # Recheck just before the first mutation, not only when a plan was prepared.
    if root.exists() and any(root.iterdir()):
        raise InstallError('Installation root changed after planning; choose a new empty directory.')
    pin, patch = integration_files()
    if plan['base_commit'] != pin['base_commit'] or plan['patch_sha256'] != pin['patch_sha256']:
        raise InstallError('Installation plan no longer matches the packaged source pin.')
    if sys.version_info < (3, 12):
        raise InstallError('Python 3.12 or newer is required.')
    for command in ('git', 'node', 'npm'):
        if not shutil.which(command):
            raise InstallError('Install Python 3.12+, Git and Node 22.12+ with npm before setup.')
    if plan['model'].startswith('codex-login/'):
        if not plan.get('build_codex') and (not plan['codex_bin'] or not Path(plan['codex_bin']).is_file()):
            raise InstallError('Codex login requires --codex-bin pointing to the pinned inference-only build. API/Claude/Gemini routes do not require that build.')
    probe_env = build_environment(root, home, codex_bin=plan['codex_bin'])
    version = run(['node', '--version'], env=probe_env, timeout=30).stdout.strip()
    matched = re.fullmatch(r'v?(\d+)\.(\d+)\.(\d+)', version)
    if not matched or tuple(map(int, matched.groups())) < (22, 12, 0):
        raise InstallError('Node 22.12 or newer is required before installation.')
    if plan['model'].startswith('codex-login/') and not plan.get('build_codex'):
        help_text = run([plan['codex_bin'], '--help'], env=probe_env, timeout=30).stdout
        if '--kiro-inference-only' not in help_text:
            raise InstallError('The selected Codex binary does not implement inference-only mode; the stock CLI cannot be substituted.')
    private_directory(root)
    for folder in ('logs', 'scratch', 'artifacts', 'bin', 'build-home', 'build-cache', 'build-temp'):
        private_directory(root / folder)
    env = build_environment(root, home, codex_bin=plan['codex_bin'])
    state = {**plan, 'phase': 'starting', 'installed': False, 'owned_files': []}
    write_private(root / 'installation.json', json.dumps(state).encode())
    log_path = root / 'logs/setup.log'
    # create_private writes with POSIX owner-only permissions; native Windows
    # never reaches this path because its complete host is installed in WSL2.
    log_path.touch(mode=0o600, exist_ok=False)
    with log_path.open('w', encoding='utf-8') as log:
        if plan.get('build_codex'):
            from .build_codex import build
            state['phase'] = 'codex-build'
            write_private(root / 'installation.json', json.dumps(state).encode())
            binary = build(root, env=env, log=log)
            plan = dict(plan, codex_bin=str(binary))
            state['codex_bin'] = str(binary)
            env = build_environment(root, home, codex_bin=str(binary))
        def phase(name, argv, *, cwd=None, timeout=1800):
            state['phase'] = name
            write_private(root / 'installation.json', json.dumps(state).encode())
            run(argv, env=env, cwd=cwd or root, log=log, timeout=timeout)
        source = root / 'crew-source'
        phase('fetching', ['git', 'init', '-q', str(source)])
        phase('fetching', ['git', '-C', str(source), 'remote', 'add', 'origin', pin['upstream']])
        phase('fetching', ['git', '-C', str(source), 'fetch', '--depth=1', 'origin', pin['base_commit']])
        phase('fetching', ['git', '-C', str(source), 'checkout', '--detach', pin['base_commit']])
        identity = run(['git', '-C', str(source), 'rev-parse', 'HEAD'], env=env, timeout=30)
        if identity.stdout.strip() != pin['base_commit']:
            raise InstallError('Fetched checkout identity differs from the pinned Crew commit.')
        patch_path = root / 'artifacts/kiro-crew.patch'
        write_private(patch_path, patch, max_bytes=4_000_000)
        phase('patching', ['git', '-C', str(source), 'apply', '--check', '--whitespace=error-all', str(patch_path)])
        phase('patching', ['git', '-C', str(source), 'apply', '--whitespace=error-all', str(patch_path)])
        phase('python', [sys.executable, '-I', '-m', 'venv', str(root / 'venv')])
        python = root / 'venv/bin/python'
        product_wheel = _own_wheel(root / 'artifacts')
        phase('python', [str(python), '-I', '-m', 'pip', '--isolated', '--cache-dir', str(root / 'build-cache/pip'), 'install', str(product_wheel), '-e', str(source)])
        phase('frontend', ['npm', '--prefix', str(source / 'website'), 'ci'])
        phase('frontend', ['npm', '--prefix', str(source / 'website'), 'run', 'build'])
        phase('frontend', [str(python), '-I', '-m', 'kiro_crew.frontend', 'stage', str(source)])
        state['phase'] = 'sandbox-check'
        write_private(root / 'installation.json', json.dumps(state).encode())
        host_env = setup_environment(root, home, codex_bin=plan['codex_bin'], global_kiro_home=plan.get('global_kiro_home'))
        json_call(python, 'preflight', {'home': str(home)}, env=host_env)
        pending_record = home / 'auth-store-staging/crew-unified-setup' / ('rollback-' + uuid.uuid4().hex + '.json')
        state.update(phase='configuring', rollback_record=str(pending_record))
        write_private(root / 'installation.json', json.dumps(state).encode())
        applied = json_call(python, 'configure', {'home': str(home), 'model': plan['model'],
                                                'rollback_record': str(pending_record),
                                                'root': str(root), 'codex_bin': plan['codex_bin']}, env=host_env)
    if applied.get('rollback_record') != str(pending_record):
        raise InstallError('The config transaction returned a different rollback journal; use rollback to recover the pending operation.')
    state.update(phase='configured', rollback_record=str(pending_record), profile_seeded=applied.get('profile_seeded', False))
    write_private(root / 'installation.json', json.dumps(state).encode())
    scripts = _launch_scripts(root, home, codex_bin=plan['codex_bin'], global_kiro_home=plan.get('global_kiro_home'))
    state.update(phase='installed', installed=True)
    state['owned_files'] = [str(path) for path in scripts]
    state['launcher_hashes'] = {str(path): hashlib.sha256(path.read_bytes()).hexdigest() for path in scripts}
    write_private(root / 'installation.json', json.dumps(state).encode())
    return {**state, 'launch': str(root / 'bin/start-crew'), 'dashboard': str(root / 'bin/dashboard'),
            'note': 'Installed in a separate home. Sign-in, model entitlement and an actual Crew tool turn remain to be verified.'}


def _launch_scripts(root: Path, home: Path, *, codex_bin: str | None, global_kiro_home: str | None = None) -> list[Path]:
    commands = {
        'start-crew': [str(root / 'venv/bin/python'), '-I', '-m', 'kiro_crew', 'gateway', '--port', 'auto', '--no-tunnel'],
        'dashboard': [str(root / 'venv/bin/python'), '-I', '-m', 'kiro_unified.cli', 'dashboard', '--home', str(home)],
    }
    selected = {key: value for key, value in setup_environment(root, home, codex_bin=codex_bin, global_kiro_home=global_kiro_home).items()
                if key in ('KIROCREW_HOME', 'KIRO_HOME', 'KIRO_UNIFIED_GLOBAL_KIRO_HOME', 'KIRO_UNIFIED_BIN', 'KIRO_CODEX_INFERENCE_BIN', 'KIRO_UNIFIED_SCRATCH')}
    created = []
    for name, argv in commands.items():
        script = '#!/bin/sh\nset -eu\n' + ''.join('export ' + key + '=' + shlex.quote(value) + '\n' for key, value in selected.items())
        if name == 'dashboard':
            script += 'export KIRO_UNIFIED_CREW_PYTHON=' + shlex.quote(str(root / 'venv/bin/python')) + '\n'
        script += 'export PATH=' + shlex.quote(str(root / 'venv/bin')) + ':"$PATH"\n'
        script += 'exec ' + shlex.join(argv) + ' "$@"\n'
        path = root / 'bin' / name
        create_private(path, script.encode()); path.chmod(0o700); created.append(path)
    return created


def rollback(root: Path, *, json_call=_json_call) -> dict:
    root = checked_path(root)
    state = json.loads(read_private(root / 'installation.json'))
    if state.get('root') != str(root) or state.get('phase') not in ('installed', 'configured', 'configuring'):
        raise InstallError('No completed matching installation is recorded. Incomplete source/dependency files are retained for inspection.')
    env = setup_environment(root, Path(state['home']), codex_bin=state.get('codex_bin'), global_kiro_home=state.get('global_kiro_home'))
    result = json_call(root / 'venv/bin/python', 'rollback',
                       {'home': state['home'], 'rollback_record': state['rollback_record']}, env=env)
    state.update(phase='rolled-back', installed=False)
    write_private(root / 'installation.json', json.dumps(state).encode())
    return {'rolled_back': True, 'restored_fields': result['restored_fields'],
            'preserved_changed_fields': result['preserved_changed_fields'],
            'note': 'Only unchanged setup-owned fields were restored. Source, dependencies, credentials and unrelated settings remain. No running service was stopped.'}



def uninstall(root: Path, *, json_call=_json_call) -> dict:
    """Deactivate only setup-owned unchanged launchers; retain every user file."""
    root = checked_path(root)
    state = json.loads(read_private(root / 'installation.json'))
    if state.get('root') != str(root):
        raise InstallError('Installation record belongs to another root.')
    if state.get('phase') in ('installed', 'configured', 'configuring'):
        result = rollback(root, json_call=json_call)
        state = json.loads(read_private(root / 'installation.json'))
    elif state.get('phase') == 'rolled-back':
        result = {'rolled_back': True, 'restored_fields': [], 'preserved_changed_fields': []}
    else:
        raise InstallError('No completed setup to uninstall. Incomplete files remain for inspection.')
    removed, retained = [], []
    for name, expected in state.get('launcher_hashes', {}).items():
        path = checked_path(Path(name))
        if path.parent != root / 'bin' or path.name not in ('start-crew', 'dashboard'):
            raise InstallError('Unexpected launcher path in installation record.')
        if not path.exists():
            continue
        if hashlib.sha256(path.read_bytes()).hexdigest() == expected:
            path.unlink(); removed.append(str(path))
        else:
            retained.append(str(path))
    state['removed_launchers'] = removed
    write_private(root / 'installation.json', json.dumps(state).encode())
    return {**result, 'uninstalled': True, 'removed_launchers': removed, 'preserved_modified_launchers': retained,
            'note': 'Setup-owned settings/unchanged launchers removed. Source, dependencies, credentials and all user files retained; inspect before removing the installation directory manually.'}


def wsl_setup(*, distro: str, linux_root: str | None, model: str, install_requested: bool, codex_bin: str | None = None, build_codex: bool = False, reuse_global_mcp_settings: bool = False) -> dict:
    if not re.fullmatch(r'[A-Za-z0-9_.-]{1,80}', distro):
        raise InstallError('Use an installed WSL distribution name without spaces or shell syntax.')
    if linux_root and (not linux_root.startswith('/') or linux_root.startswith('/mnt/') or '\\' in linux_root):
        raise InstallError('WSL installation root must be an absolute Linux filesystem path, outside /mnt/ Windows drives.')
    if codex_bin and (not codex_bin.startswith('/') or '\\' in codex_bin):
        raise InstallError('The WSL Codex binary must be an absolute Linux executable path.')
    report = {'platform': 'WSL2', 'distribution': distro, 'root': linux_root or '~/.local/share/crew-unified',
              'model': model, 'installed': False, 'reuse_global_mcp_settings': reuse_global_mcp_settings,
              'prerequisites': ['WSL2 distribution already installed', 'Linux Python 3.12+, Git, Node22.12/npm',
                                'working upstream Linux credential-isolation sandbox'],
              'note': 'The full host, provider CLIs, credentials and Python environment stay inside Linux. Native Windows isolation is never disabled.'}
    if not install_requested:
        return report
    if model.startswith('codex-login/') and not codex_bin and not build_codex:
        raise InstallError('WSL Codex login requires --wsl-codex-bin for a Linux inference-only build. An API or Claude/Gemini route does not need it.')
    if os.name != 'nt':
        raise InstallError('Run setup --wsl from native Windows, or run ordinary setup inside your Linux distribution.')
    base = ['wsl.exe', '--distribution', distro, '--exec']
    try:
        kernel = subprocess.check_output([*base, 'uname', '-r'], text=True, encoding='utf-8', timeout=30, env=tool_env())
        if not ('microsoft' in kernel.lower() and 'wsl2' in kernel.lower()):
            raise InstallError('This distribution is not running the WSL2 kernel.')
        script = '''import os,pathlib,subprocess,sys
if sys.version_info<(3,12): raise SystemExit('Linux Python3.12+ is required')
root=pathlib.Path(sys.argv[2]).expanduser() if sys.argv[2] else pathlib.Path.home()/'.local/share/crew-unified'
bootstrap=root.with_name(root.name+'-bootstrap')
if bootstrap.exists(): raise SystemExit('Bootstrap directory exists; inspect it and choose another root')
allowed={'PATH','LANG','LC_ALL','LC_CTYPE','HOME','USER','LOGNAME','SHELL','SSL_CERT_FILE','SSL_CERT_DIR','RUSTUP_HOME'}
launch_env={key:value for key,value in os.environ.items() if key in allowed}
bootstrap.mkdir(parents=True,mode=0o700)
build_home=bootstrap/'build-home'; build_home.mkdir(mode=0o700)
build_env=dict(launch_env,HOME=str(build_home),XDG_CONFIG_HOME=str(build_home/'.config'),PYTHONUTF8='1')
subprocess.run([sys.executable,'-I','-m','venv',str(bootstrap)],check=True,env=build_env)
python=bootstrap/'bin/python'
subprocess.run([str(python),'-I','-m','pip','--isolated','--cache-dir',str(bootstrap/'pip-cache'),'install',sys.argv[1]],check=True,env=build_env)
command=[str(python),'-I','-m','kiro_unified.installer','--root',str(root),'--model',sys.argv[3],'--install']
if sys.argv[4]: command += ['--codex-bin',sys.argv[4]]
if sys.argv[5]=='1': command += ['--build-codex']
if sys.argv[6]=='1': command += ['--reuse-global-mcp-settings']
subprocess.run(command,check=True,env=launch_env)
'''
        # An installed wheel is enough; Windows does not need a source checkout.
        # Export public package files to an owner-only temporary wheel and keep
        # it alive until the Linux bootstrap has finished installing it.
        with tempfile.TemporaryDirectory(prefix='crew-unified-wsl-', dir=os.environ.get('KIRO_UNIFIED_SCRATCH'),
                                         ignore_cleanup_errors=True) as temporary:
            staging = private_directory(Path(temporary) / 'private')
            wheel = _own_wheel(staging)
            translated = subprocess.check_output([*base, 'wslpath', '-a', str(wheel)], text=True,
                                                 encoding='utf-8', timeout=30, env=tool_env()).strip()
            subprocess.run([*base, 'python3', '-I', '-c', script, translated, linux_root or '', model,
                            codex_bin or '', '1' if build_codex else '0', '1' if reuse_global_mcp_settings else '0'], check=True, env=tool_env())
    except (OSError, subprocess.SubprocessError, UnicodeError):
        raise InstallError('WSL bootstrap failed. Install a WSL2 distribution and the listed Linux prerequisites, then retry with a new dedicated root.') from None
    return {**report, 'installed': True, 'bootstrap_input': 'packaged-wheel', 'launch': 'Run the reported Linux bin/start-crew through wsl.exe --distribution ' + distro + ' --exec.'}


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog='crew-unified setup')
    parser.add_argument('--root', type=Path, default=Path.home() / '.local/share/crew-unified')
    parser.add_argument('--home', type=Path)
    parser.add_argument('--model', default='codex-login/auto')
    parser.add_argument('--codex-bin', type=Path)
    parser.add_argument('--build-codex', action='store_true', help='Explicitly build the pinned inference-only Codex with an existing Rust toolchain.')
    parser.add_argument('--reuse-global-mcp-settings', '--reuse-global-kiro-settings', action='store_true',
                        help='Explicitly reference original Kiro global MCP settings as a read source; keep generated agents private.')
    parser.add_argument('--install', action='store_true', help='Fetch/build/install the reviewed source in a separate home.')
    parser.add_argument('--rollback', action='store_true', help='Restore setup-owned config fields; retain source and user data.')
    parser.add_argument('--uninstall', action='store_true', help='Rollback and remove unchanged setup-owned launchers; keep user data/source.')
    parser.add_argument('--wsl', nargs='?', const='Ubuntu', metavar='DISTRO')
    parser.add_argument('--wsl-codex-bin', help='Absolute inference-only Codex executable inside the selected WSL2 distribution.')
    parser.add_argument('--wsl-root', help='Linux filesystem path for a complete WSL2 installation.')
    args = parser.parse_args(argv)
    if sum((args.install, args.rollback, args.uninstall)) > 1:
        parser.error('--install, --rollback and --uninstall are separate operations')
    try:
        if (args.wsl_root or args.wsl_codex_bin) and not args.wsl:
            raise InstallError('--wsl-root and --wsl-codex-bin require --wsl.')
        if args.wsl:
            if args.home or args.codex_bin or args.rollback or args.uninstall:
                raise InstallError('Use Linux setup directly for custom homes, Codex binary paths or rollback.')
            parse_route(args.model)
            result = wsl_setup(distro=args.wsl, linux_root=args.wsl_root, model=args.model, install_requested=args.install, codex_bin=args.wsl_codex_bin, build_codex=args.build_codex, reuse_global_mcp_settings=args.reuse_global_mcp_settings)
        elif args.uninstall:
            result = uninstall(args.root)
        elif args.rollback:
            result = rollback(args.root)
        else:
            result = installation_plan(args.root, home=args.home, model=args.model, codex_bin=args.codex_bin, build_codex=args.build_codex, reuse_global_mcp_settings=args.reuse_global_mcp_settings)
            if args.install:
                result = install(result)
        print(json.dumps(result, ensure_ascii=False, indent=2))
        return 0
    except (OSError, ValueError, KeyError) as error:
        parser.exit(1, str(error) + '\n')


if __name__ == '__main__':
    raise SystemExit(main())
