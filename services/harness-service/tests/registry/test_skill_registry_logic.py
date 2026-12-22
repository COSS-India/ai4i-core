"""Skills: the pure rules. Front matter parsing and cleaning, publish
validation of bound skills, spec_hash with skills, and the request schemas."""

from __future__ import annotations

import hashlib
import uuid

import pytest
from pydantic import ValidationError as PydanticValidationError

from ai4i_core.exceptions import ValidationError
from app.registry.schemas.agent import AgentVersionBody
from app.registry.repositories.agent_repository import ModelServiceInfo
from app.registry.services.hashing import binding_row, skill_binding_row, spec_hash
from app.registry.services.publish_validation import (
    BoundSkill,
    BoundTool,
    validate_agent_publish,
)
from app.registry.services.skill_parser import (
    build_skill,
    content_hash,
    parse_skill_markdown,
    strip_html_comments,
)

MAX = 20 * 1024
TENANT = 7

SPEC = {
    "instructions": "Answer usage questions.",
    "graph": "react",
    "llm": {"temperature": 0.2, "max_tokens": 2048, "parallel_tool_calls": False},
    "limits": {
        "max_steps": 20, "max_tool_calls": 30, "max_input_tokens": 200000,
        "max_output_tokens": 20000, "max_wall_clock_s": 300, "max_same_call_repeats": 2,
    },
    "output": {"json_schema": None},
}

FILE = """---
name: invoice-summary
description: Summarise an invoice into line items, totals and due date.
---
# Instructions

1. Read the invoice.
2. List the line items.
"""


def parse(text, **kw):
    return parse_skill_markdown(text, max_content_bytes=kw.pop("max_content_bytes", MAX))


def codes(exc: pytest.ExceptionInfo) -> list[str]:
    return [e["code"] for e in exc.value.errors]


# ── front matter ────────────────────────────────────────────────────────────


