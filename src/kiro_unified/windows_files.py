"""Windows file opens reject reparse points while holding ancestor handles."""
from __future__ import annotations

import os
from pathlib import Path


def open_no_reparse(path: Path, flags: int, mode: int = 0o600) -> int:
    import ctypes
    from ctypes import wintypes
    import msvcrt
    kernel = ctypes.WinDLL('kernel32', use_last_error=True)
    kernel.CreateFileW.argtypes = [wintypes.LPCWSTR, wintypes.DWORD, wintypes.DWORD, ctypes.c_void_p,
                                   wintypes.DWORD, wintypes.DWORD, wintypes.HANDLE]
    kernel.CreateFileW.restype = wintypes.HANDLE
    kernel.CloseHandle.argtypes = [wintypes.HANDLE]
    kernel.GetFileInformationByHandle.argtypes = [wintypes.HANDLE, ctypes.c_void_p]
    class Information(ctypes.Structure):
        _fields_ = [('attributes', wintypes.DWORD), ('created', wintypes.FILETIME),
                    ('accessed', wintypes.FILETIME), ('written', wintypes.FILETIME),
                    ('volume', wintypes.DWORD), ('size_high', wintypes.DWORD), ('size_low', wintypes.DWORD),
                    ('links', wintypes.DWORD), ('index_high', wintypes.DWORD), ('index_low', wintypes.DWORD)]
    invalid = ctypes.c_void_p(-1).value
    handles = []
    path = Path(os.path.abspath(path))
    if not path.drive or path.drive.startswith('\\\\') or ':' in str(path)[2:]:
        raise PermissionError('Windows file tools require a local drive path without alternate data streams.')
    def checked_open(value, access, disposition, attributes):
        handle = kernel.CreateFileW(str(value), access, 1 | 2, None, disposition,
                                    attributes | 0x00200000, None)  # OPEN_REPARSE_POINT; no SHARE_DELETE
        if handle == invalid:
            raise ctypes.WinError(ctypes.get_last_error())
        info = Information()
        if not kernel.GetFileInformationByHandle(handle, ctypes.byref(info)) or info.attributes & 0x400:
            kernel.CloseHandle(handle)
            raise PermissionError('Windows file tools refuse reparse points.')
        return handle
    try:
        # Locking every ancestor against rename/removal closes junction swaps
        # between policy resolution and the eventual leaf open.
        for parent in reversed(path.parents):
            handles.append(checked_open(parent, 0x80000000, 3, 0x02000000))  # READ_ATTRIBUTES, OPEN_EXISTING, BACKUP_SEMANTICS
        write = bool(flags & (os.O_WRONLY | os.O_RDWR))
        access = 0x80000000 | (0x40000000 if write else 0)
        disposition = 4 if flags & os.O_CREAT else 3  # OPEN_ALWAYS, OPEN_EXISTING
        if flags & os.O_EXCL and flags & os.O_CREAT:
            disposition = 1
        handle = checked_open(path, access, disposition, 0x80)
        try:
            fd = msvcrt.open_osfhandle(handle, (flags & ~(os.O_CREAT | os.O_EXCL | os.O_TRUNC)) | os.O_BINARY)
        except BaseException:
            kernel.CloseHandle(handle)
            raise
        try:
            if flags & os.O_TRUNC:
                os.ftruncate(fd, 0)
            return fd
        except BaseException:
            os.close(fd)
            raise
    finally:
        for handle in reversed(handles):
            kernel.CloseHandle(handle)
