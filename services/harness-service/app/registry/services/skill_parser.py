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
from typing import Any, Dict, List, Optional, Tuple

import yaml

from ai4i_core.exceptions import ValidationError
from app.core.limits import SKILL_DESCRIPTION_MAX_CHARS
from app.registry.models.skill import SKILL_NAME_PATTERN

_NAME_RE = re.compile(SKILL_NAME_PATTERN)
_TICKS = re.compile(r"`+")
_TICKS_OR_COMMENT = re.compile(r"`+|<!--")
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


def _after_ticks(line: str, opening: re.Match[str]) -> int:
    """Where an inline code span ends: after the next backtick run of the same
    length as the opening one. With no such run, the opening run is plain text."""
    for run in _TICKS.finditer(line, opening.end()):
        if run.group() == opening.group():
            return run.end()
    return opening.end()


def _scan_line(line: str) -> Tuple[str, bool]:
    """The line without its comments, and whether it ends inside an unclosed one.
    Inline code spans are left as written, so a ``<!--`` inside one is text."""
    kept: List[str] = []
    pos = 0
    while found := _TICKS_OR_COMMENT.search(line, pos):
        if found.group() != "<!--":
            end = _after_ticks(line, found)
            kept.append(line[pos:end])
            pos = end
            continue
        kept.append(line[pos : found.start()])
        end = line.find("-->", found.end())
        if end == -1:
            return "".join(kept), True
        pos = end + 3
    kept.append(line[pos:])
    return "".join(kept), False


class _CommentStripper:
    """Line-by-line state of strip_html_comments."""

    def __init__(self, fences: bool) -> None:
        self.out: List[str] = []
        self.in_comment = False
        self._fences = fences
        self._fence: Optional[str] = None
        self._pending = ""  # text before a comment that is still open

    def feed(self, line: str) -> None:
        if self.in_comment:
            end = line.find("-->")
            if end != -1:
                self._text(line[end + 3 :])
        elif self._fence is not None:
            self.out.append(line)
            if self._closes_fence(line):
                self._fence = None
        elif not self._opens_fence(line):
            self._text(line)

    def _text(self, line: str) -> None:
        cleaned, self.in_comment = _scan_line(line)
        self._pending += cleaned
        if not self.in_comment:
            self.out.append(self._pending)
            self._pending = ""

    def _opens_fence(self, line: str) -> bool:
        opened = _FENCE_OPEN.match(line) if self._fences else None
        if opened is None:
            return False
        self._fence = opened.group(1)
        self.out.append(line)
        return True

    def _closes_fence(self, line: str) -> bool:
        closed = _FENCE_CLOSE.match(line)
        return bool(closed) and closed.group(1)[0] == self._fence[0] and len(closed.group(1)) >= len(self._fence)


def strip_html_comments(text: str, field: str = "content", *, fences: bool = True) -> str:
    """Remove ``<!-- ... -->``. A comment may span lines and fenced code blocks.
    Fenced code and inline code spans are kept as written, since a comment there
    is visible content (e.g. an HTML example). A comment that is never closed
    raises a 422 instead of hiding the rest of the text."""
    stripper = _CommentStripper(fences)
    for line in text.split("\n"):
        stripper.feed(line)
    if stripper.in_comment:
        raise _fail(
            [
                _problem(
                    f"SKILL_{field.upper()}_INVALID",
                    f"The {field} has an HTML comment that is opened with <!-- but never closed with -->.",
                    field,
                )
            ]
        )
    return "\n".join(stripper.out)


_NO_INSTRUCTIONS_MESSAGE = "The skill has no instructions."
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


# A checked field: its cleaned value, and the problems found in it.
_Checked = Tuple[str, List[Dict[str, str]]]


