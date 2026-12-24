"""JSON Schema validation of values against schemas institutions write.

A schema's ``pattern`` and ``patternProperties`` are its author's regular
expressions, and jsonschema runs them with ``re``, which backtracks: a pattern
such as ``^(a+)+$`` against a few dozen characters holds the event loop for
hours. Here every search jsonschema makes runs on the ``regex`` engine within
one budget per validation (SCHEMA_PATTERN_BUDGET_S); past it a search reports
no match, so ``pattern`` fails. ``uniqueItems`` compares canonical keys
instead of every pair of items.

The remote-``$ref`` rule holds too: validators get an empty registry, so
jsonschema never fetches a ``$ref`` itself (that would bypass egress policy).
"""

import contextvars
import json
import time
from typing import Any, Iterator, Optional

import jsonschema._keywords
import jsonschema._utils
import regex
from jsonschema import Draft202012Validator, validators
from jsonschema.exceptions import ValidationError
from referencing import Registry

from app.core.limits import SCHEMA_PATTERN_BUDGET_S

_deadline: contextvars.ContextVar[Optional[float]] = contextvars.ContextVar("schema_pattern_deadline", default=None)


class _BudgetedRe:
    """What jsonschema's keyword code calls as ``re``: it uses ``re.search`` only."""

    @staticmethod
    def search(pattern: str, string: str) -> Any:
        deadline = _deadline.get()
        remaining = SCHEMA_PATTERN_BUDGET_S if deadline is None else deadline - time.monotonic()
        if remaining <= 0:
            return None
        try:
            return regex.search(pattern, string, timeout=remaining)
        except TimeoutError:
            return None


jsonschema._keywords.re = _BudgetedRe
jsonschema._utils.re = _BudgetedRe


def _key(value: Any) -> str:
    """Equal JSON values (1 and 1.0, objects in any key order) get equal keys; true and 1 do not."""
    if isinstance(value, float) and value.is_integer():
        value = int(value)
    if isinstance(value, dict):
        return "{" + ",".join(sorted(json.dumps(k) + ":" + _key(v) for k, v in value.items())) + "}"
    if isinstance(value, list):
        return "[" + ",".join(_key(v) for v in value) + "]"
    return json.dumps(value)


def _unique_items(validator: Any, unique: bool, instance: Any, schema: dict) -> Iterator[ValidationError]:
    if unique and validator.is_type(instance, "array"):
        keys = [_key(item) for item in instance]
        if len(set(keys)) != len(keys):
            yield ValidationError("The array has non-unique elements")


_Validator = validators.extend(Draft202012Validator, {"uniqueItems": _unique_items})


def external_ref(node: Any) -> Optional[str]:
    """The first ``$ref`` or ``$dynamicRef`` in ``node`` that points outside the schema, if any."""
    if isinstance(node, list):
        return next((ref for item in node if (ref := external_ref(item))), None)
    if isinstance(node, dict):
        for key in ("$ref", "$dynamicRef"):
            ref = node.get(key)
            if isinstance(ref, str) and not ref.startswith("#"):
                return ref
        return next((ref for value in node.values() if (ref := external_ref(value))), None)
    return None


def schema_errors(schema: dict, instance: Any) -> list[ValidationError]:
    """Every way ``instance`` breaks ``schema`` (already checked with ``check_schema``).
    Raises ``referencing.exceptions.Unresolvable`` for a ``$ref`` it can't resolve."""
    token = _deadline.set(time.monotonic() + SCHEMA_PATTERN_BUDGET_S)
    try:
        return list(_Validator(schema, registry=Registry()).iter_errors(instance))
    finally:
        _deadline.reset(token)
