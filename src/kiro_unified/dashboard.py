"""Loopback-only dashboard HTTP server with same-origin, write-only secret input."""
from __future__ import annotations
import argparse
import asyncio
import errno
import hmac
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from importlib.resources import files
import json
import mimetypes
import os
from pathlib import Path
import secrets
import shlex
from socketserver import TCPServer
import subprocess
import sys
import threading
from urllib.parse import urlsplit
import webbrowser

from . import __version__
from .catalog import PROVIDERS
from .crew_bridge import CrewBridge
from .activity import ActivityStore
from .dashboard_store import DashboardStore, write_private

REPOSITORY = 'https://github.com/mindsurf0176/crew-unified'
MAX_BODY = 32768
LOGIN_COMMANDS = {'codex-login': 'codex login', 'claude-login': 'claude auth login', 'gemini-login': 'gemini',
                  'antigravity-oauth': 'cru antigravity login', 'opencodex': 'cru opencodex open'}


def open_login(route: str, *, home: Path | None = None) -> dict:
    command = LOGIN_COMMANDS.get(route)
    if not command:
        raise ValueError('Choose an official CLI login route.')
    opened = False
    if route in {'antigravity-oauth', 'opencodex'}:
        target = ['opencodex', 'open'] if route == 'opencodex' else ['antigravity', 'login']
        argv = [sys.executable, '-I', '-m', 'kiro_unified.cli', *target]
        if home is not None:
            argv.extend(['--home', str(home)])
        command = shlex.join(argv)
        if sys.platform == 'darwin':
            subprocess.run(['/usr/bin/osascript', '-e', 'tell application "Terminal" to activate',
                            '-e', 'tell application "Terminal" to do script ' + json.dumps(command)],
                           check=True, capture_output=True, timeout=10)
            opened = True
        elif sys.platform == 'win32':
            subprocess.Popen(argv, creationflags=0x00000010, close_fds=True)
            opened = True
            command = ''  # The direct argv launch needs no shell representation.
        return {'opened': opened, 'command': command,
                'note': 'Complete provider sign-in in the OpenCodex dashboard. Opening it does not verify model access.' if route == 'opencodex' else 'Complete the separate Crew Google sign-in. Opening this flow does not verify model access; existing CLI accounts remain separate.'}
    if sys.platform == 'darwin':
        # Only fixed, product-owned command strings enter the AppleScript.
        subprocess.run(['/usr/bin/osascript', '-e', 'tell application "Terminal" to activate',
                        '-e', 'tell application "Terminal" to do script ' + json.dumps(command)],
                       check=True, capture_output=True, timeout=10)
        opened = True
    elif sys.platform == 'win32':
        # Never interpolate connection fields, model names or credentials.
        terminal = Path(os.environ.get('SystemRoot', r'C:\Windows')) / 'System32' / 'cmd.exe'
        subprocess.Popen([str(terminal), '/d', '/k', command],
                         creationflags=0x00000010, close_fds=True)  # CREATE_NEW_CONSOLE
        opened = True
    return {'opened': opened, 'command': command,
            'note': 'Complete the official CLI flow in your terminal. Opening a terminal does not verify authentication.'}


