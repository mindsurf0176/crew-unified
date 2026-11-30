# Windows

Crew Unified supports Windows 10/11 x64 with Python 3.12 or newer. The local dashboard,
CLI/API connection profiles, diagnostics, credential storage and standalone ACP
transport run natively. Use a local NTFS directory owned by your Windows account;
reparse-point/junction paths are refused for private storage.

## Install and open the dashboard

Install Python 3.12+, Git for Windows and the official provider CLIs you use.
In PowerShell, from a source checkout:

```powershell
py -3.12 -m venv .venv
.\.venv\Scripts\python.exe -m pip install .
.\.venv\Scripts\crew-unified.exe dashboard
```

No PowerShell execution-policy change or administrator session is needed. The
command opens a private startup file and then the same loopback dashboard used
on macOS. `--no-open` prints the local address and startup file path; open the
file yourself on the same machine. Select a different port with `--port 17841`.

The dashboard offers Codex, Claude and Gemini CLI/API connections. Official CLI
sign-in opens a separate terminal only after you select that action. Provider
access still depends on your own account, organization policy and exact CLI
contract. No automatic provider or API-billing fallback occurs.

Gemini CLI login uses a private scratch directory on the same volume as its
existing OAuth files. Set `KIRO_UNIFIED_SCRATCH` to a directory on that volume if
your temporary directory is elsewhere; cross-volume hard links are refused.

To point at a separate patched Crew source environment:

```powershell
$env:KIRO_UNIFIED_CREW_PYTHON = 'C:\dev\KiroCrew\.venv\Scripts\python.exe'
.\.venv\Scripts\crew-unified.exe dashboard
```

Profile storage and diagnostics work without patched Crew. Vault writes and
preview/apply require the detected Crew environment. Save/select never silently
changes a running Crew session.

## Runtime and full Crew integration

Provider subprocesses and MCP servers use Windows process-tree cleanup. npm CLI
entry points are resolved without passing model prompts through `cmd.exe`.
`execute_bash` keeps Bash semantics; install Git for Windows rather than assuming
that a Bash command is interchangeable with PowerShell. Set `CREW_UNIFIED_BASH`
to an absolute `bash.exe` path if auto-detection cannot find your Git installation. Restrictive settings
are never silently disabled to make a platform work.

**Upstream Kiro Crew v0.13.1 has no native Windows OS sandbox for this harness.**
Native dashboard and protocol support do not certify an isolated Crew desktop
session. The Unified host keeps its sandbox preflight and refuses an unsupported
isolation environment. For an isolated agent deployment on a Windows machine,
use WSL2 with a Linux Crew installation and a working upstream sandbox; keep Crew,
the Python environment, provider CLIs and credentials inside that same Linux
environment. Check upstream sandbox readiness before starting sessions. Do not
mix Windows and WSL credentials or point WSL at a Windows Python executable.

The runtime's read-only shell hook sandbox currently requires macOS. On other
platforms those hooks refuse to run; read-only file-tool policy remains enforced.
A Windows/WSL desktop installation and live provider sign-in need separate manual
acceptance. No signed Windows app or prebuilt Codex executable is distributed.

## Private data

Private files use a protected Windows DACL restricted to the current user, not Unix mode bits. Reparse points and hard-linked private files are
refused. Bootstrap credentials are not printed or placed in process arguments;
provider keys are not returned to browser responses or saved in browser storage.

Keep the private Crew home on an ACL-capable local filesystem. A permission or
path-validation error stops the write instead of creating broadly readable
credential/session data. Do not copy a private startup file to another user.

## Verification

GitHub Actions runs the same source tests and wheel/sdist checks on Windows,
Linux and macOS. Native Windows CI passes 273 tests with five POSIX-only cases excluded.
Windows-specific tests exercise native ACLs, process cleanup,
private storage and stdio without real accounts. This is separate from a GUI
walkthrough, provider entitlement and a fresh Crew desktop installation.

References: [Python Windows asyncio limitations](https://docs.python.org/3/library/asyncio-platforms.html#windows),
[Windows job objects](https://learn.microsoft.com/en-us/windows/win32/procthread/job-objects),
[Windows access control lists](https://learn.microsoft.com/en-us/windows/win32/secauthz/access-control-lists).

## Automated isolated WSL2 setup

From an installed Crew Unified package, `crew-unified setup --wsl Ubuntu --model
openai-api/your-model --install` performs the pinned integration inside an
existing WSL2 distribution. It verifies the kernel and then the actual Crew
sandbox preflight. Python 3.12+, Git, Node22.12/npm must be installed inside Linux.
Use `--wsl-root /home/you/crew-unified` for its dedicated root. Codex accepts
`--build-codex` or an explicit Linux `--wsl-codex-bin`; no Windows executable is
silently run as a Linux adapter. See [isolated setup and field-preserving removal](install.md).
