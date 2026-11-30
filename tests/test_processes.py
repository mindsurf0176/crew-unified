import asyncio
import os
from pathlib import Path
import sys

import pytest

from kiro_unified.processes import spawn, terminate_tree, native_argv, shell_argv


@pytest.mark.asyncio
async def test_spawn_streams_unicode_without_shell_reparsing(tmp_path):
    value = '한글 "quotes" & %PATH% $() !'
    process = await spawn(sys.executable, '-c', 'import sys; sys.stdout.buffer.write(sys.argv[1].encode("utf-8"))', value,
                          cwd=str(tmp_path), stdout=asyncio.subprocess.PIPE)
    try:
        output, _ = await process.communicate()
        assert output.decode('utf-8') == value
        assert process.returncode == 0
    finally:
        await terminate_tree(process)


@pytest.mark.skipif(os.name != 'nt', reason='Windows Job Object integration')
@pytest.mark.asyncio
async def test_windows_job_reaps_child_after_launcher_exits(tmp_path):
    import ctypes
    from ctypes import wintypes
    kernel = ctypes.WinDLL('kernel32', use_last_error=True)
    kernel.OpenProcess.argtypes = [wintypes.DWORD, wintypes.BOOL, wintypes.DWORD]
    kernel.OpenProcess.restype = wintypes.HANDLE
    kernel.WaitForSingleObject.argtypes = [wintypes.HANDLE, wintypes.DWORD]
    kernel.CloseHandle.argtypes = [wintypes.HANDLE]
    code = 'import subprocess,sys; child=subprocess.Popen([sys.executable,"-c","import time; time.sleep(120)"],stdin=subprocess.DEVNULL,stdout=subprocess.DEVNULL,stderr=subprocess.DEVNULL); print(child.pid,flush=True)'
    process = await spawn(sys.executable, '-c', code, stdout=asyncio.subprocess.PIPE)
    output, _ = await process.communicate()
    pid = int(output)
    handle = kernel.OpenProcess(0x00100000, False, pid)
    assert handle
    try:
        assert kernel.WaitForSingleObject(handle, 0) == 258
        await terminate_tree(process)
        assert kernel.WaitForSingleObject(handle, 5000) == 0
    finally:
        kernel.CloseHandle(handle)


@pytest.mark.skipif(os.name != 'nt', reason='Windows npm shim parser')
def test_windows_npm_shim_bypasses_batch_parser(tmp_path):
    (tmp_path / 'node.exe').touch()
    target = tmp_path / 'node_modules/gemini/index.js'
    target.parent.mkdir(parents=True)
    target.touch()
    shim = tmp_path / 'gemini.cmd'
    shim.write_text('@"%dp0%\\node_modules\\gemini\\index.js" %*', encoding='utf-8')
    args = ['--prompt', '& echo secret %PATH%']
    assert native_argv([str(shim), *args]) == [str(tmp_path / 'node.exe'), str(target), *args]
    shim.write_text('@echo anything %*', encoding='utf-8')
    with pytest.raises(OSError, match='Batch commands'):
        native_argv([str(shim), *args])


@pytest.mark.skipif(os.name != 'nt', reason='Windows file handle boundary')
def test_windows_native_file_tools_roundtrip_utf8(tmp_path):
    from kiro_unified.engine import Engine
    path = tmp_path / '한글.txt'
    with os.fdopen(Engine._open_no_symlink(path, os.O_CREAT | os.O_WRONLY | os.O_TRUNC), 'w', encoding='utf-8') as stream:
        stream.write('모델 연결')
    with os.fdopen(Engine._open_no_symlink(path, os.O_RDONLY), 'rb') as stream:
        assert stream.read().decode('utf-8') == '모델 연결'
