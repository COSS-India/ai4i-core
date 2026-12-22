"""Checks a tool's output against its output schema.

The value checked is the output parsed as JSON, or the text itself when it
isn't JSON, so a ``{"type": "string"}`` schema fits plain-text tools. The
check runs on the whole output, before it is cut to max_output_bytes.
"""

import json
from typing import Any, Optional

from jsonschema import Draft202012Validator
from jsonschema.exceptions import SchemaError
from referencing import Registry
from referencing.exceptions import Unresolvable

_MAX_ERRORS = 5


def _value(text: str) -> Any:
    try:
        return json.loads(text)
    except ValueError:
        return text


def output_errors(schema: Optional[dict], text: str) -> list[str]:
    """Where ``text`` breaks ``schema``; empty when it matches or there is no schema."""
    if schema is None:
        return []
    try:
        Draft202012Validator.check_schema(schema)
    except SchemaError:
        return ["The tool's output schema is invalid."]
    # Empty registry: jsonschema would otherwise fetch remote $refs itself, bypassing egress policy.
    validator = Draft202012Validator(schema, registry=Registry())
    try:
        errors = sorted(validator.iter_errors(_value(text)), key=lambda e: list(e.absolute_path))
    except Unresolvable:
        return ["The tool's output schema has an unresolvable $ref."]
    out = []
    for error in errors[:_MAX_ERRORS]:
        location = "/".join(str(p) for p in error.absolute_path)
        out.append(f"{location}: {error.message}" if location else error.message)
    return out
