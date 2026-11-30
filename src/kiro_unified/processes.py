"""Bounded child trees and explicit Bash semantics on supported operating systems."""
from __future__ import annotations

import asyncio
import os
from pathlib import Path
import shutil
import signal
import subprocess
import sys
import uuid


def shell_argv(command: str, *, bash: bool = False) -> list[str]:
    if os.name != 'nt':
        return ['/bin/bash', '--noprofile', '--norc', '-c', command] if bash else ['/bin/sh', '-c', command]
    configured = os.environ.get('CREW_UNIFIED_BASH')
    candidates = [configured] if configured else []
    for variable in ('ProgramFiles', 'ProgramFiles(x86)', 'LOCALAPPDATA'):
        if base := os.environ.get(variable):
            candidates.extend([str(Path(base) / 'Git/bin/bash.exe'), str(Path(base) / 'Programs/Git/bin/bash.exe')])
    if discovered := shutil.which('bash.exe'):
        # System32 bash is a WSL launcher, not a native Git Bash interpreter.
        if 'system32' not in discovered.lower().replace('\\', '/').split('/'):
            candidates.append(discovered)
    executable = next((value for value in candidates if value and Path(value).is_file()), None)
    if not executable:
        raise RuntimeError('Windows shell tools and command hooks require Git for Windows Bash. Set CREW_UNIFIED_BASH to its bash.exe if it is not detected.')
    return [executable, '--noprofile', '--norc', '-c', command]


def native_argv(argv: list[str]) -> list[str]:
    """Never pass provider arguments through cmd.exe's second parser."""
    if os.name != 'nt':
        return argv
    executable = shutil.which(argv[0]) or argv[0]
    path = Path(executable)
    if path.suffix.lower() in {'.cmd', '.bat'}:
        # npm's standard shims name their real Node entrypoint. Admit only the
        # fixed node invocation, never execute/interpolate arbitrary batch text.
        import re
        text = path.read_text(encoding='utf-8', errors='replace')
        matches = re.findall(r'"%dp0%\\([^"\r\n]+\.(?:js|mjs|cjs))"', text, re.I)
        matches += re.findall(r'"%~dp0\\([^"\r\n]+\.(?:js|mjs|cjs))"', text, re.I)
        targets = {str((path.parent / value.replace('\\', '/')).resolve()) for value in matches}
        if len(targets) != 1:
            raise OSError('Batch commands require a direct executable or standard npm Node shim.')
        target = next(iter(targets))
        node = path.parent / 'node.exe'
        node_binary = str(node) if node.is_file() else shutil.which('node.exe')
        if not node_binary or not Path(target).is_file():
            raise OSError('The npm shim Node executable or entrypoint was not found.')
        return [node_binary, target, *argv[1:]]
    return [executable, *argv[1:]]


def _kernel():
    import ctypes
    from ctypes import wintypes
    kernel = ctypes.WinDLL('kernel32', use_last_error=True)
    kernel.CreateJobObjectW.restype = wintypes.HANDLE
    kernel.CreateJobObjectW.argtypes = [ctypes.c_void_p, wintypes.LPCWSTR]
    kernel.CreateEventW.restype = wintypes.HANDLE
    kernel.CreateEventW.argtypes = [ctypes.c_void_p, wintypes.BOOL, wintypes.BOOL, wintypes.LPCWSTR]
    kernel.OpenEventW.restype = wintypes.HANDLE
    kernel.OpenEventW.argtypes = [wintypes.DWORD, wintypes.BOOL, wintypes.LPCWSTR]
    kernel.OpenProcess.restype = wintypes.HANDLE
    kernel.OpenProcess.argtypes = [wintypes.DWORD, wintypes.BOOL, wintypes.DWORD]
    for name in ('CloseHandle', 'SetEvent', 'WaitForSingleObject'):
        getattr(kernel, name).argtypes = [wintypes.HANDLE] + ([wintypes.DWORD] if name == 'WaitForSingleObject' else [])
    kernel.AssignProcessToJobObject.argtypes = [wintypes.HANDLE, wintypes.HANDLE]
    kernel.TerminateJobObject.argtypes = [wintypes.HANDLE, wintypes.UINT]
    return kernel