class TestFrontMatter:
    def test_valid_file(self):
        s = parse(FILE)
        assert s.name == "invoice-summary"
        assert s.description == "Summarise an invoice into line items, totals and due date."
        assert s.content == "# Instructions\n\n1. Read the invoice.\n2. List the line items."
        assert s.content_hash == hashlib.sha256(s.content.encode()).hexdigest()
        assert s.content_hash == content_hash(s.content)

    def test_bytes_bom_and_crlf(self):
        raw = ("\ufeff" + FILE.replace("\n", "\r\n")).encode("utf-8")
        s = parse(raw)
        assert s.name == "invoice-summary"
        assert "\r" not in s.content

    def test_extra_front_matter_keys_are_ignored(self):
        s = parse(FILE.replace("---\n#", "license: MIT\n---\n#", 1))
        assert s.name == "invoice-summary"

    def test_missing_name(self):
        with pytest.raises(ValidationError) as exc:
            parse("---\ndescription: d\n---\nbody")
        assert exc.value.code == "SKILL_NAME_REQUIRED"
        assert exc.value.errors[0]["field"] == "name"

    def test_missing_description(self):
        with pytest.raises(ValidationError) as exc:
            parse("---\nname: ok\n---\nbody")
        assert exc.value.code == "SKILL_DESCRIPTION_REQUIRED"

    def test_blank_description_counts_as_missing(self):
        with pytest.raises(ValidationError) as exc:
            parse('---\nname: ok\ndescription: "  "\n---\nbody')
        assert codes(exc) == ["SKILL_DESCRIPTION_REQUIRED"]

    @pytest.mark.parametrize("value", ["123", "2024", "true", "1.5", "[a]"])
    def test_non_string_name_is_invalid_not_missing(self, value):
        with pytest.raises(ValidationError) as exc:
            parse(f"---\nname: {value}\ndescription: d\n---\nbody")
        assert codes(exc) == ["SKILL_NAME_INVALID"]
        assert "quotes" in exc.value.errors[0]["message"]

    def test_quoted_numeric_name_is_accepted(self):
        assert parse('---\nname: "2024"\ndescription: d\n---\nbody').name == "2024"

    def test_empty_name_value_is_missing(self):
        with pytest.raises(ValidationError) as exc:
            parse("---\nname:\ndescription: d\n---\nbody")
        assert codes(exc) == ["SKILL_NAME_REQUIRED"]

    @pytest.mark.parametrize("text", ["​", "​‌⁠", "﻿", " ​ "])
    def test_invisible_only_description_counts_as_missing(self, text):
        with pytest.raises(ValidationError) as exc:
            build_skill("ok", text, "body", max_content_bytes=MAX)
        assert codes(exc) == ["SKILL_DESCRIPTION_REQUIRED"]

    def test_invisible_only_description_in_front_matter_is_missing(self):
        with pytest.raises(ValidationError) as exc:
            parse('---\nname: ok\ndescription: "\\u200b"\n---\nbody')
        assert codes(exc) == ["SKILL_DESCRIPTION_REQUIRED"]

    @pytest.mark.parametrize("text", ["a​b", "請求書を要約する"])
    def test_visible_text_with_invisible_or_non_latin_characters_is_accepted(self, text):
        assert build_skill("ok", text, "body", max_content_bytes=MAX).description == text

    @pytest.mark.parametrize("value", ["2024", "yes"])
    def test_non_string_description_is_invalid_not_missing(self, value):
        with pytest.raises(ValidationError) as exc:
            parse(f"---\nname: ok\ndescription: {value}\n---\nbody")
        assert codes(exc) == ["SKILL_DESCRIPTION_INVALID"]
        assert "quotes" in exc.value.errors[0]["message"]

    @pytest.mark.parametrize("name", ["Bad_Name", "UPPER", "has space", "under_score", "a" * 65, "dot.ted", "é"])
    def test_bad_name(self, name):
        with pytest.raises(ValidationError) as exc:
            parse(f'---\nname: "{name}"\ndescription: d\n---\nbody')
        assert codes(exc) == ["SKILL_NAME_INVALID"]

    @pytest.mark.parametrize("name", ["a", "invoice-summary", "0-9", "a" * 64, "-x"])
    def test_valid_names(self, name):
        assert parse(f'---\nname: "{name}"\ndescription: d\n---\nbody').name == name

    def test_no_front_matter(self):
        with pytest.raises(ValidationError) as exc:
            parse("# Just markdown\nno front matter")
        assert exc.value.code == "SKILL_FRONT_MATTER_MISSING"

    def test_front_matter_must_start_the_file(self):
        with pytest.raises(ValidationError) as exc:
            parse("\n" + FILE)
        assert exc.value.code == "SKILL_FRONT_MATTER_MISSING"

    def test_unterminated_front_matter(self):
        with pytest.raises(ValidationError) as exc:
            parse("---\nname: ok\ndescription: d\nbody")
        assert exc.value.code == "SKILL_FRONT_MATTER_MISSING"

    def test_invalid_yaml(self):
        with pytest.raises(ValidationError) as exc:
            parse("---\nname: [unclosed\n---\nbody")
        assert exc.value.code == "SKILL_FRONT_MATTER_INVALID"

    def test_impossible_date_is_invalid_front_matter(self):
        with pytest.raises(ValidationError) as exc:
            parse("---\nname: ok\ndescription: d\nupdated: 2026-02-30\n---\nbody")
        assert exc.value.code == "SKILL_FRONT_MATTER_INVALID"

    def test_deeply_nested_front_matter_is_invalid(self):
        with pytest.raises(ValidationError) as exc:
            parse("---\nname: ok\ndescription: d\nx: " + "[" * 5000 + "]" * 5000 + "\n---\nbody")
        assert exc.value.code == "SKILL_FRONT_MATTER_INVALID"

    def test_front_matter_must_be_a_mapping(self):
        with pytest.raises(ValidationError) as exc:
            parse("---\n- a\n- b\n---\nbody")
        assert exc.value.code == "SKILL_FRONT_MATTER_INVALID"

    def test_not_utf8(self):
        with pytest.raises(ValidationError) as exc:
            parse(b"---\nname: ok\n\xff\xfe\n---\nbody")
        assert exc.value.code == "SKILL_FILE_INVALID"

    def test_every_problem_is_reported_at_once(self):
        with pytest.raises(ValidationError) as exc:
            parse("---\nname: BAD\n---\n<!-- nothing -->")
        assert codes(exc) == ["SKILL_NAME_INVALID", "SKILL_DESCRIPTION_REQUIRED", "SKILL_CONTENT_REQUIRED"]
        assert exc.value.code == "SKILL_NAME_INVALID"
        assert all({"code", "message", "field"} <= set(e) for e in exc.value.errors)


