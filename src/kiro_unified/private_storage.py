"""Owner-only storage with no link following on POSIX and Windows NTFS."""
from __future__ import annotations
import os
from contextlib import nullcontext
from pathlib import Path
import stat
import tempfile
import uuid

MAX_BYTES = 262144


def _reject_links(path: Path) -> None:
    for item in (path.absolute(), *path.absolute().parents):
        try:
            info = item.lstat()
        except FileNotFoundError:
            continue
        if stat.S_ISLNK(info.st_mode) or getattr(info, 'st_file_attributes', 0) & 0x400:
            raise ValueError('Private storage must not contain symbolic links or reparse points.')


def _locked_parents(path: Path):
    if os.name == 'nt':
        from ._windows_private import lock_parents
        return lock_parents(path)
    return nullcontext()


def _private_directory(path: Path) -> Path:
    path = path.absolute()
    for parent in reversed((path, *path.parents)):
        with _locked_parents(parent):
            _reject_links(parent)
            if not parent.exists():
                try:
                    if os.name == 'nt':
                        from ._windows_private import make_directory
                        make_directory(parent)
                    else:
                        parent.mkdir(mode=0o700)
                except FileExistsError:
                    pass  # A concurrent request can create it; verify below.
    with _locked_parents(path):
        _reject_links(path)
        if os.name == 'nt':
            from ._windows_private import verify_directory
            verify_directory(path)
        else:
            info = path.stat()
            if not stat.S_ISDIR(info.st_mode) or info.st_uid != os.getuid() or stat.S_IMODE(info.st_mode) & 0o077:
                raise ValueError('Private storage must be owner-only (0700).')
    return path


def _read_private(path: Path, *, max_bytes: int = MAX_BYTES) -> bytes:
    _reject_links(path)
    if os.name == 'nt':
        from ._windows_private import open_private
        fd = open_private(path, create=False)
    else:
        fd = os.open(path, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK)
    try:
        info = os.fstat(fd)
        unsafe_posix = os.name != 'nt' and (info.st_uid != os.getuid() or info.st_mode & 0o077)
        if not stat.S_ISREG(info.st_mode) or info.st_nlink != 1 or unsafe_posix or info.st_size > max_bytes:
            raise ValueError('Unsafe private storage file.')
        result = bytearray()
        while len(result) <= max_bytes:
            chunk = os.read(fd, min(65536, max_bytes + 1 - len(result)))
            if not chunk:
                break
            result.extend(chunk)
        if len(result) > max_bytes:
            raise ValueError('Private storage file is too large.')
        return bytes(result)
    finally:
        os.close(fd)


def _create_private(path: Path, data: bytes, *, max_bytes: int = MAX_BYTES) -> None:
    """Create a private file atomically, never replacing an existing destination."""
    if len(data) > max_bytes:
        raise ValueError('Profile is too large.')
    _reject_links(path)
    if os.name == 'nt':
        from ._windows_private import open_private
        fd = open_private(path, create=True)
    else:
        fd = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW, 0o600)
    with os.fdopen(fd, 'wb') as stream:
        stream.write(data)
        stream.flush()
        os.fsync(stream.fileno())


def _write_private(path: Path, data: bytes, *, max_bytes: int = MAX_BYTES) -> None:
    if len(data) > max_bytes:
        raise ValueError('Profile is too large.')
    _reject_links(path)
    if path.exists() or path.is_symlink():
        read_private(path, max_bytes=max_bytes)
    if os.name == 'nt':
        name = path.parent / ('.private-' + uuid.uuid4().hex)
        create_private(name, data, max_bytes=max_bytes)
    else:
        fd, raw_name = tempfile.mkstemp(prefix='.dashboard-', dir=path.parent)
        name = Path(raw_name)
        try:
            os.fchmod(fd, 0o600)
            with os.fdopen(fd, 'wb') as stream:
                stream.write(data)
                stream.flush()
                os.fsync(stream.fileno())
        except BaseException:
            name.unlink(missing_ok=True)
            raise
    try:
        _reject_links(path)
        os.replace(name, path)
    finally:
        name.unlink(missing_ok=True)


def private_directory(path: Path) -> Path:
    with _locked_parents(path):
        return _private_directory(path)


def read_private(path: Path, *, max_bytes: int = MAX_BYTES) -> bytes:
    with _locked_parents(path):
        return _read_private(path, max_bytes=max_bytes)


def create_private(path: Path, data: bytes, *, max_bytes: int = MAX_BYTES) -> None:
    with _locked_parents(path):
        _create_private(path, data, max_bytes=max_bytes)


def write_private(path: Path, data: bytes, *, max_bytes: int = MAX_BYTES) -> None:
    with _locked_parents(path):
        _write_private(path, data, max_bytes=max_bytes)
