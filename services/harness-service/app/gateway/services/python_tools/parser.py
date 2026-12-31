"""Read a custom Python tool script's definitions WITHOUT running it.

The script follows Open WebUI's tool contract
(https://docs.openwebui.com/reference/plugins/tools/)::

    class Tools:
        def get_rate(self, currency: str, amount: float = 1.0) -> str:
            \"\"\"Convert an amount to INR.

            :param currency: ISO 4217 code, e.g. USD.
            :param amount: How much to convert.
            \"\"\"
            ...

Every public method of ``class Tools`` (sync or async) is one tool, named after
the method. Its description is the docstring up to the first ``:param``; each
``:param name:`` line describes that argument. The input schema comes from the
type hints and defaults; an argument without a hint is a string, as in Open
WebUI. Everything is read from the AST, so this step runs no code.

The script runs in Monty (app/python_runner/sandbox.py), which has a subset of the standard
library and no installed packages: imports are checked against
``MONTY_MODULES`` here so the author gets a clear message. A method that calls
the network uses ``await http_request(...)``, so it must be ``async def``.
"""

import ast
import re
from dataclasses import dataclass, field
from typing import Any, Iterable, Optional

# Tool names end up as exposed tool names (^[a-zA-Z0-9_-]{1,64}$).
METHOD_NAME_PATTERN = r"^[A-Za-z][A-Za-z0-9_]{0,63}$"
_METHOD_NAME = re.compile(METHOD_NAME_PATTERN)
_JSON_TYPES = {
    "str": "string",
    "int": "integer",
    "float": "number",
    "bool": "boolean",
    "list": "array",
    "List": "array",
    "tuple": "array",
    "Tuple": "array",
    "set": "array",
    "Set": "array",
    "Sequence": "array",
    "dict": "object",
    "Dict": "object",
    "Mapping": "object",
}
_ARRAY = {"list", "List", "tuple", "Tuple", "set", "Set", "Sequence"}
_FIELD = re.compile(r"^:(param|parameter|arg|argument|type|return|returns|rtype|raises?)\b")
_PARAM = re.compile(r"^:(?:param|parameter|arg|argument)\s+(?:\S+\s+)?(\w+):\s*(.*)$")


class ScriptError(ValueError):
    """The script is not a valid custom Python tool; the message says why."""


@dataclass
class MethodSpec:
    method: str
    description: str
    parameters: dict[str, Any] = field(default_factory=dict)


def _type_name(node: ast.expr) -> Optional[str]:
    if isinstance(node, ast.Name):
        return node.id
    if isinstance(node, ast.Attribute):  # typing.List, t.Optional ...
        return node.attr
    return None


def _is_none(node: ast.expr) -> bool:
    return (isinstance(node, ast.Constant) and node.value is None) or _type_name(node) == "None"


def _nullable(schema: dict[str, Any]) -> dict[str, Any]:
    """``schema`` that also accepts null (X | None, Optional[X])."""
    if not schema:
        return schema  # takes anything already
    if "enum" in schema:
        return {**schema, "enum": [*schema["enum"], None]}
    if isinstance(schema.get("type"), str) and set(schema) <= {"type", "items"}:
        return {**schema, "type": [schema["type"], "null"]}
    return {"anyOf": [schema, {"type": "null"}]}


def _union(members: list[ast.expr], *, optional: bool = False) -> dict[str, Any]:
    kept = [m for m in members if not _is_none(m)]
    optional = optional or len(kept) < len(members)
    schemas = [json_schema(m) for m in kept]
    if not schemas or any(not s for s in schemas):  # one member takes anything: so does the union
        return {}
    union = schemas[0] if len(schemas) == 1 else {"anyOf": schemas}
    return _nullable(union) if optional else union


def _subscript(node: ast.Subscript) -> dict[str, Any]:
    outer = _type_name(node.value)
    args = list(node.slice.elts) if isinstance(node.slice, ast.Tuple) else [node.slice]
    if outer in _ARRAY:
        # list[X], tuple[X, ...]: items of X. A fixed tuple[X, Y]: items of any type.
        homogeneous = len(args) == 1 or (
            len(args) == 2 and isinstance(args[1], ast.Constant) and args[1].value is Ellipsis
        )
        items = json_schema(args[0]) if homogeneous else {}
        return {"type": "array", "items": items} if items else {"type": "array"}
    if outer in ("dict", "Dict", "Mapping"):
        return {"type": "object"}
    if outer == "Optional":
        return _union(args, optional=True)
    if outer == "Union":
        return _union(args)
    if outer == "Literal":
        try:
            return {"enum": [ast.literal_eval(a) for a in args]}
        except ValueError:
            return {}
    if outer == "Annotated":
        return json_schema(args[0])
    return {}


def json_schema(node: Optional[ast.expr]) -> dict[str, Any]:
    """The JSON schema of a type hint; {} (anything) when it can't be read."""
    if node is None:
        return {"type": "string"}  # Open WebUI: an argument without a hint is a string
    if isinstance(node, ast.BinOp) and isinstance(node.op, ast.BitOr):  # X | None
        members: list[ast.expr] = []
        stack = [node]
        while stack:
            n = stack.pop()
            if isinstance(n, ast.BinOp) and isinstance(n.op, ast.BitOr):
                stack.extend([n.right, n.left])
            else:
                members.append(n)
        return _union(members)
    if isinstance(node, ast.Subscript):
        return _subscript(node)
    name = _type_name(node)
    if name in _JSON_TYPES:
        return {"type": _JSON_TYPES[name]}
    return {}


