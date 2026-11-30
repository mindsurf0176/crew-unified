import hashlib
import io
import json
from pathlib import Path

import pytest
from kiro_unified import build_codex as builder


def test_pinned_build_checks_patch_before_build_and_records_local_artifact(tmp_path, monkeypatch):
    patch = b'reviewed patch'
    pin = {'base_commit': 'a' * 40, 'patch_sha256': hashlib.sha256(patch).hexdigest(),
           'rust_toolchain': '1.99.1', 'repository': 'https://example.invalid/source.git',
           'build_package': 'codex-exec', 'binary': 'codex-exec'}
    monkeypatch.setattr(builder, 'inputs', lambda: (pin, patch))
    monkeypatch.setattr(builder.shutil, 'which', lambda *a, **k: '/verified/tool')
    root = tmp_path / 'installation'
    calls = []
    def run(argv, **kwargs):
        calls.append(argv)
        if argv[:2] == ['cargo', '+1.99.1']:
            result = Path(kwargs['env']['CARGO_TARGET_DIR']) / 'dev-small'
            result.mkdir(parents=True)
            (result / ('codex-exec.exe' if builder.os.name == 'nt' else 'codex-exec')).write_bytes(b'fixture binary')
            source = root / 'codex-source'
            source.mkdir(exist_ok=True)
            for name in ('LICENSE', 'NOTICE'):
                (source / name).write_text('Preserved upstream notice', encoding='utf-8')
    monkeypatch.setattr(builder, '_run', run)
    binary = builder.build(root, {'PATH': 'fixture'}, io.StringIO())
    manifest = json.loads(binary.with_name('manifest.json').read_text(encoding='utf-8'))
    assert manifest['sha256'] == hashlib.sha256(b'fixture binary').hexdigest()
    assert manifest['base_commit'] == pin['base_commit']
    assert manifest['source_provenance'] == 'local_pinned_build'
    apply = [argv for argv in calls if 'apply' in argv]
    assert '--check' in apply[0] and '--check' not in apply[1]
    assert not any('toolchain' in argv and 'install' in argv for argv in calls)
    assert (binary.parent / 'NOTICE').read_text() == 'Preserved upstream notice'


def test_missing_build_prerequisite_never_starts_or_writes(tmp_path, monkeypatch):
    monkeypatch.setattr(builder, 'inputs', lambda: ({'rust_toolchain': '1.99.1'}, b'patch'))
    monkeypatch.setattr(builder.shutil, 'which', lambda *a, **k: None)
    monkeypatch.setattr(builder, '_run', lambda *a, **k: pytest.fail('Prerequisite failure must gate all commands'))
    with pytest.raises(builder.BuildError, match='requires Git'):
        builder.build(tmp_path / 'not-created', {}, io.StringIO())
    assert not (tmp_path / 'not-created').exists()


def test_packaged_source_patch_and_pin_match():
    pin, patch = builder.inputs()
    assert hashlib.sha256(patch).hexdigest() == pin['patch_sha256']
