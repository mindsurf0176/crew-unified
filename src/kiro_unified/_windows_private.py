"""Windows owner-only security descriptors and non-reparse file handles.

No chmod emulation: files are created with a protected current-user-only DACL.
Unsupported security descriptors/filesystems fail closed.
"""
from __future__ import annotations
import ctypes
from contextlib import contextmanager
from ctypes import wintypes as w
import os
from pathlib import Path

kernel = ctypes.WinDLL('kernel32', use_last_error=True)
advapi = ctypes.WinDLL('advapi32', use_last_error=True)
P = ctypes.c_void_p
DWORD = w.DWORD
HANDLE = w.HANDLE


def _function(lib, name, result, args):
    function = getattr(lib, name)
    function.restype, function.argtypes = result, args
    return function


_GetCurrentProcess = _function(kernel, 'GetCurrentProcess', HANDLE, [])
_CloseHandle = _function(kernel, 'CloseHandle', w.BOOL, [HANDLE])
_LocalFree = _function(kernel, 'LocalFree', P, [P])
_OpenProcessToken = _function(advapi, 'OpenProcessToken', w.BOOL, [HANDLE, DWORD, ctypes.POINTER(HANDLE)])
_GetTokenInformation = _function(advapi, 'GetTokenInformation', w.BOOL, [HANDLE, ctypes.c_int, P, DWORD, ctypes.POINTER(DWORD)])
_ConvertSid = _function(advapi, 'ConvertSidToStringSidW', w.BOOL, [P, ctypes.POINTER(w.LPWSTR)])
_ConvertSD = _function(advapi, 'ConvertStringSecurityDescriptorToSecurityDescriptorW', w.BOOL, [w.LPCWSTR, DWORD, ctypes.POINTER(P), ctypes.POINTER(DWORD)])
_GetSecurityInfo = _function(advapi, 'GetSecurityInfo', DWORD, [HANDLE, ctypes.c_int, DWORD, ctypes.POINTER(P), P, ctypes.POINTER(P), P, ctypes.POINTER(P)])
_GetControl = _function(advapi, 'GetSecurityDescriptorControl', w.BOOL, [P, ctypes.POINTER(w.WORD), ctypes.POINTER(DWORD)])
_GetAce = _function(advapi, 'GetAce', w.BOOL, [P, DWORD, ctypes.POINTER(P)])
_EqualSid = _function(advapi, 'EqualSid', w.BOOL, [P, P])


class SECURITY_ATTRIBUTES(ctypes.Structure):
    _fields_ = [('length', DWORD), ('descriptor', P), ('inherit', w.BOOL)]


class ACL(ctypes.Structure):
    _fields_ = [('revision', w.BYTE), ('reserved', w.BYTE), ('size', w.WORD), ('count', w.WORD), ('reserved2', w.WORD)]


class FILE_INFO(ctypes.Structure):
    _fields_ = [('attributes', DWORD), ('created', w.FILETIME), ('accessed', w.FILETIME), ('written', w.FILETIME),
                ('volume', DWORD), ('size_high', DWORD), ('size_low', DWORD), ('links', DWORD), ('index_high', DWORD), ('index_low', DWORD)]


_CreateFile = _function(kernel, 'CreateFileW', HANDLE, [w.LPCWSTR, DWORD, DWORD, ctypes.POINTER(SECURITY_ATTRIBUTES), DWORD, DWORD, HANDLE])
_CreateDirectory = _function(kernel, 'CreateDirectoryW', w.BOOL, [w.LPCWSTR, ctypes.POINTER(SECURITY_ATTRIBUTES)])
_FileInfo = _function(kernel, 'GetFileInformationByHandle', w.BOOL, [HANDLE, ctypes.POINTER(FILE_INFO)])


def _error(path: Path):
    code = ctypes.get_last_error()
    if code in (2, 3):
        raise FileNotFoundError(code, 'Private storage does not exist.', str(path))
    if code in (80, 183):
        raise FileExistsError(code, 'Private storage already exists.', str(path))
    raise OSError(code, 'Windows private storage operation failed.', str(path))


def _user():
    token = HANDLE()
    if not _OpenProcessToken(_GetCurrentProcess(), 8, ctypes.byref(token)):
        raise ValueError('Cannot verify Windows storage owner.')
    try:
        length = DWORD()
        _GetTokenInformation(token, 1, None, 0, ctypes.byref(length))
        buffer = ctypes.create_string_buffer(length.value)
        if not _GetTokenInformation(token, 1, buffer, length, ctypes.byref(length)):
            raise ValueError('Cannot verify Windows storage owner.')
        sid = ctypes.cast(buffer, ctypes.POINTER(P))[0]
        text = w.LPWSTR()
        if not _ConvertSid(sid, ctypes.byref(text)):
            raise ValueError('Cannot verify Windows storage owner.')
        try:
            return buffer, sid, text.value
        finally:
            _LocalFree(ctypes.cast(text, P))
    finally:
        _CloseHandle(token)


