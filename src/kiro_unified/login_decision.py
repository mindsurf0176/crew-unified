"""Typed Codex decision arguments; literal strings never undergo JSON parsing."""
from __future__ import annotations

import math

MAX_DEPTH = 48
MAX_NODES = 20_000
_ERROR = "Invalid or oversized typed decision arguments."

CODEX_DECISION_SCHEMA = {
    "type": "object",
    "properties": {
        "text": {"type": "string"},
        "tool": {"type": ["string", "null"]},
        "arguments_tree": {"type": "array", "items": {"$ref": "#/$defs/entry"}},
    },
    "required": ["text", "tool", "arguments_tree"],
    "additionalProperties": False,
    "$defs": {
        "entry": {
            "type": "object",
            "properties": {"key": {"type": "string"}, "value": {"$ref": "#/$defs/jsonValue"}},
            "required": ["key", "value"],
            "additionalProperties": False,
        },
        "jsonValue": {"anyOf": [
            {"type": "string"}, {"type": "number"}, {"type": "boolean"}, {"type": "null"},
            {"type": "array", "items": {"$ref": "#/$defs/jsonValue"}},
            {
                "type": "object",
                "properties": {"entries": {"type": "array", "items": {"$ref": "#/$defs/entry"}}},
                "required": ["entries"],
                "additionalProperties": False,
            },
        ]},
    },
}


class _Budget:
    def __init__(self):
        self.remaining = MAX_NODES

    def visit(self, depth):
        self.remaining -= 1
        if depth > MAX_DEPTH or self.remaining < 0:
            raise ValueError(_ERROR)


def _scalar(value):
    if value is None or type(value) in (str, bool, int):
        return value
    if type(value) is float and math.isfinite(value):
        return value
    raise ValueError(_ERROR)


def _encode(value, budget, depth):
    budget.visit(depth)
    if type(value) is dict:
        return {"entries": _encode_entries(value, budget, depth)}
    if type(value) is list:
        return [_encode(item, budget, depth + 1) for item in value]
    return _scalar(value)


def _encode_entries(value, budget, depth):
    result = []
    for key, item in value.items():
        budget.visit(depth + 1)
        if type(key) is not str:
            raise ValueError(_ERROR)
        result.append({"key": key, "value": _encode(item, budget, depth + 1)})
    return result


def encode_arguments(value: dict) -> list[dict]:
    """Encode one actual JSON object; never repair or interpret string contents."""
    if type(value) is not dict:
        raise ValueError(_ERROR)
    budget = _Budget()
    budget.visit(0)
    return _encode_entries(value, budget, 0)


def _decode(value, budget, depth):
    budget.visit(depth)
    if type(value) is dict:
        if set(value) != {"entries"}:
            raise ValueError(_ERROR)
        return _decode_entries(value["entries"], budget, depth)
    if type(value) is list:
        return [_decode(item, budget, depth + 1) for item in value]
    return _scalar(value)


def _decode_entries(value, budget, depth):
    if type(value) is not list:
        raise ValueError(_ERROR)
    result = {}
    for entry in value:
        budget.visit(depth + 1)
        if type(entry) is not dict or set(entry) != {"key", "value"} or type(entry["key"]) is not str:
            raise ValueError(_ERROR)
        key = entry["key"]
        if key in result:
            raise ValueError(_ERROR)
        result[key] = _decode(entry["value"], budget, depth + 1)
    return result


def decode_arguments(value: list[dict]) -> dict:
    """Decode only the typed wire tree, with duplicate keys rejected at all depths."""
    budget = _Budget()
    budget.visit(0)
    return _decode_entries(value, budget, 0)

