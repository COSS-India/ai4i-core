"""Read an uploaded script's tool definitions WITHOUT running it.

Same contract as Open WebUI tools:

    class Tools:
        def get_rate(self, currency: str, amount: float = 1.0) -> str:
            \"\"\"What the tool does. The LLM reads this to decide when to call it.\"\"\"
            ...

Every public method of `class Tools` (sync or async) becomes one tool. The
schema comes from the type hints and defaults, the description from the
docstring. The schema is read from the AST, so this step runs no code;
manager.py then loads the script in the service process to call it.
"""
import ast
from dataclasses import dataclass, field
from typing import Any

_JSON_TYPES = {"str": "string", "int": "integer", "float": "number", "bool": "boolean",
               "list": "array", "dict": "object"}


class ScriptError(ValueError):
    pass


@dataclass
class MethodSpec:
    method: str
    description: str
    parameters: dict[str, Any] = field(default_factory=dict)


def _json_type(node: ast.expr | None) -> dict[str, Any]:
    if node is None:
        return {}
    if isinstance(node, ast.Name) and node.id in _JSON_TYPES:
        return {"type": _JSON_TYPES[node.id]}
    if isinstance(node, ast.Subscript) and isinstance(node.value, ast.Name):
        outer = node.value.id
        if outer in ("list", "List"):
            return {"type": "array", "items": _json_type(node.slice)}
        if outer in ("dict", "Dict"):
            return {"type": "object"}
        if outer == "Optional":
            return _json_type(node.slice)
        if outer == "Literal":
            elts = node.slice.elts if isinstance(node.slice, ast.Tuple) else [node.slice]
            return {"enum": [ast.literal_eval(e) for e in elts]}
    return {}  # unknown annotation: let the model pass anything


def parse_tools(source: str) -> list[MethodSpec]:
    try:
        tree = ast.parse(source)
    except SyntaxError as exc:
        raise ScriptError(f"syntax error: {exc}") from exc

    cls = next((n for n in tree.body if isinstance(n, ast.ClassDef) and n.name == "Tools"), None)
    if cls is None:
        raise ScriptError("script must define `class Tools:`")

    specs = []
    for fn in cls.body:
        if not isinstance(fn, (ast.FunctionDef, ast.AsyncFunctionDef)) or fn.name.startswith("_"):
            continue
        doc = ast.get_docstring(fn)
        if not doc:
            raise ScriptError(f"{fn.name}: a docstring is required, the LLM uses it to choose the tool")

        args = fn.args.args[1:]  # drop self
        defaults = [None] * (len(args) - len(fn.args.defaults)) + list(fn.args.defaults)
        props, required = {}, []
        for arg, default in zip(args, defaults):
            if arg.arg.startswith("__"):  # Open WebUI-style injected args (__user__ ...) are not LLM inputs
                continue
            schema = _json_type(arg.annotation)
            if default is None:
                required.append(arg.arg)
            else:
                try:
                    schema["default"] = ast.literal_eval(default)
                except ValueError:
                    pass
            props[arg.arg] = schema
        specs.append(MethodSpec(fn.name, doc, {"type": "object", "properties": props, "required": required}))

    if not specs:
        raise ScriptError("class Tools has no public methods")
    return specs
