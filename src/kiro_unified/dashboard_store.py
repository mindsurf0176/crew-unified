"""Private local dashboard profiles. Credential values belong only in Crew Vault."""
from __future__ import annotations
import json
import os
from pathlib import Path
import re
import stat
import tempfile
import threading
import uuid

from .catalog import parse_route

MAX_BYTES = 262144


def private_directory(path: Path) -> Path:
    path = path.absolute()
    for parent in reversed((path, *path.parents)):
        if parent.is_symlink():
            raise ValueError('Private storage must not contain symbolic links.')
        if not parent.exists():
            parent.mkdir(mode=0o700)
    info = path.stat()
    if info.st_uid != os.getuid() or stat.S_IMODE(info.st_mode) & 0o077:
        raise ValueError('Dashboard storage must be owner-only (0700).')
    return path


def read_private(path: Path) -> bytes:
    if path.is_symlink():
        raise ValueError('Private storage must not contain symbolic links.')
    fd = os.open(path, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK)
    try:
        info = os.fstat(fd)
        if not stat.S_ISREG(info.st_mode) or info.st_nlink != 1 or info.st_uid != os.getuid() or info.st_mode & 0o077 or info.st_size > MAX_BYTES:
            raise ValueError('Unsafe dashboard storage file.')
        return os.read(fd, MAX_BYTES + 1)
    finally:
        os.close(fd)


def write_private(path: Path, data: bytes) -> None:
    if len(data) > MAX_BYTES:
        raise ValueError('Profile is too large.')
    if path.exists() or path.is_symlink():
        read_private(path)
    fd, name = tempfile.mkstemp(prefix='.dashboard-', dir=path.parent)
    try:
        os.fchmod(fd, 0o600)
        with os.fdopen(fd, 'wb') as stream:
            stream.write(data)
            stream.flush()
            os.fsync(stream.fileno())
        os.replace(name, path)
    finally:
        if os.path.exists(name):
            os.unlink(name)


class DashboardStore:
    def __init__(self, crew_home: Path):
        self.directory = private_directory(crew_home / 'auth-store-staging' / 'crew-unified-dashboard')
        self.path = self.directory / 'profiles.json'
        self.lock = threading.RLock()

    def read(self) -> dict:
        with self.lock:
            try:
                value = json.loads(read_private(self.path))
            except FileNotFoundError:
                return {'connections': [], 'selected_id': None}
            if not isinstance(value, dict) or not isinstance(value.get('connections'), list):
                raise ValueError('Dashboard profile is invalid.')
            return value

    def write(self, value: dict) -> None:
        with self.lock:
            write_private(self.path, json.dumps(value, ensure_ascii=False, allow_nan=False).encode())

    def save(self, payload: dict, save_key) -> dict:
        allowed = {'id', 'route', 'model', 'label', 'api_key'}
        if set(payload) - allowed:
            raise ValueError('Unsupported connection fields.')
        route, model = payload.get('route'), payload.get('model', 'auto')
        if not isinstance(route, str) or not isinstance(model, str) or len(model) > 256 or not model.strip() or any(ord(c) < 32 for c in model):
            raise ValueError('Choose a route and model identifier.')
        parse_route(route + '/' + model)
        label = payload.get('label', route)
        if isinstance(label, str) and not label.strip() and not any(ord(c) < 32 for c in label):
            label = route
        if not isinstance(label, str) or not label.strip() or len(label) > 100 or any(ord(c) < 32 for c in label):
            raise ValueError('Label must contain 1–100 readable characters.')
        key = payload.get('api_key', '')
        if not isinstance(key, str) or len(key) > 16384 or any(ord(c) < 32 for c in key):
            raise ValueError('Invalid API key value.')
        if key and not route.endswith('-api'):
            raise ValueError('CLI login connections do not accept API keys.')
        with self.lock:
            profile = self.read()
            identifier = payload.get('id') or str(uuid.uuid4())
            if not isinstance(identifier, str) or not re.fullmatch(r'[a-zA-Z0-9-]{1,64}', identifier):
                raise ValueError('Invalid connection identifier.')
            existing = next((c for c in profile['connections'] if c['id'] == identifier), None)
            if payload.get('id') and existing is None:
                raise ValueError('Connection was not found.')
            entry = {'id': identifier, 'route': route, 'model': model, 'label': label.strip()}
            if existing and existing['route'] == route and existing.get('vault_ref'):
                entry['vault_ref'] = existing['vault_ref']
            if key:
                entry['vault_ref'] = save_key(identifier, route, key)
            profile['connections'] = [c for c in profile['connections'] if c['id'] != identifier] + [entry]
            if len(profile['connections']) > 100:
                raise ValueError('At most 100 connections can be saved.')
            self.write(profile)
            return entry