class Dashboard:
    def __init__(self, home: Path, *, bridge=None, login=None, diagnostics=None, assets=None):
        self.home = home
        self.store = DashboardStore(home)
        self.bridge = bridge or CrewBridge(home)
        self.activity = ActivityStore(home)
        self.login = login or (lambda route: open_login(route, home=self.home))
        if diagnostics is None:
            from .diagnostics import doctor
            diagnostics = lambda: doctor(home=self.home)
        self.diagnose = diagnostics
        self.assets = assets or files('kiro_unified').joinpath('web')
        self.csrf = secrets.token_urlsafe(32)
        self.owner_access = secrets.token_urlsafe(48)
        self.session_token = secrets.token_urlsafe(48)
        self.owner_access_used = False
        self.diagnostics = None
        self.lock = threading.RLock()

    def state(self) -> dict:
        profile = self.store.read()
        selected = next((c for c in profile['connections'] if c['id'] == profile.get('selected_id')), None)
        activity = self.activity.snapshot()
        latest = {}
        by_id = {c['id']: c for c in profile['connections']}
        from .google_oauth import GoogleOAuthManager, OAuthError
        try:
            google_binding = GoogleOAuthManager(self.home).credential_binding()
        except (OAuthError, OSError, ValueError):
            google_binding = None
        for record in activity['records']:
            connection = by_id.get(record['id'])
            if (record['kind'] == 'connection_test' and connection and record['id'] not in latest
                    and record['route'] == connection['route'] and record['model'] == connection['model']
                    and (record['route'] != 'antigravity-oauth' or google_binding is not None and record.get('auth_binding') == google_binding)
                    and record['checked_at'] >= connection.get('updated_at', '')):
                latest[record['id']] = record
        connections = [{key: c[key] for key in ('id', 'route', 'model', 'label')} |
                       {'key_present': bool(c.get('vault_ref')), 'selected': c['id'] == profile.get('selected_id'),
                        'live_status': ('live_verified' if latest[c['id']]['status'] == 'success' else 'live_failed') if c['id'] in latest else 'live_unverified',
                        'latest_test': latest.get(c['id'])} for c in profile['connections']]
        from .antigravity import direct_status
        try:
            google_oauth = direct_status(self.home)
        except (OSError, ValueError):
            google_oauth = {'authenticated': False, 'code': 'setup_required', 'live_status': 'live_unverified'}
        from .opencodex_config import connection_status
        opencodex = connection_status(self.home)
        return {'version': __version__, 'repository_url': REPOSITORY, 'providers': list(PROVIDERS),
                'selected_model': selected['route'] + '/' + selected['model'] if selected else None,
                'connections': connections, 'crew': self.bridge.status(), 'diagnostics': self.diagnostics,
                'activity': activity['summary'], 'google_oauth': google_oauth, 'opencodex': opencodex}

    def post(self, path: str, payload: dict) -> dict:
        # Explicit hook decisions must remain responsive during a model test.
        if path == '/api/confirmations/resolve':
            from .hook_confirmations import resolve
            if set(payload) != {'id', 'approved'} or not isinstance(payload['id'], str) or type(payload['approved']) is not bool:
                raise ValueError('Choose approve or reject for one pending hook.')
            return resolve(self.home, payload['id'], payload['approved'])
        with self.lock:
            if path == '/api/connections':
                self.store.save(payload, self.bridge.save_key)
                return self.state()
            if path in ('/api/connections/select', '/api/connections/delete'):
                if set(payload) != {'id'} or not isinstance(payload['id'], str):
                    raise ValueError('Choose a saved connection.')
                profile = self.store.read()
                if not any(c['id'] == payload['id'] for c in profile['connections']):
                    raise ValueError('Connection was not found.')
                if path.endswith('/select'):
                    profile['selected_id'] = payload['id']
                else:
                    profile['connections'] = [c for c in profile['connections'] if c['id'] != payload['id']]
                    if profile.get('selected_id') == payload['id']:
                        profile['selected_id'] = None
                self.store.write(profile)
                return self.state()
            if path == '/api/connections/test':
                if set(payload) != {'id', 'confirm'} or payload['confirm'] is not True or not isinstance(payload['id'], str):
                    raise ValueError('Confirm one real provider request before testing a saved connection. API billing may apply.')
                profile = self.store.read()
                selected = next((c for c in profile['connections'] if c['id'] == payload['id']), None)
                if selected is None:
                    raise ValueError('Connection was not found.')
                # Bridge returns product-owned metadata only, never the response body.
                result = self.bridge.test_connection(selected)
                if not result.get('activity_saved'):
                    self.activity.append(result)
                return result
            if path == '/api/opencodex/models' and not payload:
                from .opencodex_config import fetch_models, OpenCodexConfigError
                try:
                    return asyncio.run(fetch_models(self.home))
                except OpenCodexConfigError as error:
                    return {'models': [], 'catalog_access': 'unverified', 'code': error.code,
                            'note': str(error), 'inference_requests': 0}
            if path == '/api/antigravity/models' and not payload:
                from .antigravity import direct_available_models
                from .google_oauth import OAuthError
                from .providers import ProviderError
                try:
                    return asyncio.run(direct_available_models(self.home))
                except (OAuthError, ProviderError) as error:
                    return {'models': [], 'catalog_access': 'unverified', 'code': error.code,
                            'note': str(error), 'inference_requests': 0}
            if path == '/api/diagnostics/run' and not payload:
                self.diagnostics = self.diagnose()
                return self.diagnostics
            if path == '/api/crew/preview' and not payload:
                return self.bridge.preview(self.store.read())
            if path == '/api/crew/apply' and set(payload) == {'preview_id'} and isinstance(payload['preview_id'], str):
                return self.bridge.apply(payload['preview_id'], self.store.directory)
            if path == '/api/login' and set(payload) == {'route'} and isinstance(payload['route'], str):
                if payload['route'] not in LOGIN_COMMANDS:
                    raise ValueError('Choose an official CLI login route.')
                return self.login(payload['route'])
            raise ValueError('Unsupported dashboard request.')


