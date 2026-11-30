"""Build the pinned inference-only executable in an explicitly owned install root."""
from __future__ import annotations
import hashlib
from importlib.resources import files
import json
import os
from pathlib import Path
import shutil
import subprocess


class BuildError(ValueError):
    pass


def inputs() -> tuple[dict, bytes]:
    source = Path(__file__).resolve().parents[2]
    if (source / 'upstreams.json').is_file():
        pin = json.loads((source / 'upstreams.json').read_text(encoding='utf-8'))['codex']
        patch = (source / pin['patch']).read_bytes()
    else:
        resource = files('kiro_unified').joinpath('_integration')
        pin = json.loads(resource.joinpath('upstreams.json').read_text(encoding='utf-8'))['codex']
        patch = resource.joinpath('codex-inference.patch').read_bytes()
    if hashlib.sha256(patch).hexdigest() != pin['patch_sha256']:
        raise BuildError('The packaged Codex patch checksum does not match its pin.')
    if len(pin['base_commit']) != 40 or any(c not in '0123456789abcdef' for c in pin['base_commit']):
        raise BuildError('The packaged Codex source pin is invalid.')
    return pin, patch


def _run(argv, *, env, log, cwd=None, timeout=300):
    try:
        result = subprocess.run(argv, env=env, cwd=cwd, stdin=subprocess.DEVNULL,
                                stdout=log, stderr=subprocess.STDOUT, timeout=timeout)
    except (OSError, subprocess.SubprocessError):
        raise BuildError('Codex preparation could not complete. See the private install log.') from None
    if result.returncode:
        raise BuildError('Codex preparation failed. See the private install log; no stock CLI was selected.')


def build(root: Path, env: dict, log) -> Path:
    root = Path(os.path.abspath(root))
    if any(p.is_symlink() or getattr(p, 'is_junction', lambda: False)() for p in (root, *root.parents)):
        raise BuildError('Choose a real installation directory, not a symlink or junction.')
    pin, patch = inputs()
    if not all(shutil.which(name, path=env.get('PATH')) for name in ('git', 'rustup', 'cargo')):
        raise BuildError('Codex auto-build requires Git, rustup and Cargo. Install the documented prerequisites first.')
    # This explicit command never changes a user's active toolchain or installs one.
    _run(['rustup', 'run', pin['rust_toolchain'], 'cargo', '--version'], env=env, log=log)
    source, target, artifact = root / 'codex-source', root / 'codex-target', root / 'codex-artifact'
    if any(path.exists() for path in (source, target, artifact)):
        raise BuildError('Codex build paths already exist. Keep their work and choose a new installation root.')
    root.mkdir(parents=True, exist_ok=True)
    patch_path = root / 'codex-inference.patch'
    with patch_path.open('xb') as stream:
        stream.write(patch)
    _run(['git', 'init', '-q', str(source)], env=env, log=log)
    _run(['git', '-C', str(source), 'config', 'core.autocrlf', 'false'], env=env, log=log)
    _run(['git', '-C', str(source), 'remote', 'add', 'origin', pin['repository']], env=env, log=log)
    _run(['git', '-C', str(source), 'fetch', '--depth=1', 'origin', pin['base_commit']], env=env, log=log)
    _run(['git', '-C', str(source), 'checkout', '--detach', pin['base_commit']], env=env, log=log)
    _run(['git', '-C', str(source), 'apply', '--check', '--whitespace=error-all', str(patch_path)], env=env, log=log)
    _run(['git', '-C', str(source), 'apply', '--whitespace=error-all', str(patch_path)], env=env, log=log)
    build_env = dict(env, CARGO_TARGET_DIR=str(target), CARGO_INCREMENTAL='0', CARGO_PROFILE_DEV_SMALL_DEBUG='0')
    _run(['cargo', '+' + pin['rust_toolchain'], 'build', '--locked', '--profile', 'dev-small',
          '-p', pin['build_package'], '--bin', pin['binary'], '-j3'],
         env=build_env, log=log, cwd=source / 'codex-rs', timeout=3600)
    suffix = '.exe' if os.name == 'nt' else ''
    result = target / 'dev-small' / (pin['binary'] + suffix)
    if result.is_symlink() or not result.is_file():
        raise BuildError('The pinned Codex build did not produce its expected executable.')
    artifact.mkdir(mode=0o700)
    binary = artifact / ('codex-inference' + suffix)
    shutil.copyfile(result, binary)
    binary.chmod(0o700)
    manifest = {'schema': 1, 'sha256': hashlib.sha256(binary.read_bytes()).hexdigest(),
                'base_commit': pin['base_commit'], 'patch_sha256': pin['patch_sha256'],
                'toolchain': pin['rust_toolchain'], 'source_provenance': 'local_pinned_build',
                'verification': 'Built locally from the checked source pin and patch. Not a signed or independently reproduced binary.'}
    (artifact / 'manifest.json').write_text(json.dumps(manifest, indent=2) + '\n', encoding='utf-8')
    for notice in ('LICENSE', 'NOTICE'):
        path = source / notice
        if not path.is_file():
            raise BuildError('The Codex source notice is missing; the artifact is not ready to distribute.')
        shutil.copyfile(path, artifact / notice)
    _run([str(binary), '--help'], env=env, log=log, timeout=30)
    return binary
