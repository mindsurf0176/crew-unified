import asyncio
import os
import signal
import sys

import pytest

from kiro_unified.mcp import McpClient


@pytest.mark.asyncio
@pytest.mark.skipif(os.name != 'posix', reason='POSIX process group boundary')
async def test_mcp_launcher_exit_does_not_leave_background_descendants(tmp_path):
    process = await asyncio.create_subprocess_exec(sys.executable, '-c',
        'import subprocess,sys; child=subprocess.Popen([sys.executable,"-c","import time; time.sleep(120)"],stdin=subprocess.DEVNULL,stdout=subprocess.DEVNULL,stderr=subprocess.DEVNULL); print(child.pid,flush=True)',
        stdout=asyncio.subprocess.PIPE, stderr=asyncio.subprocess.PIPE, start_new_session=True)
    output, _ = await process.communicate()
    pid = int(output)
    assert process.returncode == 0
    client = McpClient({}, str(tmp_path))
    client.process = process
    await client.close()
    for _ in range(30):
        check = await asyncio.create_subprocess_exec('/bin/ps', '-o', 'stat=', '-p', str(pid), stdout=asyncio.subprocess.PIPE)
        state, _ = await check.communicate()
        if not state.strip() or state.strip().startswith(b'Z'):
            return
        await asyncio.sleep(0.02)
    os.kill(pid, signal.SIGKILL)
    pytest.fail('MCP child survived its launcher and client close')