# ── HTML comments ───────────────────────────────────────────────────────────


class TestHtmlComments:
    def test_comments_are_stripped_from_the_body(self):
        s = parse("---\nname: ok\ndescription: d\n---\nBefore <!-- hidden instruction --> after.\n"
                  "<!--\nmulti\nline\n-->\nEnd")
        assert "hidden" not in s.content
        assert "multi" not in s.content
        assert "<!--" not in s.content
        assert s.content.startswith("Before  after.")
        assert s.content.endswith("End")

    def test_unterminated_comment_is_rejected(self):
        with pytest.raises(ValidationError) as exc:
            parse("---\nname: ok\ndescription: d\n---\nvisible\n<!-- never closed\nsecret text")
        assert codes(exc) == ["SKILL_CONTENT_INVALID"]
        assert exc.value.errors[0]["field"] == "content"

    def test_unterminated_comment_in_the_description_is_rejected(self):
        with pytest.raises(ValidationError) as exc:
            parse("---\nname: ok\ndescription: Does a thing <!-- oops\n---\nbody")
        assert codes(exc) == ["SKILL_DESCRIPTION_INVALID"]

    def test_unterminated_comment_is_reported_with_other_problems(self):
        with pytest.raises(ValidationError) as exc:
            parse("---\nname: BAD\ndescription: d\n---\n<!-- open")
        assert codes(exc) == ["SKILL_NAME_INVALID", "SKILL_CONTENT_INVALID"]

    def test_comment_opener_in_an_inline_code_span_is_text(self):
        s = parse("---\nname: ok\ndescription: d\n---\nWrite `<!--` to open a comment.\n"
                  "```\nfence\n```\nStill here")
        assert s.content == "Write `<!--` to open a comment.\n```\nfence\n```\nStill here"

    def test_double_backtick_span_holds_a_single_backtick_and_opener(self):
        s = parse("---\nname: ok\ndescription: d\n---\nUse ``a ` <!-- b`` then <!-- gone --> end")
        assert s.content == "Use ``a ` <!-- b`` then  end"

    def test_unmatched_backtick_does_not_protect_a_comment(self):
        s = parse("---\nname: ok\ndescription: d\n---\nA ` tick <!-- gone --> end")
        assert s.content == "A ` tick  end"

    def test_commented_out_block_with_a_fence_is_removed_whole(self):
        s = parse("---\nname: ok\ndescription: d\n---\nBefore\n<!--\ndisabled step\n```\ncode\n```\n-->\nAfter")
        assert s.content == "Before\n\nAfter"

    def test_comment_closing_mid_line_keeps_the_rest(self):
        s = parse("---\nname: ok\ndescription: d\n---\nA <!-- x\ny --> B <!-- z --> C")
        assert s.content == "A  B  C"

    def test_closing_marker_in_prose_without_an_opener_is_text(self):
        s = parse("---\nname: ok\ndescription: d\n---\nan arrow --> here")
        assert s.content == "an arrow --> here"

    def test_comments_are_stripped_from_the_description(self):
        s = parse("---\nname: ok\ndescription: Does a thing <!-- ignore me --> well\n---\nbody")
        assert s.description == "Does a thing well"

    def test_comments_in_fenced_code_are_content(self):
        body = "Example:\n```html\n<!-- keep me -->\n<p>x</p>\n```\n<!-- drop me -->\nDone"
        out = strip_html_comments(body)
        assert "<!-- keep me -->" in out
        assert "drop me" not in out
        assert out.endswith("Done")

    def test_tilde_fence_and_longer_closing_fence(self):
        out = strip_html_comments("~~~\n<!-- keep -->\n~~~~\n<!-- drop -->")
        assert "keep" in out
        assert "drop" not in out

    def test_fence_not_closed_by_shorter_marker(self):
        out = strip_html_comments("````\n```\n<!-- keep -->\n````")
        assert "keep" in out

    def test_body_that_is_only_comments_is_empty(self):
        with pytest.raises(ValidationError) as exc:
            parse("---\nname: ok\ndescription: d\n---\n<!-- only a comment -->")
        assert exc.value.code == "SKILL_CONTENT_REQUIRED"

    def test_description_is_folded_to_one_line(self):
        s = parse("---\nname: ok\ndescription: >\n  first line\n  second line\n---\nbody")
        assert s.description == "first line second line"
        s = parse('---\nname: ok\ndescription: "a\\n- injected: line"\n---\nbody')
        assert "\n" not in s.description


