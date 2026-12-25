"""JSON Schema validation of values against schemas institutions write.

A schema is its author's code: ``pattern`` and ``patternProperties`` are their
regular expressions, which jsonschema runs with backtracking ``re``, and
``allOf``/``$ref`` can fan out exponentially. Every validation here has one
time budget (SCHEMA_VALIDATION_BUDGET_S), checked on every keyword and passed
to every regex search, which runs on the ``regex`` engine. A check that can't
finish (over budget, a pattern the engine can't run, nesting too deep) fails
the value with one error. ``uniqueItems`` compares canonical keys instead of
every pair of items.

The remote-``$ref`` rule holds too: validators get an empty registry, so
jsonschema never fetches a ``$ref`` itself (that would bypass egress policy).
"""

import contextvars
import json
import time
from typing import Any, Callable, Iterator, Optional

import jsonschema._keywords
import jsonschema._utils
import regex
from jsonschema import Draft202012Validator, validators
from jsonschema.exceptions import ValidationError
from referencing import Registry

from app.core.limits import SCHEMA_ERROR_MAX_CHARS, SCHEMA_MAX_DEPTH, SCHEMA_VALIDATION_BUDGET_S

_deadline: contextvars.ContextVar[Optional[float]] = contextvars.ContextVar("schema_deadline", default=None)


class SchemaCheckAborted(Exception):
    """The value could not be checked against the schema."""


def _remaining() -> float:
    deadline = _deadline.get()
    return SCHEMA_VALIDATION_BUDGET_S if deadline is None else deadline - time.monotonic()


def _over_budget() -> SchemaCheckAborted:
    return SchemaCheckAborted(f"the check took longer than {SCHEMA_VALIDATION_BUDGET_S:g} s")


class _BudgetedRe:
    """What jsonschema's keyword code calls as ``re``: it uses ``re.search`` only."""

    @staticmethod
    def search(pattern: str, string: str) -> Any:
        remaining = _remaining()
        if remaining <= 0:
            raise _over_budget()
        try:
            return regex.search(pattern, string, timeout=remaining)
        except TimeoutError:
            raise _over_budget() from None
        except regex.error as exc:
            raise SchemaCheckAborted(f"the pattern {pattern!r} can't be used ({exc})") from None


jsonschema._keywords.re = _BudgetedRe
jsonschema._utils.re = _BudgetedRe


def _budgeted(check: Callable) -> Callable:
    def keyword(validator: Any, value: Any, instance: Any, schema: dict) -> Iterator[ValidationError]:
        if _remaining() <= 0:
            raise _over_budget()
        yield from check(validator, value, instance, schema) or ()

    return keyword


def _key(value: Any) -> str:
    """Equal JSON values (1 and 1.0, objects in any key order) get equal keys; true and 1 do not."""
    if isinstance(value, float):
        if value != value:  # NaN equals nothing, itself included
            return f"NaN#{id(value)}"
        if value.is_integer():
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


_KEYWORDS = {**Draft202012Validator.VALIDATORS, "uniqueItems": _unique_items}
_Validator = validators.extend(Draft202012Validator, {name: _budgeted(check) for name, check in _KEYWORDS.items()})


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


def _depth(value: Any) -> int:
    """Nesting depth of JSON ``value``, without recursion."""
    deepest, stack = 0, [(value, 1)]
    while stack:
        node, depth = stack.pop()
        if isinstance(node, (dict, list)):
            deepest = max(deepest, depth)
            stack.extend((child, depth + 1) for child in (node.values() if isinstance(node, dict) else node))
    return deepest


def describe(error: ValidationError) -> str:
    """Where the value breaks the schema and how, cut to SCHEMA_ERROR_MAX_CHARS."""
    location = "/".join(str(p) for p in error.absolute_path)
    text = f"{location}: {error.message}" if location else error.message
    return text if len(text) <= SCHEMA_ERROR_MAX_CHARS else text[: SCHEMA_ERROR_MAX_CHARS - 1] + "…"


def schema_errors(schema: dict, instance: Any) -> list[ValidationError]:
    """Every way ``instance`` breaks ``schema`` (already checked with ``check_schema``);
    one error when the check can't finish. Raises ``referencing.exceptions.Unresolvable``
    for a ``$ref`` it can't resolve."""
    # Checked first: deeper nesting makes the validator's Rust dependencies panic, not raise.
    if _depth(schema) > SCHEMA_MAX_DEPTH or _depth(instance) > SCHEMA_MAX_DEPTH:
        too_deep = f"it is nested more than {SCHEMA_MAX_DEPTH} levels deep"
        return [ValidationError(f"The value could not be checked against the schema: {too_deep}.")]
    token = _deadline.set(time.monotonic() + SCHEMA_VALIDATION_BUDGET_S)
    try:
        return list(_Validator(schema, registry=Registry()).iter_errors(instance))
    except SchemaCheckAborted as exc:
        return [ValidationError(f"The value could not be checked against the schema: {exc}.")]
    except RecursionError:
        return [ValidationError("The value could not be checked against the schema: it is nested too deeply.")]
    finally:
        _deadline.reset(token)
