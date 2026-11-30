"""Explicit dashboard-owner consent for exact configured hooks, never auto grants."""
from __future__ import annotations
import asyncio
import hashlib
import hmac
import json
from pathlib import Path
import re
import secrets
import time
import uuid

from .private_storage import private_directory, create_private, read_private, _locked_parents

MAX_PENDING = 64
MAX_BYTES = 32768
_FIELDS = {'id', 'nonce', 'digest', 'session_id', 'event', 'index', 'entry', 'created_at', 'expires_at'}


def _directory(home: Path) -> Path:
    return private_directory(Path(home) / 'auth-store-staging' / 'unified-hook-confirmations')


def _path(directory: Path, identifier: str, kind: str) -> Path:
    if not isinstance(identifier, str) or not re.fullmatch('[0-9a-f]{64}', identifier):
        raise ValueError('Invalid hook confirmation ID.')
    return directory / (identifier + '.' + kind + '.json')


def _read(path: Path) -> dict:
    value = json.loads(read_private(path, max_bytes=MAX_BYTES))
    if not isinstance(value, dict):
        raise ValueError('Invalid hook confirmation record.')
    return value


def _pending(path: Path) -> dict:
    value = _read(path)
    if set(value) != _FIELDS or not isinstance(value['entry'], dict):
        raise ValueError('Invalid hook confirmation record.')
    if not isinstance(value['expires_at'], (int, float)) or not isinstance(value['created_at'], (int, float)):
        raise ValueError('Invalid hook confirmation deadline.')
    if value['expires_at'] - value['created_at'] > 60 or value['expires_at'] <= value['created_at']:
        raise ValueError('Invalid hook confirmation deadline.')
    digest = hashlib.sha256(json.dumps(value['entry'], sort_keys=True, ensure_ascii=False, allow_nan=False).encode()).hexdigest()
    if not hmac.compare_digest(str(value['digest']), digest):
        raise ValueError('Hook confirmation does not match its configured action.')
    return value


def list_pending(home: Path) -> list[dict]:
    directory = _directory(home)
    output = []
    for path in sorted(directory.glob('*.pending.json'))[:MAX_PENDING * 2]:
        try:
            value = _pending(path)
            if value['expires_at'] <= time.time() or _path(directory, value['id'], 'decision').exists():
                continue
            output.append({key: value[key] for key in ('id', 'session_id', 'event', 'index', 'entry', 'created_at', 'expires_at')})
        except (OSError, ValueError, TypeError):
            continue
    return output[:MAX_PENDING]


def resolve(home: Path, identifier: str, approved: bool) -> dict:
    """Call only after dashboard owner authentication, Origin and CSRF checks."""
    if not isinstance(approved, bool):
        raise ValueError('Choose approve or reject explicitly.')
    directory = _directory(home)
    value = _pending(_path(directory, identifier, 'pending'))
    if value['id'] != identifier or value['expires_at'] <= time.time():
        raise ValueError('This hook confirmation has expired.')
    decision = {'id': identifier, 'nonce': value['nonce'], 'digest': value['digest'],
                'approved': approved, 'decided_at': time.time()}
    try:
        create_private(_path(directory, identifier, 'decision'), json.dumps(decision, allow_nan=False).encode(), max_bytes=MAX_BYTES)
    except FileExistsError:
        raise ValueError('This hook confirmation was already answered.') from None
    return {'resolved': True, 'approved': approved}