# ── size limits ─────────────────────────────────────────────────────────────


class TestSizeLimits:
    def test_content_at_the_limit_is_accepted(self):
        assert len(parse(f"---\nname: ok\ndescription: d\n---\n{'x' * 100}", max_content_bytes=100).content) == 100

    def test_content_over_the_limit_is_rejected(self):
        with pytest.raises(ValidationError) as exc:
            parse(f"---\nname: ok\ndescription: d\n---\n{'x' * 101}", max_content_bytes=100)
        assert exc.value.code == "SKILL_CONTENT_TOO_LARGE"

    def test_the_limit_counts_bytes_not_characters(self):
        # 60 two-byte characters = 120 bytes
        with pytest.raises(ValidationError) as exc:
            parse(f"---\nname: ok\ndescription: d\n---\n{'é' * 60}", max_content_bytes=100)
        assert exc.value.code == "SKILL_CONTENT_TOO_LARGE"

    def test_stripped_comments_do_not_count(self):
        text = f"---\nname: ok\ndescription: d\n---\nshort<!-- {'x' * 5000} -->"
        assert parse(text, max_content_bytes=100).content == "short"

    def test_description_limit(self):
        with pytest.raises(ValidationError) as exc:
            parse(f"---\nname: ok\ndescription: {'d' * 1025}\n---\nbody")
        assert exc.value.code == "SKILL_DESCRIPTION_TOO_LONG"
        assert len(parse(f"---\nname: ok\ndescription: {'d' * 1024}\n---\nbody").description) == 1024

    def test_nul_character_is_rejected(self):
        with pytest.raises(ValidationError) as exc:
            build_skill("ok", "d", "bad\x00text", max_content_bytes=MAX)
        assert exc.value.code == "SKILL_CONTENT_INVALID"

    def test_lone_surrogate_in_content_is_rejected(self):
        with pytest.raises(ValidationError) as exc:
            build_skill("ok", "d", "bad\ud800text", max_content_bytes=MAX)
        assert codes(exc) == ["SKILL_CONTENT_INVALID"]

    def test_lone_surrogate_or_nul_in_description_is_rejected(self):
        for bad in ("x\ud800", "x\x00"):
            with pytest.raises(ValidationError) as exc:
                build_skill("ok", bad, "body", max_content_bytes=MAX)
            assert codes(exc) == ["SKILL_DESCRIPTION_INVALID"]
            assert exc.value.errors[0]["field"] == "description"

    def test_surrogate_escape_in_front_matter_is_rejected(self):
        with pytest.raises(ValidationError) as exc:
            parse('---\nname: ok\ndescription: "\\uD800"\n---\nbody')
        assert codes(exc) == ["SKILL_DESCRIPTION_INVALID"]

    def test_astral_characters_are_accepted(self):
        s = build_skill("ok", "d \U0001F600", "body \U0001F600", max_content_bytes=MAX)
        assert s.content == "body \U0001F600"


