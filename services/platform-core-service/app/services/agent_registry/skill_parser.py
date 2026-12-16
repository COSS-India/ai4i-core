"""Reading and checking a skill: a Markdown file whose YAML front matter holds
``name`` and ``description``, followed by the instructions.

    ---
    name: invoice-summary
    description: Summarise an invoice into line items, totals and due date.
    ---
    # Instructions
    ...

The same checks apply to a JSON upload ({name, description, content}). HTML
comments are removed from the body and the description (not from fenced code
blocks), and the description is folded to one line, because it is placed on a
single line of the agent's system prompt.
"""

import hashlib
import re
from dataclasses import dataclass
from typing import Any, Dict, List, Union

import yaml

from app.core.exceptions import ValidationError
from app.models.agent_registry.skill import SKILL_DESCRIPTION_MAX_CHARS, SKILL_NAME_PATTERN

_NAME_RE = re.compile(SKILL_NAME_PATTERN)
_FRONT_MATTER = re.compile(r"\A---[ \t]*\n(.*?)\n---[ \t]*(?:\n|\Z)", re.DOTALL)
# An unterminated comment hides the rest of the text, so it is removed to the end.
_HTML_COMMENT = re.compile(r"<!--.*?(?:-->|\Z)", re.DOTALL)
_FENCE_OPEN = re.compile(r"^ {0,3}(`{3,}|~{3,})")
_FENCE_CLOSE = re.compile(r"^ {0,3}(`{3,}|~{3,})[ \t]*$")


@dataclass(frozen=True)
class ParsedSkill:
    name: str
    description: str
    content: str

    @property
    def content_hash(self) -> str:
        return content_hash(self.content)


def content_hash(content: str) -> str:
    return hashlib.sha256(content.encode("utf-8")).hexdigest()


def _problem(code: str, message: str, field: str) -> Dict[str, str]:
    return {"code": code, "message": message, "field": field}


def _fail(problems: List[Dict[str, str]]) -> ValidationError:
    return ValidationError(
        message=" ".join(p["message"] for p in problems), code=problems[0]["code"], errors=problems
    )


def strip_html_comments(text: str) -> str:
    """Remove ``<!-- ... -->`` outside fenced code blocks, where a comment is
    visible content (e.g. an HTML example)."""
    chunks: List[tuple] = [(False, [])]
    fence = None
    for line in text.split("\n"):
        if fence is None:
            opened = _FENCE_OPEN.match(line)
            if opened:
                fence = opened.group(1)
                chunks.append((True, [line]))
            else:
                chunks[-1][1].append(line)
            continue
        chunks[-1][1].append(line)
        closed = _FENCE_CLOSE.match(line)
        if closed and closed.group(1)[0] == fence[0] and len(closed.group(1)) >= len(fence):
            fence = None
            chunks.append((False, []))
    parts = []
    for is_code, lines in chunks:
        if not lines:
            continue
        body = "\n".join(lines)
        parts.append(body if is_code else _HTML_COMMENT.sub("", body))
    return "\n".join(parts)


def _fold(description: str) -> str:
    return " ".join(_HTML_COMMENT.sub("", description).split())


def build_skill(name: Any, description: Any, content: Any, *, max_content_bytes: int) -> ParsedSkill:
    """Check the three fields, clean the description and body, and report
    every problem found at once (422)."""
    problems: List[Dict[str, str]] = []

    if not isinstance(name, str) or not name.strip():
        problems.append(_problem("SKILL_NAME_REQUIRED", "name is required.", "name"))
        name = ""
    else:
        name = name.strip()
        if not _NAME_RE.fullmatch(name):
            problems.append(
                _problem(
                    "SKILL_NAME_INVALID",
                    "name must be 1-64 characters: lowercase letters, digits and hyphens.",
                    "name",
                )
            )

    if not isinstance(description, str) or not _fold(description):
        problems.append(_problem("SKILL_DESCRIPTION_REQUIRED", "description is required.", "description"))
        description = ""
    else:
        description = _fold(description)
        if len(description) > SKILL_DESCRIPTION_MAX_CHARS:
            problems.append(
                _problem(
                    "SKILL_DESCRIPTION_TOO_LONG",
                    f"description must be at most {SKILL_DESCRIPTION_MAX_CHARS} characters.",
                    "description",
                )
            )

    if not isinstance(content, str):
        problems.append(_problem("SKILL_CONTENT_REQUIRED", "The skill has no instructions.", "content"))
        content = ""
    elif "\x00" in content or "\x00" in description:
        problems.append(_problem("SKILL_CONTENT_INVALID", "Text must not contain NUL characters.", "content"))
        content = ""
    else:
        content = strip_html_comments(content.replace("\r\n", "\n").replace("\r", "\n")).strip()
        if not content:
            problems.append(_problem("SKILL_CONTENT_REQUIRED", "The skill has no instructions.", "content"))
        elif len(content.encode("utf-8")) > max_content_bytes:
            problems.append(
                _problem(
                    "SKILL_CONTENT_TOO_LARGE",
                    f"The instructions exceed {max_content_bytes} bytes.",
                    "content",
                )
            )

    if problems:
        raise _fail(problems)
    return ParsedSkill(name=name, description=description, content=content)


def parse_skill_markdown(raw: Union[bytes, str], *, max_content_bytes: int) -> ParsedSkill:
    """A skill file: front matter with ``name`` and ``description``, then the
    instructions."""
    if isinstance(raw, bytes):
        try:
            raw = raw.decode("utf-8")
        except UnicodeDecodeError:
            raise _fail([_problem("SKILL_FILE_INVALID", "The file must be UTF-8 text.", "file")])
    text = raw.lstrip("\ufeff").replace("\r\n", "\n").replace("\r", "\n")

    match = _FRONT_MATTER.match(text)
    if match is None:
        raise _fail(
            [
                _problem(
                    "SKILL_FRONT_MATTER_MISSING",
                    "The file must start with a front matter block (between two --- lines) "
                    "holding name and description.",
                    "front_matter",
                )
            ]
        )
    try:
        fields = yaml.safe_load(match.group(1))
    except yaml.YAMLError:
        raise _fail([_problem("SKILL_FRONT_MATTER_INVALID", "The front matter is not valid YAML.", "front_matter")])
    if not isinstance(fields, dict):
        raise _fail(
            [_problem("SKILL_FRONT_MATTER_INVALID", "The front matter must be key: value lines.", "front_matter")]
        )
    return build_skill(
        fields.get("name"),
        fields.get("description"),
        text[match.end():],
        max_content_bytes=max_content_bytes,
    )
