"""Where uploaded scripts live. POC: one .py file per tool id in a directory.

Two stores, one per agent flavour, so a tool uploaded for the LangChain agent
does not show up in the OpenAI agent and vice versa:
  * langchain_store -> DYNAMIC_TOOLS_DIR         (tools/dynamic/manager.py)
  * openai_store    -> OPENAI_DYNAMIC_TOOLS_DIR  (tools/dynamic/openai_tools.py)

TODO(design): Postgres table (id, source, version, owner, enabled, created_at)
so every replica sees the same tools, plus an audit trail of who uploaded what.
"""
import re
from pathlib import Path

from app.core.config import settings

TOOL_ID = re.compile(r"^[a-z][a-z0-9_]{1,40}$")


class Store:
    def __init__(self, setting: str) -> None:
        self._setting = setting  # name of the settings field holding the directory, read on each use

    def _dir(self) -> Path:
        d = Path(getattr(settings, self._setting)).resolve()
        d.mkdir(parents=True, exist_ok=True)
        return d

    def path_for(self, tool_id: str) -> Path:
        if not TOOL_ID.match(tool_id):
            raise ValueError("tool id must match ^[a-z][a-z0-9_]{1,40}$")
        return self._dir() / f"{tool_id}.py"

    def save(self, tool_id: str, source: str) -> Path:
        p = self.path_for(tool_id)
        p.write_text(source)
        return p

    def delete(self, tool_id: str) -> bool:
        p = self.path_for(tool_id)
        if p.exists():
            p.unlink()
            return True
        return False

    def all_ids(self) -> list[str]:
        return sorted(p.stem for p in self._dir().glob("*.py") if TOOL_ID.match(p.stem))


langchain_store = Store("dynamic_tools_dir")
openai_store = Store("openai_dynamic_tools_dir")