async def spawn(*argv: str, **kwargs) -> asyncio.subprocess.Process:
    argv = native_argv(list(argv))
    if os.name != 'nt':
        return await asyncio.create_subprocess_exec(*argv, start_new_session=True, **kwargs)
    # The launcher waits before spawning the actual command. Assigning the
    # launcher to the Job first prevents descendants escaping an assignment race.
    import ctypes
    kernel = _kernel()
    name = 'Local\\CrewUnified-' + uuid.uuid4().hex
    event = kernel.CreateEventW(None, True, False, name)
    job = kernel.CreateJobObjectW(None, None)
    if not event or not job:
        if event: kernel.CloseHandle(event)
        if job: kernel.CloseHandle(job)
        raise OSError('Windows process isolation could not be established.')
    from ctypes import wintypes
    class BasicLimit(ctypes.Structure):
        _fields_ = [('per_process', ctypes.c_int64), ('per_job', ctypes.c_int64),
                    ('flags', wintypes.DWORD), ('minimum', ctypes.c_size_t), ('maximum', ctypes.c_size_t),
                    ('active', wintypes.DWORD), ('affinity', ctypes.c_size_t),
                    ('priority', wintypes.DWORD), ('scheduling', wintypes.DWORD)]
    class IoCounters(ctypes.Structure):
        _fields_ = [(name, ctypes.c_uint64) for name in ('read_ops', 'write_ops', 'other_ops', 'read_bytes', 'write_bytes', 'other_bytes')]
    class ExtendedLimit(ctypes.Structure):
        _fields_ = [('basic', BasicLimit), ('io', IoCounters), ('process_memory', ctypes.c_size_t),
                    ('job_memory', ctypes.c_size_t), ('peak_process', ctypes.c_size_t), ('peak_job', ctypes.c_size_t)]
    limits = ExtendedLimit()
    limits.basic.flags = 0x2000  # JOB_OBJECT_LIMIT_KILL_ON_JOB_CLOSE
    kernel.SetInformationJobObject.argtypes = [wintypes.HANDLE, ctypes.c_int, ctypes.c_void_p, wintypes.DWORD]
    if not kernel.SetInformationJobObject(job, 9, ctypes.byref(limits), ctypes.sizeof(limits)):
        kernel.CloseHandle(event)
        kernel.CloseHandle(job)
        raise OSError('Cannot configure Windows child tree cleanup.')
    process = None
    try:
        launcher = str(Path(__file__).resolve())
        process = await asyncio.create_subprocess_exec(sys.executable, '-I', launcher, name, *argv, **kwargs)
        handle = kernel.OpenProcess(0x0100 | 0x0001, False, process.pid)  # SET_QUOTA | TERMINATE
        if not handle:
            raise OSError('Cannot open Windows child process for isolation.')
        try:
            if not kernel.AssignProcessToJobObject(job, handle):
                raise OSError('Cannot assign Windows child process to a Job.')
        finally:
            kernel.CloseHandle(handle)
        process._crew_job = job
        process._crew_event = event
        if not kernel.SetEvent(event):
            raise OSError('Cannot release isolated Windows child process.')
        return process
    except BaseException:
        kernel.TerminateJobObject(job, 1)
        kernel.CloseHandle(job)
        if process:
            process._crew_job = None
            if process.returncode is None:
                process.kill()
            await process.wait()
        raise
    finally:
        if process is None or getattr(process, "_crew_job", None) != job:
            kernel.CloseHandle(event)


async def terminate_tree(process: asyncio.subprocess.Process, *, graceful: bool = False) -> None:
    if os.name == 'nt':
        event = getattr(process, '_crew_event', None)
        if event:
            _kernel().CloseHandle(event)
            process._crew_event = None
        job = getattr(process, '_crew_job', None)
        if job:
            kernel = _kernel()
            kernel.TerminateJobObject(job, 1)
            kernel.CloseHandle(job)
            process._crew_job = None
        elif process.returncode is None:
            process.kill()
        if process.returncode is None:
            await process.wait()
        return
    try:
        os.killpg(process.pid, signal.SIGTERM if graceful else signal.SIGKILL)
    except (ProcessLookupError, PermissionError):
        pass
    if graceful:
        try:
            await asyncio.wait_for(process.wait(), 3)
        except TimeoutError:
            pass
        # A leader can exit while descendants still hold the group.
        try:
            os.killpg(process.pid, signal.SIGKILL)
        except (ProcessLookupError, PermissionError):
            pass
    if process.returncode is None:
        await process.wait()


def _launch() -> int:
    kernel = _kernel()
    event = kernel.OpenEventW(0x00100000, False, sys.argv[1])  # SYNCHRONIZE
    if not event:
        return 125
    try:
        if kernel.WaitForSingleObject(event, 15000) != 0:
            return 125
    finally:
        kernel.CloseHandle(event)
    # No shell; inherited standard handles stream directly to the caller.
    return subprocess.call(sys.argv[2:])


if __name__ == '__main__':
    raise SystemExit(_launch())