def _descriptor():
    _buffer, _sid, user = _user()
    descriptor = P()
    if not _ConvertSD('O:' + user + 'D:P(A;;FA;;;' + user + ')', 1, ctypes.byref(descriptor), None):
        raise ValueError('Cannot create private Windows storage permissions.')
    return descriptor, SECURITY_ATTRIBUTES(ctypes.sizeof(SECURITY_ATTRIBUTES), descriptor, False)


def _verify(handle, *, directory=False):
    info = FILE_INFO()
    if not _FileInfo(handle, ctypes.byref(info)) or info.attributes & 0x400 or bool(info.attributes & 0x10) != directory or (not directory and info.links != 1):
        raise ValueError('Unsafe Windows private storage object.')
    owner, dacl, descriptor = P(), P(), P()
    if _GetSecurityInfo(handle, 1, 5, ctypes.byref(owner), None, ctypes.byref(dacl), None, ctypes.byref(descriptor)):
        raise ValueError('Cannot verify Windows storage permissions.')
    try:
        buffer, sid, _text = _user()
        control, revision = w.WORD(), DWORD()
        if not _GetControl(descriptor, ctypes.byref(control), ctypes.byref(revision)) or not control.value & 0x1000 or not dacl or not _EqualSid(owner, sid):
            raise ValueError('Windows storage must have a protected owner-only DACL.')
        if ctypes.cast(dacl, ctypes.POINTER(ACL)).contents.count != 1:
            raise ValueError('Windows storage must allow only the current user.')
        ace = P()
        if not _GetAce(dacl, 0, ctypes.byref(ace)) or ctypes.c_ubyte.from_address(ace.value).value != 0 or not _EqualSid(P(ace.value + 8), sid):
            raise ValueError('Windows storage must allow only the current user.')
    finally:
        _LocalFree(descriptor)


def make_directory(path: Path) -> None:
    descriptor, attributes = _descriptor()
    try:
        if not _CreateDirectory(str(path), ctypes.byref(attributes)):
            _error(path)
    finally:
        _LocalFree(descriptor)


def verify_directory(path: Path) -> None:
    handle = _CreateFile(str(path), 0x80020000, 1, None, 3, 0x02200000, None)
    if handle == HANDLE(-1).value:
        _error(path)
    try:
        _verify(handle, directory=True)
    finally:
        _CloseHandle(handle)


def open_private(path: Path, *, create: bool) -> int:
    import msvcrt
    descriptor, attributes = _descriptor() if create else (None, None)
    handle = _CreateFile(str(path), (0x40000000 if create else 0x80000000) | 0x20000, 1,
                         ctypes.byref(attributes) if attributes else None, 1 if create else 3, 0x00200000, None)
    if descriptor:
        _LocalFree(descriptor)
    if handle == HANDLE(-1).value:
        _error(path)
    try:
        _verify(handle)
        fd = msvcrt.open_osfhandle(handle, (os.O_WRONLY if create else os.O_RDONLY) | os.O_BINARY)
    except BaseException:
        _CloseHandle(handle)
        raise
    return fd


@contextmanager
def lock_parents(path: Path):
    """Hold non-delete-sharing handles to ancestors, rejecting all reparse points.

    Holding every ancestor until the final operation completes prevents replacing
    a checked directory with a junction between validation and file access.
    """
    handles = []
    try:
        for parent in reversed(path.absolute().parents):
            # Metadata-only access does not participate in Windows sharing checks.
            # GENERIC_READ includes FILE_LIST_DIRECTORY and makes no-SHARE_DELETE
            # effective against rename/junction replacement.
            handle = _CreateFile(str(parent), 0x80020000, 3, None, 3, 0x02200000, None)
            if handle == HANDLE(-1).value:
                if ctypes.get_last_error() in (2, 3):
                    break
                _error(parent)
            handles.append(handle)
            info = FILE_INFO()
            if not _FileInfo(handle, ctypes.byref(info)) or info.attributes & 0x400 or not info.attributes & 0x10:
                raise ValueError('Private storage ancestors must be normal directories.')
        yield
    finally:
        for handle in reversed(handles):
            _CloseHandle(handle)
