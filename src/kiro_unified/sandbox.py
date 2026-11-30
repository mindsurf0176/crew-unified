"""Subprocess boundaries shared by tool execution and Kiro hooks."""
from __future__ import annotations

import os
import json
from pathlib import Path
import platform
import shutil


def tool_env() -> dict[str, str]:
    # Credentials belong to the inference broker, never to model-authored code.
    allowed = {'PATH', 'LANG', 'LC_ALL', 'LC_CTYPE', 'TZ', 'TERM', 'TMPDIR',
               'SystemRoot', 'SYSTEMROOT', 'WINDIR', 'COMSPEC', 'PATHEXT', 'TEMP', 'TMP',
               'USERPROFILE', 'APPDATA', 'LOCALAPPDATA', 'ProgramFiles', 'ProgramFiles(x86)',
               'CREW_UNIFIED_BASH', 'HOME', 'USER', 'LOGNAME', 'SHELL', 'SSL_CERT_FILE', 'SSL_CERT_DIR',
               'KIRO_HOME', 'KIROCREW_HOME'}
    return {key: value for key, value in os.environ.items() if key.upper() in {name.upper() for name in allowed}}


def read_only_argv(argv: list[str]) -> list[str]:
    if platform.system() == 'Darwin' and shutil.which('sandbox-exec'):
        crew_home = Path(os.environ.get('KIROCREW_HOME', str(Path.home() / '.kiro/crew'))).expanduser().resolve()
        audit = crew_home / 'audit.log'
        audit_rule = ''
        # Crew's managed audit sink records the read; it cannot change workspace data.
        if not audit.is_symlink():
            audit_rule = '(allow file-write* (literal ' + json.dumps(str(audit)) + '))'
        profile = '''(version 1)
        (deny default)
        (allow process-exec process-fork)
        (allow signal (target self))
        (allow file-read* sysctl-read)
        (allow file-write-data (literal "/dev/null"))
        (allow mach-lookup (global-name "com.apple.system.logger"))
        ''' + audit_rule
        return ['/usr/bin/sandbox-exec', '-p', profile, *argv]
    raise RuntimeError('Read-only hooks require an OS sandbox; none is available on this platform.')
