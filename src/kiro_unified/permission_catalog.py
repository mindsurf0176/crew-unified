"""Expand named policies only from a private catalog owned by the Crew host."""
from __future__ import annotations
import copy
import json
from pathlib import Path
import re

from .private_storage import read_private

CATALOG_NAME = 'unified-permission-policies.json'


def expand_policies(agent: dict, catalog: dict) -> dict:
    from .policy import PolicyError, _permissions
    permissions = agent.get('permissions', {})
    if not isinstance(permissions, dict):
        raise PolicyError('permissions must be an object')
    names = permissions.get('policies', [])
    if not isinstance(names, list) or len(names) > 32 or any(not isinstance(name, str) or not re.fullmatch(r'[A-Za-z0-9_.-]{1,100}', name) for name in names):
        raise PolicyError('Named permission policies must be a bounded list of catalog IDs')
    if not names:
        return copy.deepcopy(agent)
    if not isinstance(catalog, dict) or set(catalog) != {'schema', 'policies'} or catalog.get('schema') != 1 or not isinstance(catalog['policies'], dict) or len(catalog['policies']) > 128:
        raise PolicyError('The host permission catalog must have schema=1 and a bounded policies object')
    # Catalog entries are complete explicit rules, never backend-specific preset
    # names or recursive aliases whose restrictions the host cannot inspect.
    rules = []
    for name in names:
        if name not in catalog['policies']:
            raise PolicyError('Named permission policy is not defined in the private Crew host catalog: ' + name)
        block = catalog['policies'][name]
        if not isinstance(block, dict) or set(block) != {'rules'}:
            raise PolicyError('Catalog policies must contain explicit rules only')
        rules.extend(_permissions(block))
    authored = dict(permissions)
    authored['policies'] = []
    authored.setdefault('rules', [])
    rules.extend(_permissions(authored))
    merged = {'rules': rules, 'policies': []}
    _permissions(merged)
    projected = copy.deepcopy(agent)
    projected['permissions'] = merged
    return projected


def project_agent(agent: dict, home: Path) -> dict:
    permissions = agent.get('permissions')
    if not isinstance(permissions, dict) or not permissions.get('policies'):
        return copy.deepcopy(agent)
    path = Path(home) / 'auth-store-staging' / CATALOG_NAME
    try:
        catalog = json.loads(read_private(path, max_bytes=262144))
    except (OSError, ValueError):
        raise ValueError('Define named permissions in the owner-only Crew host catalog at auth-store-staging/' + CATALOG_NAME + '; backend preset IDs are never guessed.') from None
    return expand_policies(agent, catalog)
