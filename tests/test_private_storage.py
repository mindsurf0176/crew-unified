"""Native OS tests for owner-only profile and host state storage."""
import os
from pathlib import Path
import pytest
from kiro_unified.private_storage import private_directory, create_private, read_private, write_private


def test_private_file_roundtrip_and_no_overwrite(tmp_path):
    folder = private_directory(tmp_path / '연결 폴더' / 'nested')
    path = folder / '상태.json'
    create_private(path, '첫 상태'.encode('utf-8'))
    assert read_private(path).decode('utf-8') == '첫 상태'
    write_private(path, b'first')
    assert read_private(path) == b'first'
    with pytest.raises(FileExistsError):
        create_private(path, b'overwrite')
    write_private(path, b'second')
    assert read_private(path) == b'second'
    assert not list(folder.glob('.private-*'))


def test_hardlinked_file_is_refused(tmp_path):
    folder = private_directory(tmp_path / 'private')
    path = folder / 'state.json'
    create_private(path, b'original')
    os.link(path, folder / 'alias')
    with pytest.raises(ValueError):
        read_private(path)
    with pytest.raises(ValueError):
        write_private(path, b'replacement')
    assert path.read_bytes() == b'original'


def test_size_limit_applies_to_create_read_and_replace(tmp_path):
    folder = private_directory(tmp_path / 'private')
    path = folder / 'state.json'
    with pytest.raises(ValueError):
        create_private(path, b'large', max_bytes=2)
    create_private(path, b'large')
    with pytest.raises(ValueError):
        read_private(path, max_bytes=2)
    with pytest.raises(ValueError):
        write_private(path, b'large', max_bytes=2)
    assert path.read_bytes() == b'large'


@pytest.mark.skipif(os.name != 'nt', reason='Native Windows DACL enforcement')
def test_windows_refuses_unprotected_inherited_storage(tmp_path):
    # A normal temporary file inherits its parent ACL and is not a private vault.
    path = tmp_path / 'inherited.json'
    path.write_bytes(b'not private')
    with pytest.raises(ValueError):
        read_private(path)
    with pytest.raises(ValueError):
        private_directory(tmp_path)


@pytest.mark.skipif(os.name != 'nt', reason='Native Windows DACL enforcement')
def test_windows_refuses_other_user_access_even_with_protected_dacl(tmp_path):
    import ctypes
    from ctypes import wintypes as w
    from kiro_unified import _windows_private as win
    folder = private_directory(tmp_path / 'private')
    path = folder / 'state.json'
    create_private(path, b'private')
    buffer, sid, user = win._user()
    descriptor = win.P()
    assert win._ConvertSD('O:' + user + 'D:P(A;;FA;;;' + user + ')(A;;FR;;;WD)', 1, ctypes.byref(descriptor), None)
    set_security = win._function(win.advapi, 'SetFileSecurityW', w.BOOL, [w.LPCWSTR, w.DWORD, win.P])
    try:
        assert set_security(str(path), 0x80000004, descriptor)
    finally:
        win._LocalFree(descriptor)
    with pytest.raises(ValueError):
        read_private(path)


@pytest.mark.skipif(os.name != 'nt', reason='Native Windows directory handle sharing')
def test_windows_ancestor_cannot_be_renamed_while_storage_operation_holds_it(tmp_path):
    from kiro_unified._windows_private import lock_parents
    folder = private_directory(tmp_path / 'private')
    path = folder / 'state.json'
    create_private(path, b'private')
    with lock_parents(path):
        with pytest.raises(OSError):
            folder.rename(tmp_path / 'moved')
        assert read_private(path) == b'private'
    folder.rename(tmp_path / 'moved')
    assert (tmp_path / 'moved' / 'state.json').read_bytes() == b'private'


@pytest.mark.skipif(os.name != 'nt', reason='Native Windows junction handling')
def test_windows_junction_ancestor_is_refused_without_following_target(tmp_path):
    import _winapi
    outside = private_directory(tmp_path / 'outside')
    create_private(outside / 'state.json', b'outside unchanged')
    junction = tmp_path / 'redirect'
    _winapi.CreateJunction(str(outside), str(junction))
    try:
        with pytest.raises(ValueError):
            read_private(junction / 'state.json')
        with pytest.raises(ValueError):
            write_private(junction / 'state.json', b'overwrite')
        with pytest.raises(ValueError):
            private_directory(junction / 'child')
        assert read_private(outside / 'state.json') == b'outside unchanged'
        assert not (outside / 'child').exists()
    finally:
        os.rmdir(junction)
