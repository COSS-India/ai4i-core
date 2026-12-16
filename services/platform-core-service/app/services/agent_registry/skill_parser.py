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
blocks or inline code spans; an unclosed comment is rejected), and the description is folded to one line, because it is placed on a
single line of the agent's system prompt.
"""

import hashlib
import re
import unicodedata
from dataclasses import dataclass
from typing import Any, Dict, List, Union

import yaml

from app.core.exceptions import ValidationError
from app.models.agent_registry.skill import SKILL_DESCRIPTION_MAX_CHARS, SKILL_NAME_PATTERN

_NAME_RE = re.compile(SKILL_NAME_PATTERN)
_FRONT_MATTER = re.compile(r"\A---[ \t]*\n(.*?)\n---[ \t]*(?:\n|\Z)", re.DOTALL)
# An inline code span (a backtick run closed by a run of the same length) or a comment opener.
_SPAN_OR_COMMENT = re.compile(r"(?P<code>(?<!`)(?P<ticks>`+)(?!`).+?(?<!`)(?P=ticks)(?!`))|(?P<open><!--)")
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


def _scan_line(line: str) -> tuple:
    """The line without its comments, and whether it ends inside an unclosed one.
    Inline code spans are left as written, so a ``<!--`` inside one is text."""
    kept: List[str] = []
    pos = 0
    while True:
        found = _SPAN_OR_COMMENT.search(line, pos)
        if found is None:
            kept.append(line[pos:])
            return "".join(kept), False
        if found.group("open") is None:
            kept.append(line[pos : found.end()])
            pos = found.end()
            continue
        kept.append(line[pos : found.start()])
        end = line.find("-->", found.end())
        if end == -1:
            return "".join(kept), True
        pos = end + 3


def strip_html_comments(text: str, field: str = "content", *, fences: bool = True) -> str:
    """Remove ``<!-- ... -->``. A comment may span lines and fenced code blocks.
    Fenced code and inline code spans are kept as written, since a comment there
    is visible content (e.g. an HTML example). A comment that is never closed
    raises a 422 instead of hiding the rest of the text."""
    out: List[str] = []
    pending = ""  # text before a comment that is still open
    in_comment = False
    fence = None
    for line in text.split("\n"):
        if in_comment:
            end = line.find("-->")
            if end == -1:
                continue
            line = line[end + 3 :]
            cleaned, in_comment = _scan_line(line)
            pending += cleaned
            if not in_comment:
                out.append(pending)
                pending = ""
            continue
        if fence is not None:
            out.append(line)
            closed = _FENCE_CLOSE.match(line)
            if closed and closed.group(1)[0] == fence[0] and len(closed.group(1)) >= len(fence):
                fence = None
            continue
        opened = _FENCE_OPEN.match(line) if fences else None
        if opened:
            fence = opened.group(1)
            out.append(line)
            continue
        cleaned, in_comment = _scan_line(line)
        if in_comment:
            pending = cleaned
        else:
            out.append(cleaned)
    if in_comment:
        raise _fail(
            [
                _problem(
                    f"SKILL_{field.upper()}_INVALID",
                    f"The {field} has an HTML comment that is opened with <!-- but never closed with -->.",
                    field,
                )
            ]
        )
    return "\n".join(out)


_UNUSABLE_TEXT_MESSAGE = "Text must be valid UTF-8 and must not contain NUL characters."


def _unusable_text(text: str) -> bool:
    """NUL, or a character UTF-8 cannot encode (a lone surrogate from JSON or YAML escapes)."""
    if "\x00" in text:
        return True
    try:
        text.encode("utf-8")
    except UnicodeEncodeError:
        return True
    return False


def _has_visible_char(text: str) -> bool:
    """False for text of only whitespace, control or format characters (zero-width
    space and joiners, BOM), which str.split() does not remove."""
    return any(unicodedata.category(c)[0] not in ("C", "Z") for c in text)


def _fold(description: str) -> str:
    return " ".join(strip_html_comments(description, "description", fences=False).split())


def build_skill(name: Any, description: Any, content: Any, *, max_content_bytes: int) -> ParsedSkill:
    """Check the three fields, clean the description and body, and report
    every problem found at once (422)."""
    problems: List[Dict[str, str]] = []

    if name is not None and not isinstance(name, str):
        # YAML reads an unquoted 2024 or yes as a number or boolean.
        problems.append(
            _problem("SKILL_NAME_INVALID", 'name must be text. Put the value in quotes, e.g. name: "2024".', "name")
        )
        name = ""
    elif name is None or not name.strip():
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

    folded = ""
    if description is not None and not isinstance(description, str):
        problems.append(
            _problem(
                "SKILL_DESCRIPTION_INVALID",
                'description must be text. Put the value in quotes, e.g. description: "2024".',
                "description",
            )
        )
        description = ""
    elif isinstance(description, str) and _unusable_text(description):
        problems.append(_problem("SKILL_DESCRIPTION_INVALID", _UNUSABLE_TEXT_MESSAGE, "description"))
        description = ""
    elif isinstance(description, str):
        try:
            folded = _fold(description)
            if not _has_visible_char(folded):
                folded = ""
        except ValidationError as exc:
            problems.extend(exc.errors)
            description = ""
    if not folded:
        if not any(p["field"] == "description" for p in problems):
            problems.append(_problem("SKILL_DESCRIPTION_REQUIRED", "description is required.", "description"))
        description = ""
    else:
        description = folded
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
    elif _unusable_text(content):
        problems.append(_problem("SKILL_CONTENT_INVALID", _UNUSABLE_TEXT_MESSAGE, "content"))
        content = ""
    else:
        try:
            content = strip_html_comments(content.replace("\r\n", "\n").replace("\r", "\n")).strip()
        except ValidationError as exc:
            problems.extend(exc.errors)
            content = None
        if content is None:
            content = ""
        elif not content:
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
    except (yaml.YAMLError, ValueError, RecursionError):
        # ValueError: an impossible date (2026-02-30); RecursionError: deeply nested input.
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