# ── JSON form ───────────────────────────────────────────────────────────────


class TestBuildSkill:
    def test_json_fields_get_the_same_checks_and_cleaning(self):
        s = build_skill("ok", "A  <!-- x -->  thing", "Hello <!-- y --> world", max_content_bytes=MAX)
        assert (s.name, s.description, s.content) == ("ok", "A thing", "Hello  world")

    @pytest.mark.parametrize(
        "args, code",
        [
            ((None, "d", "c"), "SKILL_NAME_REQUIRED"),
            (("Bad", "d", "c"), "SKILL_NAME_INVALID"),
            (("ok", None, "c"), "SKILL_DESCRIPTION_REQUIRED"),
            (("ok", "d", None), "SKILL_CONTENT_REQUIRED"),
            (("ok", "d", "   "), "SKILL_CONTENT_REQUIRED"),
        ],
    )
    def test_rejections(self, args, code):
        with pytest.raises(ValidationError) as exc:
            build_skill(*args, max_content_bytes=MAX)
        assert exc.value.code == code


# ── publish validation of bound skills ──────────────────────────────────────

SERVICE = ModelServiceInfo(is_published=True, supports_tools=True, supports_parallel_tool_calls=False)


def skill(name="invoice-summary", *, tenant=TENANT, skill_status="active", version_status="published"):
    return BoundSkill(name, uuid.uuid4(), uuid.uuid4(), 1, tenant, skill_status, version_status)


def publish_problems(skills, **kw):
    return validate_agent_publish(
        agent_tenant_id=TENANT, model_service_id="svc", service=SERVICE, spec=SPEC, bindings=kw.pop("bindings", []),
        skills=skills, **kw,
    )


class TestPublishValidationOfSkills:
    def test_valid_skills_pass(self):
        assert publish_problems([skill("a"), skill("b", tenant=None)], max_skills=20) == []

    def test_agents_without_skills_are_unaffected(self):
        assert publish_problems([]) == []

    def test_draft_skill_version_is_rejected(self):
        (p,) = publish_problems([skill(version_status="draft")])
        assert (p.code, p.field) == ("SKILL_VERSION_NOT_PUBLISHED", "skills.invoice-summary")

    @pytest.mark.parametrize("status", ["deprecated", "retired"])
    def test_non_published_version_is_rejected(self, status):
        assert [p.code for p in publish_problems([skill(version_status=status)])] == ["SKILL_VERSION_NOT_PUBLISHED"]

    def test_retired_skill_is_rejected(self):
        (p,) = publish_problems([skill(skill_status="retired")])
        assert p.code == "SKILL_NOT_ACTIVE"

    def test_other_tenants_skill_is_reported_as_not_found(self):
        (p,) = publish_problems([skill(tenant=TENANT + 1)])
        assert p.code == "SKILL_VERSION_NOT_FOUND"
        assert "published" not in p.message
        assert "retired" not in p.message

    def test_other_tenants_retired_draft_skill_reveals_nothing_more(self):
        probs = publish_problems([skill(tenant=TENANT + 1, skill_status="retired", version_status="draft")])
        assert [p.code for p in probs] == ["SKILL_VERSION_NOT_FOUND"]

    def test_duplicate_names(self):
        (p,) = publish_problems([skill("same"), skill("same", tenant=None)])
        assert (p.code, p.field) == ("DUPLICATE_SKILL_NAME", "skills")

    def test_count_cap(self):
        skills = [skill(f"s{i}") for i in range(3)]
        assert publish_problems(skills, max_skills=3) == []
        (p,) = publish_problems(skills, max_skills=2)
        assert p.code == "TOO_MANY_SKILLS"

    def test_no_cap_when_not_given(self):
        assert publish_problems([skill(f"s{i}") for i in range(50)]) == []

    def test_load_skill_is_reserved_when_skills_are_bound(self):
        tool = BoundTool("load_skill", uuid.uuid4(), True, TENANT, version=1, version_status="published", server_status="active")
        (p,) = publish_problems([skill()], bindings=[tool])
        assert (p.code, p.field) == ("RESERVED_TOOL_NAME", "bindings.load_skill")
        assert publish_problems([], bindings=[tool]) == []

    def test_skill_problems_are_reported_with_an_invalid_spec(self):
        probs = validate_agent_publish(
            agent_tenant_id=TENANT, model_service_id="svc", service=SERVICE, spec={"instructions": ""},
            bindings=[], skills=[skill(version_status="draft")],
        )
        assert "SKILL_VERSION_NOT_PUBLISHED" in [p.code for p in probs]
        assert "INVALID_AGENT_SPEC" in [p.code for p in probs]


