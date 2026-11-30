"""Registry file boundaries for explicit, read-only global MCP reuse."""
from __future__ import annotations
import os
from pathlib import Path


def registry_root(value: str | Path) -> Path:
    root = Path(value).expanduser()
    if not root.is_absolute() or root == Path(root.anchor) or (os.name == 'nt' and (root.drive.startswith('\\\\') or ':' in str(root)[2:])):
        raise ValueError('The selected MCP settings root must be an absolute local directory, not a filesystem/device root.')
    return root


def global_registry_source(private_source: Path) -> Path:
    """A reader choice only. The private agent/write-home is never changed."""
    value = os.environ.get('KIRO_UNIFIED_GLOBAL_KIRO_HOME')
    return registry_root(value) / 'settings/mcp.json' if value else private_source


def registry_masks(*, home: Path | None = None) -> tuple[Path, ...]:
    real_home = Path.home() if home is None else Path(home)
    roots = [real_home / '.kiro', registry_root(os.environ['KIRO_HOME']) if os.environ.get('KIRO_HOME') else real_home / '.kiro']
    if os.environ.get('KIRO_UNIFIED_GLOBAL_KIRO_HOME'):
        roots.append(registry_root(os.environ['KIRO_UNIFIED_GLOBAL_KIRO_HOME']))
    targets = set()
    for root in roots:
        path = root / 'settings/mcp.json'
        targets.add(path.absolute())
        targets.add(path.resolve())
    return tuple(sorted(targets))


def agent_spec_masks(*, home: Path | None = None) -> tuple[Path, ...]:
    """Host-produced specs may contain the same MCP secrets as the registry.

    Models receive the consumed agent definition through the host envelope;
    neither tools nor hooks need to read its private on-disk source. Include
    the crewmate directory and resolved links without reading file contents.
    """
    real_home = Path.home() if home is None else Path(home)
    roots = {real_home / '.kiro'}
    if os.environ.get('KIRO_HOME'):
        roots.add(registry_root(os.environ['KIRO_HOME']))
    if os.environ.get('KIRO_UNIFIED_GLOBAL_KIRO_HOME'):
        roots.add(registry_root(os.environ['KIRO_UNIFIED_GLOBAL_KIRO_HOME']))
    crew = os.environ.get('KIROCREW_HOME')
    roots.add((registry_root(crew) if crew else real_home / '.kiro/crew') / 'kiro')
    targets = set()
    for root in roots:
        for directory in (root / 'agents', root / 'mates/agents'):
            targets.update((directory.absolute(), directory.resolve()))
            # A host-owned spec may link to an external source. Protect that
            # target too: resolving only the containing directory misses it.
            try:
                entries = directory.iterdir() if directory.is_dir() else ()
                for index, path in enumerate(entries):
                    if index >= 4096:
                        raise ValueError('The private agent directory exceeds the protected spec limit.')
                    if path.is_symlink():
                        targets.add(path.resolve())
            except PermissionError:
                # Inside the runtime the OS mask already denies this directory;
                # the unsandboxed host collected link targets before spawning it.
                pass
    return tuple(sorted(targets))
