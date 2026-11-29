import importlib.util
from pathlib import Path
import tarfile
import io
import zipfile

MODULE = Path(__file__).resolve().parents[1] / 'scripts/check-public-tree.py'
spec = importlib.util.spec_from_file_location('public_tree', MODULE)
checker = importlib.util.module_from_spec(spec)
spec.loader.exec_module(checker)


def test_redacts_secret_values_in_failures():
    secret = 'sk-' + 'x' * 40
    errors = checker.scan('example.txt', secret.encode())
    assert errors == ['example.txt: api_key']
    assert secret not in '\n'.join(errors)


def test_rejects_source_symlinks(tmp_path):
    outside = tmp_path.parent / 'synthetic-public-validator-source'
    outside.write_text('synthetic')
    try:
        (tmp_path / 'linked.txt').symlink_to(outside)
        assert checker.check(tmp_path) == ['linked.txt: symlink in public source']
    finally:
        outside.unlink()


def test_archive_validation_never_extracts_paths(tmp_path):
    archive = tmp_path / 'bad.tar.gz'
    with tarfile.open(archive, 'w:gz') as handle:
        item = tarfile.TarInfo('../escaped.txt')
        item.size = 4
        handle.addfile(item, io.BytesIO(b'fake'))
    errors = checker.artifacts(tmp_path)
    assert any('unsafe archive path' in e for e in errors)
    assert not (tmp_path.parent / 'escaped.txt').exists()


def test_archive_requires_legal_notices(tmp_path):
    with zipfile.ZipFile(tmp_path / 'empty.whl', 'w') as handle:
        handle.writestr('synthetic.py', 'pass')
    errors = checker.artifacts(tmp_path)
    assert any('missing third_party/codex/NOTICE' in e for e in errors)
    assert any('missing LICENSE' in e for e in errors)
