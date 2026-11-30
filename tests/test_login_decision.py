import json
import math

import pytest
from jsonschema import Draft202012Validator, ValidationError

from kiro_unified.login_decision import (
    CODEX_DECISION_SCHEMA, MAX_DEPTH, MAX_NODES, encode_arguments, decode_arguments,
)


def test_complex_arguments_survive_typed_wire_json_without_string_reinterpretation():
    value = {
        "command": 'python -c \'print("한글\\n", {"nested": "JSON"})\'\ncat <<\'EOF\'\n{"literal":true}\nEOF',
        "windows": r'C:\Users\sample\file.txt',
        "regex": r'\b(?:foo|bar)\d+\s+\w+$',
        "unicode": "한글 🌱 日本語 \n literal\\n",
        "nested": {"empty": {}, "list": [1, 0, -7, 1.25, True, False, None, "null", '{"x":1}', ["\\"]]},
        "entries": [{"key": "value", "value": {"entries": {"entries": []}}}],
        "": "empty key",
    }
    tree = encode_arguments(value)
    wire = json.loads(json.dumps({"text": "", "tool": "shell", "arguments_tree": tree}, ensure_ascii=True, allow_nan=False))
    Draft202012Validator(CODEX_DECISION_SCHEMA).validate(wire)
    result = decode_arguments(wire["arguments_tree"])
    assert result == value
    assert type(result["nested"]["list"][4]) is bool
    assert type(result["nested"]["list"][0]) is int


def test_literal_entries_objects_are_wrapped_at_every_object_level():
    value = {"entries": [{"entries": [1, {"entries": "literal"}]}]}
    assert decode_arguments(encode_arguments(value)) == value
    assert encode_arguments({"a": {"entries": []}}) == [
        {"key": "a", "value": {"entries": [{"key": "entries", "value": []}]}}]


@pytest.mark.parametrize("value", [None, [], "{}", 1, {7: "private-input"}, {"x": {None: 1}},
                                      {"x": float("nan")}, {"x": float("inf")}, {"x": float("-inf")}, {"x": (1, 2)}])
def test_encoder_refuses_non_json_or_non_object_arguments_without_leak(value):
    with pytest.raises(ValueError) as error:
        encode_arguments(value)
    assert str(error.value) == "Invalid or oversized typed decision arguments."


@pytest.mark.parametrize("tree", [
    None, {}, "[]", [{"key": "x"}], [{"key": "x", "value": 1, "extra": "private"}],
    [{"key": 1, "value": "private"}], [{"key": "x", "value": {"ordinary": 1}}],
    [{"key": "x", "value": {"entries": {}}}],
    [{"key": "x", "value": {"entries": [], "extra": "private"}}],
    [{"key": "x", "value": float("nan")}],
    [{"key": "x", "value": 1}, {"key": "x", "value": 2}],
    [{"key": "outer", "value": {"entries": [{"key": "x", "value": 1}, {"key": "x", "value": 2}]}}],
])
def test_decoder_refuses_malformed_shapes_and_duplicates_at_all_depths(tree):
    with pytest.raises(ValueError) as error:
        decode_arguments(tree)
    assert str(error.value) == "Invalid or oversized typed decision arguments."


def test_depth_and_node_budgets_cover_both_directions_and_cycles():
    deep = None
    for _ in range(MAX_DEPTH + 1):
        deep = [deep]
    with pytest.raises(ValueError):
        encode_arguments({"x": deep})
    with pytest.raises(ValueError):
        decode_arguments([{"key": "x", "value": deep}])
    with pytest.raises(ValueError):
        encode_arguments({"x": [None] * (MAX_NODES + 1)})
    with pytest.raises(ValueError):
        decode_arguments([{"key": "x", "value": [None] * (MAX_NODES + 1)}])
    cyclic = {}
    cyclic["self"] = cyclic
    with pytest.raises(ValueError):
        encode_arguments(cyclic)


def test_empty_and_boundary_sized_arguments_are_not_repaired_or_coerced():
    assert encode_arguments({}) == [] and decode_arguments([]) == {}
    value = {"numbers": [0, -0.0, 2 ** 80, True, None], "strings": ["", "true", "{}", "[]", "\\n"]}
    result = decode_arguments(encode_arguments(value))
    assert result == value and math.copysign(1, result["numbers"][1]) == -1


def test_schema_is_recursive_strict_and_accepts_only_typed_decision_objects():
    Draft202012Validator.check_schema(CODEX_DECISION_SCHEMA)
    validator = Draft202012Validator(CODEX_DECISION_SCHEMA)
    validator.validate({"text": "Done", "tool": None, "arguments_tree": []})
    validator.validate({"text": "", "tool": "read", "arguments_tree": encode_arguments({"deep": [{"x": [None, 7]}]})})
    for invalid in [
        {"text": "Done", "tool": None, "arguments_json": "{}"},
        {"text": "Done", "tool": None, "arguments_tree": [], "extra": 1},
        {"text": "Done", "tool": None, "arguments_tree": [{"key": "x", "value": {"x": 1}}]},
        {"text": "Done", "tool": None, "arguments_tree": [{"key": "x", "value": {"entries": [], "extra": 1}}]},
    ]:
        with pytest.raises(ValidationError):
            validator.validate(invalid)
    def strict_objects(schema):
        if isinstance(schema, dict):
            if schema.get("type") == "object":
                assert schema["additionalProperties"] is False
                assert set(schema["required"]) == set(schema["properties"])
            for child in schema.values():
                strict_objects(child)
        elif isinstance(schema, list):
            for child in schema:
                strict_objects(child)
    strict_objects(CODEX_DECISION_SCHEMA)