async def request_confirmation(home: Path, session_id: str, event: str, index: int,
                               trusted_entry: dict, *, timeout: float = 60) -> bool:
    """Host-only: trusted_entry must come from the host's resolved agent spec."""
    if not isinstance(session_id, str) or str(uuid.UUID(session_id)) != session_id:
        raise ValueError('Hook confirmation requires a canonical session ID.')
    if not isinstance(event, str) or not re.fullmatch('[A-Za-z]{1,32}', event) or isinstance(index, bool) or not isinstance(index, int) or not 0 <= index < 128:
        raise ValueError('Invalid configured hook identity.')
    if not isinstance(trusted_entry, dict) or trusted_entry.get('confirm') is not True:
        raise ValueError('Only an exact confirmation-required hook can request consent.')
    encoded = json.dumps(trusted_entry, sort_keys=True, ensure_ascii=False, allow_nan=False).encode()
    if len(encoded) > 24576:
        raise ValueError('Configured hook exceeds its confirmation limit.')
    duration = min(60.0, max(0.01, float(timeout)))
    directory = _directory(home)
    if len(list(directory.glob('*.pending.json'))) >= MAX_PENDING:
        raise ValueError('Too many pending hook confirmations.')
    identifier, nonce = secrets.token_hex(32), secrets.token_hex(32)
    digest = hashlib.sha256(encoded).hexdigest()
    created = time.time()
    pending = {'id': identifier, 'nonce': nonce, 'digest': digest, 'session_id': session_id,
               'event': event, 'index': index, 'entry': trusted_entry,
               'created_at': created, 'expires_at': created + duration}
    pending_path, decision_path = _path(directory, identifier, 'pending'), _path(directory, identifier, 'decision')
    create_private(pending_path, json.dumps(pending, ensure_ascii=False, allow_nan=False).encode(), max_bytes=MAX_BYTES)
    loop = asyncio.get_running_loop()
    deadline = loop.time() + duration
    try:
        while loop.time() < deadline:
            try:
                decision = _read(decision_path)
                valid = (set(decision) == {'id', 'nonce', 'digest', 'approved', 'decided_at'}
                         and decision['id'] == identifier
                         and isinstance(decision['nonce'], str) and hmac.compare_digest(decision['nonce'], nonce)
                         and isinstance(decision['digest'], str) and hmac.compare_digest(decision['digest'], digest)
                         and isinstance(decision['approved'], bool)
                         and isinstance(decision['decided_at'], (int, float))
                         and created <= decision['decided_at'] <= pending['expires_at'])
                if valid:
                    return decision['approved']
            except (OSError, ValueError, TypeError, KeyError):
                pass  # Missing/partial/forged decisions never authorize execution.
            await asyncio.sleep(min(0.1, max(0, deadline - loop.time())))
        return False
    finally:
        for path in (pending_path, decision_path):
            try:
                with _locked_parents(path):
                    path.unlink(missing_ok=True)
            except OSError:
                pass  # A concurrent owner read may briefly deny deletion on Windows.


def _configured_hook(params: dict, state: dict):
    from .policy import Policy, spec_from_dict
    if state.get('session_id') != params.get('sessionId'):
        raise ValueError('Hook request belongs to a different host session.')
    spec = spec_from_dict(state['agent'], name=state['agent_name'], cwd=state['cwd'])
    policy = Policy(spec, state['cwd'], read_only=state['read_only'])
    event, index = params.get('event'), params.get('index')
    entries = policy.hooks.get(event) if isinstance(event, str) else None
    if not isinstance(entries, list) or isinstance(index, bool) or not isinstance(index, int) or not 0 <= index < len(entries):
        raise ValueError('The host has no matching configured hook.')
    return policy, entries[index]


def _entry_digest(entry: dict) -> str:
    return hashlib.sha256(json.dumps(entry, sort_keys=True, ensure_ascii=False, allow_nan=False).encode()).hexdigest()


async def confirm_configured_hook(params: dict, *, state: dict, home: Path) -> dict:
    if not isinstance(params, dict) or set(params) != {'sessionId', 'event', 'index'}:
        raise ValueError('Confirmation accepts only a registered session and configured hook index.')
    policy, entry = _configured_hook(params, state)
    if entry.get('confirm') is not True:
        raise ValueError('The host has no matching confirmation-required configured hook.')
    generation = state.get('broker_generation', 0)
    digest = _entry_digest(entry)
    granted = await request_confirmation(home, params['sessionId'], params['event'], params['index'], entry)
    if state.get('broker_generation', 0) != generation:
        raise asyncio.CancelledError('Hook confirmation belongs to a cancelled host turn.')
    if granted and entry.get('type') != 'agent':
        state.setdefault('_hook_command_permits', {})[(params['event'], params['index'])] = (digest, generation)
    return {'granted': granted, 'user_confirmed': granted}


async def run_configured_command(params: dict, *, state: dict) -> dict:
    if not isinstance(params, dict) or set(params) != {'sessionId', 'event', 'index', 'tool', 'arguments', 'result'}:
        raise ValueError('Selected hooks accept configured indices and context, never caller commands.')
    policy, entry = _configured_hook(params, state)
    if entry.get('type') == 'agent' or not isinstance(entry.get('command'), str):
        raise ValueError('The selected hook is not a configured command.')
    tool, arguments, result = params['tool'], params['arguments'], params['result']
    if not isinstance(tool, str) or len(tool) > 256 or not isinstance(arguments, dict) or not isinstance(result, str):
        raise ValueError('Invalid configured hook context.')
    if len(json.dumps(arguments, allow_nan=False).encode()) > 262144 or len(result.encode()) > 262144:
        raise ValueError('Configured hook context exceeds its bound.')
    if entry.get('confirm'):
        permit = state.get('_hook_command_permits', {}).pop((params['event'], params['index']), None)
        expected = (_entry_digest(entry), state.get('broker_generation', 0))
        if permit != expected:
            raise ValueError('The configured command needs a fresh explicit owner confirmation.')
    if params['event'] in {'preToolUse', 'preTaskExec'} and tool:
        policy.check(tool, arguments)
    clean = {key: value for key, value in entry.items() if key in {'command', 'matcher', 'timeout_ms'}}
    await policy.run_hook(params['event'], tool, arguments, result=result, entries=[clean])
    return {'ok': True}
