"""Where uploaded scripts live. POC: one .py file per tool id in a directory.

TODO(design): Postgres table (id, source, version, owner, enabled, created_at)
so every replica sees the same tools, plus an audit trail of who uploaded what.
"""
import re
from pathlib import Path

from app.core.config import settings

TOOL_ID = re.compile(r"^[a-z][a-z0-9_]{1,40}$")


def _dir() -> Path:
    d = Path(settings.dynamic_tools_dir).resolve()
    d.mkdir(parents=True, exist_ok=True)
    return d


def path_for(tool_id: str) -> Path:
    if not TOOL_ID.match(tool_id):
        raise ValueError("tool id must match ^[a-z][a-z0-9_]{1,40}$")
    return _dir() / f"{tool_id}.py"


def save(tool_id: str, source: str) -> Path:
    p = path_for(tool_id)
    p.write_text(source)
    return p


def delete(tool_id: str) -> bool:
    p = path_for(tool_id)
    if p.exists():
        p.unlink()
        return True
    return False


def all_ids() -> list[str]:
    return sorted(p.stem for p in _dir().glob("*.py") if TOOL_ID.match(p.stem))
