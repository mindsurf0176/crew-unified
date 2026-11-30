"""Installed CLI startup on native OS handles; no accounts or live Crew home."""
import http.client
import json
import os
from pathlib import Path
import queue
import re
import subprocess
import sys
import threading
from urllib.parse import urlsplit

from kiro_unified.private_storage import read_private


def test_cli_private_startup_file_and_authenticated_state(tmp_path):
    env = dict(os.environ, PYTHONIOENCODING='utf-8', KIRO_UNIFIED_CREW_PYTHON='')
    home = tmp_path / '새 Crew 홈'
    process = subprocess.Popen([sys.executable, '-u', '-m', 'kiro_unified.cli', 'dashboard',
                                '--home', str(home), '--port', '0', '--no-open'],
                               stdout=subprocess.PIPE, stderr=subprocess.PIPE, env=env,
                               text=True, encoding='utf-8')
    lines = queue.Queue()
    def read_startup():
        try:
            for _ in range(2):
                lines.put(process.stdout.readline().strip())
        except (OSError, ValueError):
            pass  # The main thread may close pipes after terminating a stalled startup.
    threading.Thread(target=read_startup, daemon=True).start()
    try:
        address, owner_file = lines.get(timeout=60), lines.get(timeout=60)
        assert address.startswith('Crew Unified dashboard: http://127.0.0.1:')
        assert owner_file.startswith('Owner startup file: ')
        assert '#access=' not in address + owner_file
        origin = address.removeprefix('Crew Unified dashboard: ')
        startup = Path(owner_file.removeprefix('Owner startup file: '))
        assert startup.is_relative_to(home)
        token = re.search(r'#access=([^"<]+)', read_private(startup).decode('utf-8')).group(1)
        parsed = urlsplit(origin)
        connection = http.client.HTTPConnection(parsed.hostname, parsed.port, timeout=10)
        connection.request('GET', '/api/state')
        response = connection.getresponse()
        assert response.status == 401
        response.read()
        connection.request('POST', '/api/session', body=json.dumps({'token': token}),
                           headers={'Origin': origin, 'Content-Type': 'application/json'})
        response = connection.getresponse()
        assert response.status == 200
        assert response.getheader('Set-Cookie') is None
        session = json.loads(response.read())
        connection.request('GET', '/api/state', headers={'Authorization': 'Bearer ' + session['session_token']})
        response = connection.getresponse()
        assert response.status == 200
        state = json.loads(response.read())
        assert state['connections'] == []
        connection.close()
        assert not (home / 'config.json').exists()
    finally:
        process.terminate()
        try:
            process.communicate(timeout=10)
        except subprocess.TimeoutExpired:
            process.kill()
            process.communicate(timeout=5)