def _check_name(name: Any) -> _Checked:
    if name is not None and not isinstance(name, str):
        # YAML reads an unquoted 2024 or yes as a number or boolean.
        message = 'name must be text. Put the value in quotes, e.g. name: "2024".'
        return "", [_problem("SKILL_NAME_INVALID", message, "name")]
    name = (name or "").strip()
    if not name:
        return "", [_problem("SKILL_NAME_REQUIRED", "name is required.", "name")]
    if not _NAME_RE.fullmatch(name):
        message = "name must be 1-64 characters: lowercase letters, digits and hyphens."
        return name, [_problem("SKILL_NAME_INVALID", message, "name")]
    return name, []


def _check_description(description: Any) -> _Checked:
    if description is not None and not isinstance(description, str):
        message = 'description must be text. Put the value in quotes, e.g. description: "2024".'
        return "", [_problem("SKILL_DESCRIPTION_INVALID", message, "description")]
    description = description or ""
    if _unusable_text(description):
        return "", [_problem("SKILL_DESCRIPTION_INVALID", _UNUSABLE_TEXT_MESSAGE, "description")]
    try:
        folded = _fold(description)
    except ValidationError as exc:
        return "", exc.errors
    if not _has_visible_char(folded):
        return "", [_problem("SKILL_DESCRIPTION_REQUIRED", "description is required.", "description")]
    if len(folded) > SKILL_DESCRIPTION_MAX_CHARS:
        message = f"description must be at most {SKILL_DESCRIPTION_MAX_CHARS} characters."
        return folded, [_problem("SKILL_DESCRIPTION_TOO_LONG", message, "description")]
    return folded, []


def _check_content(content: Any, max_content_bytes: int) -> _Checked:
    if not isinstance(content, str):
        return "", [_problem("SKILL_CONTENT_REQUIRED", _NO_INSTRUCTIONS_MESSAGE, "content")]
    if _unusable_text(content):
        return "", [_problem("SKILL_CONTENT_INVALID", _UNUSABLE_TEXT_MESSAGE, "content")]
    try:
        content = strip_html_comments(content.replace("\r\n", "\n").replace("\r", "\n")).strip()
    except ValidationError as exc:
        return "", exc.errors
    if not content:
        return "", [_problem("SKILL_CONTENT_REQUIRED", _NO_INSTRUCTIONS_MESSAGE, "content")]
    if len(content.encode("utf-8")) > max_content_bytes:
        message = f"The instructions exceed {max_content_bytes} bytes."
        return content, [_problem("SKILL_CONTENT_TOO_LARGE", message, "content")]
    return content, []


def build_skill(name: Any, description: Any, content: Any, *, max_content_bytes: int) -> ParsedSkill:
    """Check the three fields, clean the description and body, and report
    every problem found at once (422)."""
    name, name_problems = _check_name(name)
    description, description_problems = _check_description(description)
    content, content_problems = _check_content(content, max_content_bytes)
    problems = name_problems + description_problems + content_problems
    if problems:
        raise _fail(problems)
    return ParsedSkill(name=name, description=description, content=content)


def _split_front_matter(text: str) -> Optional[Tuple[str, str]]:
    """The text between the opening and closing ``---`` lines and the text after
    them; None when the file doesn't start with such a block."""
    lines = text.split("\n")
    if lines[0].rstrip(" \t") != "---":
        return None
    # A closing line comes after at least one front matter line.
    for i in range(2, len(lines)):
        if lines[i].rstrip(" \t") == "---":
            return "\n".join(lines[1:i]), "\n".join(lines[i + 1 :])
    return None


def parse_skill_markdown(raw: bytes | str, *, max_content_bytes: int) -> ParsedSkill:
    """A skill file: front matter with ``name`` and ``description``, then the
    instructions."""
    if isinstance(raw, bytes):
        try:
            raw = raw.decode("utf-8")
        except UnicodeDecodeError:
            raise _fail([_problem("SKILL_FILE_INVALID", "The file must be UTF-8 text.", "file")])
    text = raw.lstrip("\ufeff").replace("\r\n", "\n").replace("\r", "\n")

    parts = _split_front_matter(text)
    if parts is None:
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
    front_matter, body = parts
    try:
        fields = yaml.safe_load(front_matter)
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
        body,
        max_content_bytes=max_content_bytes,
    )