def split_docstring(doc: str) -> tuple[str, dict[str, str]]:
    """(description, {argument: description}) from a reST docstring."""
    description: list[str] = []
    params: dict[str, str] = {}
    current: Optional[str] = None
    in_fields = False
    for raw in doc.splitlines():
        line = raw.strip()
        if _FIELD.match(line):
            in_fields = True
            match = _PARAM.match(line)
            current = match.group(1) if match else None
            if current:
                params[current] = match.group(2).strip()
        elif in_fields:
            if current and line:  # a continuation line of the :param above
                params[current] = f"{params[current]} {line}".strip()
        else:
            description.append(raw.rstrip())
    return "\n".join(description).strip(), params


def _imports(tree: ast.Module) -> Iterable[tuple[str, int]]:
    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            for alias in node.names:
                yield alias.name, node.lineno
        elif isinstance(node, ast.ImportFrom):
            if node.level:
                yield "." * node.level + (node.module or ""), node.lineno
            else:
                yield node.module or "", node.lineno


# Modules a script can import in Monty (pydantic-monty 1.6). ``os`` is there but
# restricted: no environment, no files outside the sandbox, no processes.
MONTY_MODULES = frozenset(
    {
        "asyncio", "base64", "binascii", "bisect", "collections", "copy", "csv", "dataclasses",
        "datetime", "decimal", "fnmatch", "functools", "hashlib", "itertools", "json", "math", "os",
        "pathlib", "posixpath", "random", "re", "sys", "time", "tomllib", "typing",
        "unicodedata",
    }
)  # fmt: skip


_HTTP_PACKAGES = frozenset({"httpx", "requests", "aiohttp", "urllib", "urllib3", "http"})


def check_imports(tree: ast.Module) -> None:
    for module, line in _imports(tree):
        if module.startswith("."):
            raise ScriptError(f"line {line}: relative imports are not supported")
        top = module.split(".")[0]
        if top not in MONTY_MODULES:
            hint = " For HTTP calls use `await http_request(...)`." if top in _HTTP_PACKAGES else ""
            raise ScriptError(
                f"line {line}: module '{top}' is not available in the tool sandbox.{hint}"
                f" Available: {', '.join(sorted(MONTY_MODULES))}"
            )


def _calls_http_request(fn: ast.FunctionDef | ast.AsyncFunctionDef) -> bool:
    return any(isinstance(n, ast.Name) and n.id == "http_request" for n in ast.walk(fn))


def _method_spec(fn: ast.FunctionDef | ast.AsyncFunctionDef) -> MethodSpec:
    if not _METHOD_NAME.match(fn.name):
        raise ScriptError(f"{fn.name}: a tool name must be at most 64 letters, digits or underscores")
    doc = ast.get_docstring(fn)
    if not doc:
        raise ScriptError(f"{fn.name}: a docstring is required, the model uses it to choose the tool")
    description, param_docs = split_docstring(doc)
    if not description:
        raise ScriptError(f"{fn.name}: the docstring needs a description before its :param lines")

    if isinstance(fn, ast.FunctionDef) and _calls_http_request(fn):
        raise ScriptError(f"{fn.name}: a method that calls http_request must be `async def` and `await` it")

    a = fn.args
    if a.posonlyargs:
        raise ScriptError(f"{fn.name}: positional-only arguments are not supported")
    if not a.args or a.args[0].arg != "self":
        raise ScriptError(f"{fn.name}: a tool must be an instance method (first argument self)")
    positional = a.args[1:]
    defaults: list[Optional[ast.expr]] = [None] * (len(positional) - len(a.defaults)) + list(a.defaults)
    pairs = list(zip(positional, defaults)) + list(zip(a.kwonlyargs, a.kw_defaults))

    props: dict[str, Any] = {}
    required: list[str] = []
    for arg, default in pairs:
        if arg.arg.startswith("__"):
            # Open WebUI injects __user__, __event_emitter__ ...; nothing is injected here.
            if default is None:
                raise ScriptError(
                    f"{fn.name}: argument '{arg.arg}' is injected by Open WebUI and not supported here; "
                    "remove it or give it a default"
                )
            continue
        schema = json_schema(arg.annotation)
        if arg.arg in param_docs and param_docs[arg.arg]:
            schema["description"] = param_docs[arg.arg]
        if default is None:
            required.append(arg.arg)
        else:
            try:
                value = ast.literal_eval(default)
            except ValueError:
                value = ...  # not a literal: optional, with no default shown
            if value is not ... and value is not None:
                schema["default"] = value
        props[arg.arg] = schema
    parameters: dict[str, Any] = {"type": "object", "properties": props}
    if required:
        parameters["required"] = required
    return MethodSpec(fn.name, description, parameters)


def parse_tools(source: str) -> list[MethodSpec]:
    """The script's tools. Raises ScriptError."""
    try:
        tree = ast.parse(source)
    except SyntaxError as exc:
        raise ScriptError(f"syntax error on line {exc.lineno}: {exc.msg}") from exc
    except RecursionError as exc:
        raise ScriptError("the script is nested too deeply to read") from exc
    check_imports(tree)

    cls = next((n for n in tree.body if isinstance(n, ast.ClassDef) and n.name == "Tools"), None)
    if cls is None:
        raise ScriptError("the script must define `class Tools:` at the top level")

    specs = [
        _method_spec(fn)
        for fn in cls.body
        if isinstance(fn, (ast.FunctionDef, ast.AsyncFunctionDef)) and not fn.name.startswith("_")
    ]
    if not specs:
        raise ScriptError("class Tools has no public methods; each public method is a tool")
    return specs