def create_server(home: Path, *, port: int = 17840, dashboard: Dashboard | None = None) -> ThreadingHTTPServer:
    app = dashboard or Dashboard(home)

    class Handler(BaseHTTPRequestHandler):
        server_version = 'CrewUnified'

        def log_message(self, *_args):
            pass  # No URLs, HTTP bodies, credential values or CSRF tokens in logs.

        def reply(self, status, body, content_type='application/json; charset=utf-8'):
            if not isinstance(body, bytes):
                body = json.dumps(body, ensure_ascii=False, allow_nan=False).encode()
            self.send_response(status)
            self.send_header('Content-Type', content_type)
            self.send_header('Content-Length', str(len(body)))
            self.send_header('Cache-Control', 'no-store')
            self.send_header('X-Content-Type-Options', 'nosniff')
            self.send_header('Referrer-Policy', 'no-referrer')
            self.send_header('Content-Security-Policy', "default-src 'self'; script-src 'self'; style-src 'self'; img-src 'self' data:; connect-src 'self'; frame-ancestors 'none'; base-uri 'none'; form-action 'self'")
            self.end_headers()
            self.wfile.write(body)

        def authenticated(self):
            value = self.headers.get('Authorization', '')
            try:
                return hmac.compare_digest(value, 'Bearer ' + app.session_token)
            except (TypeError, UnicodeError):
                return False

        def require_session(self):
            if not self.authenticated():
                self.reply(401, {'error': 'Open the owner-only startup file printed by crew-unified dashboard.'})
                return False
            return True

        def check_origin(self, *, write=False):
            expected = '127.0.0.1:' + str(self.server.server_port)
            if self.headers.get('Host') != expected:
                self.reply(403, {'error': 'Invalid local dashboard host.'})
                return False
            origin = self.headers.get('Origin')
            if origin is not None and origin != 'http://' + expected:
                self.reply(403, {'error': 'Cross-origin requests are not allowed.'})
                return False
            if write and (origin != 'http://' + expected or not hmac.compare_digest(self.headers.get('X-CSRF-Token', ''), app.csrf)):
                self.reply(403, {'error': 'Reload the dashboard before making changes.'})
                return False
            return True

        def do_GET(self):
            if not self.check_origin():
                return
            path = urlsplit(self.path).path
            try:
                if path == '/api/session':
                    if self.require_session():
                        self.reply(200, {'csrf_token': app.csrf})
                    return
                if path == '/api/confirmations':
                    if not self.require_session():
                        return
                    from .hook_confirmations import list_pending
                    self.reply(200, {'pending': list_pending(app.home)})
                    return
                if path == '/api/activity':
                    if not self.require_session():
                        return
                    self.reply(200, app.activity.snapshot())
                    return
                if path == '/api/state':
                    if not self.require_session():
                        return
                    self.reply(200, app.state())
                    return
                names = {'/': 'index.html', '/index.html': 'index.html', '/app.js': 'app.js', '/app.css': 'app.css'}
                if path not in names:
                    self.reply(404, {'error': 'Page was not found.'})
                    return
                name = names[path]
                body = app.assets.joinpath(name).read_bytes()
                if name == 'index.html':
                    body = body.replace(b'__CREW_UNIFIED_CSRF__', b'')
                self.reply(200, body, (mimetypes.guess_type(name)[0] or 'application/octet-stream') + '; charset=utf-8')
            except (OSError, ValueError):
                self.reply(503, {'error': 'Dashboard resources are unavailable. Reinstall the package or check private storage permissions.'})

        def do_POST(self):
            path = urlsplit(self.path).path
            session_request = path == '/api/session'
            if not self.check_origin(write=not session_request):
                return
            if session_request:
                expected_origin = 'http://127.0.0.1:' + str(self.server.server_port)
                if self.headers.get('Origin') != expected_origin:
                    self.reply(403, {'error': 'Invalid dashboard origin.'})
                    return
            elif not self.require_session():
                return
            try:
                if self.headers.get('Transfer-Encoding') or self.headers.get_content_type() != 'application/json':
                    raise ValueError('Send a JSON request.')
                raw_length = self.headers.get('Content-Length', '')
                if not raw_length.isdecimal() or not 0 < int(raw_length) <= MAX_BODY:
                    self.reply(413, {'error': 'Request body is too large or missing.'})
                    return
                self.connection.settimeout(10)
                body = self.rfile.read(int(raw_length))
                payload = json.loads(body, parse_constant=lambda _value: (_ for _ in ()).throw(ValueError('Invalid JSON.')))
                if not isinstance(payload, dict):
                    raise ValueError('Request must be a JSON object.')
                if session_request:
                    with app.lock:
                        token = payload.get('token')
                        if set(payload) != {'token'} or not isinstance(token, str) or app.owner_access_used or not hmac.compare_digest(token, app.owner_access):
                            self.reply(401, {'error': 'Startup link expired or invalid. Restart the dashboard to create a new owner link.'})
                            return
                        app.owner_access_used = True
                    self.reply(200, {'session_token': app.session_token, 'csrf_token': app.csrf})
                    return
                result = app.post(path, payload)
                self.reply(200, result)
            except (ValueError, UnicodeError) as error:
                # Product validation messages never include credential input.
                self.reply(400, {'error': str(error) if isinstance(error, ValueError) and not isinstance(error, json.JSONDecodeError) else 'Invalid JSON request.'})
            except Exception:
                self.reply(503, {'error': 'The local operation failed. Check installation and storage permissions.'})

    class LoopbackServer(ThreadingHTTPServer):
        def server_bind(self):
            # This service has a fixed numeric loopback address. Reverse DNS is
            # unnecessary and can stall startup on offline/slow-resolver hosts.
            TCPServer.server_bind(self)
            self.server_name = 'localhost'
            self.server_port = self.server_address[1]

    server = LoopbackServer(('127.0.0.1', port), Handler)
    server.daemon_threads = True
    server.dashboard = app
    url = 'http://127.0.0.1:' + str(server.server_port)
    app.bootstrap_path = app.store.directory / ('startup-' + str(server.server_port) + '.html')
    bootstrap = '<!doctype html><meta charset="utf-8"><meta name="referrer" content="no-referrer"><meta http-equiv="refresh" content="0;url=' + url + '/#access=' + app.owner_access + '"><title>Open Crew Unified</title><p>Opening your local dashboard.</p>'
    write_private(app.bootstrap_path, bootstrap.encode())
    return server


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog='crew-unified dashboard')
    parser.add_argument('--port', type=int, default=17840)
    parser.add_argument('--no-open', action='store_true')
    parser.add_argument('--home', type=Path, default=Path(os.environ.get('KIROCREW_HOME', Path.home() / '.kiro/crew')))
    args = parser.parse_args(argv)
    if not 0 <= args.port <= 65535:
        parser.error('Port must be between 0 and 65535.')
    try:
        server = create_server(args.home, port=args.port)
    except OSError as error:
        if error.errno == errno.EADDRINUSE:
            parser.exit(1, f'Port {args.port} is already in use. Stop the existing server or choose another --port.\n')
        raise
    url = 'http://127.0.0.1:' + str(server.server_port)
    print('Crew Unified dashboard: ' + url, flush=True)
    print('Owner startup file: ' + str(server.dashboard.bootstrap_path), flush=True)
    if not args.no_open:
        webbrowser.open(server.dashboard.bootstrap_path.as_uri())
    try:
        server.serve_forever()
    except KeyboardInterrupt:
        pass
    finally:
        server.server_close()
    return 0


if __name__ == '__main__':
    raise SystemExit(main())
