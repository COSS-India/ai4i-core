"""Content hashes that pin registry definitions.

Both are SHA-256 over canonical JSON: ``json.dumps(obj, sort_keys=True,
separators=(",", ":"))``.
"""

import hashlib
import json
from typing import Any, Dict, Iterable, Mapping, Optional

DEFINITION_FIELDS = ("upstream_name", "description", "input_schema", "output_schema", "http_binding", "side_effect")


def canonical_json(obj: Any) -> str:
    return json.dumps(obj, sort_keys=True, separators=(",", ":"))


def _sha256(obj: Any) -> str:
    return hashlib.sha256(canonical_json(obj).encode("utf-8")).hexdigest()


def definition_hash(definition: Mapping[str, Any]) -> str:
    """tool_versions.definition_hash: the upstream-visible definition plus
    side_effect, so a read tool turning into a write tool counts as drift.
    Limits are not part of it."""
    return _sha256({field: definition.get(field) for field in DEFINITION_FIELDS})


def binding_row(
    exposed_name: str,
    tool_version_id: Any,
    approval_mode: Optional[str],
    arg_constraints: Optional[Dict[str, Any]],
) -> Dict[str, Any]:
    return {
        "exposed_name": exposed_name,
        "tool_version_id": str(tool_version_id),
        "approval_mode": approval_mode,
        "arg_constraints": arg_constraints,
    }


def skill_binding_row(name: str, skill_version_id: Any, content_hash: str) -> Dict[str, Any]:
    return {"name": name, "skill_version_id": str(skill_version_id), "content_hash": content_hash}


def spec_hash(
    spec: Mapping[str, Any],
    model_service_id: str,
    bindings: Iterable[Mapping[str, Any]],
    skills: Iterable[Mapping[str, Any]] = (),
) -> str:
    """agent_versions.spec_hash: the spec, the model service, the tool binding
    rows sorted by exposed_name (see ``binding_row``) and the skill binding
    rows sorted by name (see ``skill_binding_row``). ``skills`` is part of the
    hash only when the version has skills, so an agent without skills keeps
    the hash it always had."""
    payload: Dict[str, Any] = {
        "spec": spec,
        "model_service_id": model_service_id,
        "bindings": sorted(bindings, key=lambda b: b["exposed_name"]),
    }
    skill_rows = sorted(skills, key=lambda s: s["name"])
    if skill_rows:
        payload["skills"] = skill_rows
    return _sha256(payload)