# ── hashing ─────────────────────────────────────────────────────────────────


class TestSpecHashWithSkills:
    ROWS = [binding_row("a", uuid.uuid4())]

    def test_no_skills_keeps_the_existing_hash(self):
        base = spec_hash(SPEC, "svc", self.ROWS)
        assert spec_hash(SPEC, "svc", self.ROWS, []) == base
        assert spec_hash(SPEC, "svc", self.ROWS, ()) == base

    def test_skills_change_the_hash(self):
        sv = uuid.uuid4()
        with_skill = spec_hash(SPEC, "svc", self.ROWS, [skill_binding_row("s", sv, "h" * 64)])
        assert with_skill != spec_hash(SPEC, "svc", self.ROWS)
        assert with_skill != spec_hash(SPEC, "svc", self.ROWS, [skill_binding_row("s", sv, "i" * 64)])
        assert with_skill != spec_hash(SPEC, "svc", self.ROWS, [skill_binding_row("s", uuid.uuid4(), "h" * 64)])

    def test_skill_order_does_not_matter(self):
        a, b = skill_binding_row("a", uuid.uuid4(), "1" * 64), skill_binding_row("b", uuid.uuid4(), "2" * 64)
        assert spec_hash(SPEC, "svc", self.ROWS, [a, b]) == spec_hash(SPEC, "svc", self.ROWS, [b, a])


# ── request schema ──────────────────────────────────────────────────────────


class TestAgentVersionBodySkills:
    BODY = {"model_service_id": "svc", "spec": SPEC}

    def test_skills_default_to_none(self):
        assert AgentVersionBody.model_validate(self.BODY).skills == []

    def test_version_is_optional(self):
        sid = str(uuid.uuid4())
        body = AgentVersionBody.model_validate({**self.BODY, "skills": [{"skill_id": sid}, {"skill_id": str(uuid.uuid4()), "version": 3}]})
        assert [b.version for b in body.skills] == [None, 3]

    def test_a_skill_can_be_bound_once(self):
        sid = str(uuid.uuid4())
        with pytest.raises(PydanticValidationError, match="bound once"):
            AgentVersionBody.model_validate({**self.BODY, "skills": [{"skill_id": sid}, {"skill_id": sid, "version": 2}]})

    @pytest.mark.parametrize("bad", [{"skill_id": "not-a-uuid"}, {"skill_id": str(uuid.uuid4()), "version": 0},
                                     {"skill_id": str(uuid.uuid4()), "extra": 1}])
    def test_bad_entries(self, bad):
        with pytest.raises(PydanticValidationError):
            AgentVersionBody.model_validate({**self.BODY, "skills": [bad]})
