"""Skills through the HTTP routes: reading a .md upload or a JSON body, status
codes, tenant isolation and permissions, and the skills in the internal
resolved-agent response. The services or repositories are mocked, so no
database is needed (the DB tests cover the flows end to end).

Route modules are loaded by file path (app/routes/__init__.py imports
ai4i_core.bootstrap, which conftest doesn't stub)."""

from __future__ import annotations

import importlib.util
import json
import sys
import uuid
from datetime import datetime, timezone
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock

import pytest
from fastapi import FastAPI
from fastapi.responses import JSONResponse
from fastapi.testclient import TestClient
from starlette.datastructures import FormData

from ai4i_core.bootstrap.database import get_db
from ai4i_core.exceptions import (
    AppError,
    DuplicateEntityError,
    EntityNotFoundError,
    InsufficientPermissionsError,
    ValidationError,
)
from app.registry.repositories.agent_repository import AgentRepository
from app.registry.repositories.skill_repository import SkillRepository
from app.registry.repositories.tool_repository import ToolRepository
from app.registry.schemas.skill import SkillCreatedData, SkillItem, SkillVersionItem
from app.registry.services import skill_service


def _load(name: str, path: str):
    spec = importlib.util.spec_from_file_location(name, path)
    mod = importlib.util.module_from_spec(spec)
    sys.modules[name] = mod
    spec.loader.exec_module(mod)
    return mod


_skill_routes = importlib.import_module("app.registry.routes.skills")
_internal = importlib.import_module("tests.registry.resolve_routes")

NOW = datetime(2026, 12, 1, tzinfo=timezone.utc)
TENANT_A, TENANT_B = 7, 8

FILE = (
    "---\nname: invoice-summary\ndescription: Summarise an invoice.\n---\n"
    "# Steps\nRead it.<!-- hidden -->\n"
)

# conftest's ai4i_core exception stubs all default to 400; these are the
# statuses the real classes carry.
_REAL_STATUS = (
    (EntityNotFoundError, 404),
    (DuplicateEntityError, 409),
    (InsufficientPermissionsError, 403),
    (ValidationError, 422),
)


def _status(exc: AppError) -> int:
    for cls, code in _REAL_STATUS:
        if isinstance(exc, cls):
            return code
    return exc.status_code


def _session():
    s = MagicMock()
    s.commit = AsyncMock()
    s.rollback = AsyncMock()
    s.flush = AsyncMock()
    return s


def _client(session=None) -> TestClient:
    app = FastAPI()
    app.include_router(_skill_routes.router)
    app.include_router(_internal.router, prefix="/internal")
    sess = session or _session()
    app.dependency_overrides[get_db] = lambda: sess

    @app.exception_handler(AppError)
    async def _app_error(_request, exc):
        body = {"code": exc.code, "message": exc.message}
        if getattr(exc, "errors", None):
            body["errors"] = exc.errors
        return JSONResponse(status_code=_status(exc), content={"detail": body})

    return TestClient(app, raise_server_exceptions=True)


def _headers(tenant=TENANT_A, roles="[5]"):
    h = {"X-Permission-IDS": roles, "X-User-ID": str(uuid.uuid4())}
    if tenant is not None:
        h["X-Tenant-ID"] = str(tenant)
    return h


def _upload(text=FILE, filename="invoice.md", **form):
    return {"files": {"file": (filename, text.encode("utf-8"), "text/markdown")}, "data": form}


# ── reading the request ─────────────────────────────────────────────────────


def _created(name="invoice-summary", version=1):
    skill = SkillItem(
        id=uuid.uuid4(), tenant_id=TENANT_A, name=name, status="active", visibility="private",
        created_at=NOW, updated_at=NOW,
    )
    v = SkillVersionItem(
        id=uuid.uuid4(), skill_id=skill.id, version=version, description="d", content="c", content_hash="h" * 64,
        size_bytes=1, status="draft", published_at=None, published_by=None, created_at=NOW, updated_at=NOW,
    )
    return SkillCreatedData(skill=skill, version=v), v


class TestCreateRequestParsing:
    @pytest.fixture
    def create(self, monkeypatch):
        data, _ = _created()
        mock = AsyncMock(return_value=data)
        monkeypatch.setattr(skill_service, "create_skill", mock)
        return mock

    def test_markdown_upload(self, create):
        r = _client().post("/skills", headers=_headers(), **_upload())
        assert r.status_code == 201
        body = r.json()
        assert body["success"] is True
        assert body["data"]["skill"]["name"] == "invoice-summary"
        assert body["meta"]["message"] == "Skill 'invoice-summary' created."
        _scope, parsed, is_global, visibility = create.await_args.args[1:]
        assert (parsed.name, parsed.description) == ("invoice-summary", "Summarise an invoice.")
        assert parsed.content == "# Steps\nRead it."  # front matter and the HTML comment are gone
        assert (is_global, visibility) == (False, "public")

    def test_an_upload_can_be_private(self, create):
        _client().post("/skills", headers=_headers(), **_upload(visibility="private"))
        assert create.await_args.args[4] == "private"
        r = _client().post(
            "/skills", headers=_headers(),
            json={"name": "a", "description": "d", "content": "c", "visibility": "private"},
        )
        assert r.status_code == 201 and create.await_args.args[4] == "private"

    def test_an_unknown_visibility_is_422(self, create):
        r = _client().post("/skills", headers=_headers(), **_upload(visibility="everyone"))
        assert r.status_code == 422
        assert r.json()["detail"]["code"] == "SKILL_REQUEST_INVALID"

    def test_markdown_upload_with_global_flag(self, create):
        _client().post("/skills", headers=_headers(roles="[1]"), **_upload(**{"global": "true"}))
        assert create.await_args.args[3] is True

    def test_json_body(self, create):
        r = _client().post(
            "/skills", headers=_headers(),
            json={"name": "invoice-summary", "description": "Summarise.", "content": "Do it.<!-- x -->"},
        )
        assert r.status_code == 201
        parsed = create.await_args.args[2]
        assert (parsed.name, parsed.description, parsed.content) == ("invoice-summary", "Summarise.", "Do it.")
        assert create.await_args.args[3] is False

    def test_json_global(self, create):
        _client().post(
            "/skills", headers=_headers(roles="[1]"),
            json={"name": "a", "description": "d", "content": "c", "global": True},
        )
        assert create.await_args.args[3] is True

    def test_the_scope_comes_from_the_headers(self, create):
        _client().post("/skills", headers=_headers(tenant=TENANT_B), **_upload())
        scope = create.await_args.args[1]
        assert scope.tenant_id == TENANT_B
        assert scope.can_write is True

    @pytest.mark.parametrize(
        "kwargs, code",
        [
            ({"files": {"file": ("a.txt", b"x", "text/plain")}}, "SKILL_FILE_INVALID"),
            ({"files": {"file": ("a.md.exe", b"x", "text/plain")}}, "SKILL_FILE_INVALID"),
            ({"files": {"other": ("a.md", b"x", "text/markdown")}}, "SKILL_FILE_INVALID"),
            ({"files": [("file", ("a.md", b"x", "text/markdown")), ("file", ("b.md", b"y", "text/markdown"))]},
             "SKILL_FILE_INVALID"),
            ({"files": {"file": ("a.md", b"# no front matter", "text/markdown")}}, "SKILL_FRONT_MATTER_MISSING"),
            ({"files": {"file": ("a.md", b"---\ndescription: d\n---\nbody", "text/markdown")}}, "SKILL_NAME_REQUIRED"),
            ({"files": {"file": ("a.md", b"---\nname: Bad_Name\ndescription: d\n---\nbody", "text/markdown")}},
             "SKILL_NAME_INVALID"),
            ({"files": {"file": ("a.md", b"---\nname: ok\ndescription: d\n---\n", "text/markdown")}},
             "SKILL_CONTENT_REQUIRED"),
            ({"files": {"file": ("a.md", b"\xff\xfe", "text/markdown")}}, "SKILL_FILE_INVALID"),
        ],
    )
    def test_bad_uploads_are_422_and_nothing_is_created(self, create, kwargs, code):
        r = _client().post("/skills", headers=_headers(), **kwargs)
        assert r.status_code == 422
        assert r.json()["detail"]["code"] == code
        create.assert_not_called()

    def test_upload_without_a_file_part_is_422(self, create):
        r = _client().post("/skills", headers=_headers(), data={"global": "false"}, files={"x": ("a", b"b")})
        assert r.status_code == 422
        create.assert_not_called()

    def test_more_parts_than_an_upload_has_are_422(self, create):
        files = [("file", (f"{i}.md", b"x", "text/markdown")) for i in range(3)]
        r = _client().post("/skills", headers=_headers(), files=files)
        assert (r.status_code, r.json()["detail"]["code"]) == (422, "SKILL_FILE_INVALID")

        fields = {f"f{i}": "v" for i in range(10)}
        r = _client().post(
            "/skills", headers=_headers(), data=fields, files={"file": ("a.md", b"x", "text/markdown")}
        )
        assert (r.status_code, r.json()["detail"]["code"]) == (422, "SKILL_FILE_INVALID")
        create.assert_not_called()

    def test_the_parsed_upload_is_closed(self, create, monkeypatch):
        closed = []
        original = FormData.close

        async def close(form):
            closed.append(True)
            await original(form)

        monkeypatch.setattr(FormData, "close", close)
        assert _client().post("/skills", headers=_headers(), **_upload()).status_code == 201
        r = _client().post("/skills", headers=_headers(), files={"file": ("a.txt", b"x", "text/plain")})
        assert r.status_code == 422
        assert closed == [True, True]

    def test_oversize_content_is_422(self, create, monkeypatch):
        monkeypatch.setattr(_skill_routes.settings, "skill_content_max_bytes", 50)
        text = "---\nname: ok\ndescription: d\n---\n" + "x" * 51
        r = _client().post("/skills", headers=_headers(), **_upload(text))
        assert r.status_code == 422
        assert r.json()["detail"]["code"] == "SKILL_CONTENT_TOO_LARGE"
        r = _client().post("/skills", headers=_headers(), **_upload(text.replace("x" * 51, "x" * 50)))
        assert r.status_code == 201

    def test_a_file_far_beyond_the_limit_is_413_before_it_is_read(self, create, monkeypatch):
        monkeypatch.setattr(_skill_routes.settings, "skill_content_max_bytes", 100)
        text = "---\nname: ok\ndescription: d\n---\nbody " + "x" * 100_000
        r = _client().post("/skills", headers=_headers(), **_upload(text))
        assert r.status_code == 413
        assert r.json()["detail"]["code"] == "PAYLOAD_TOO_LARGE"
        create.assert_not_called()

    @pytest.mark.parametrize("multipart", [False, True])
    def test_a_chunked_body_past_the_request_cap_is_413_before_it_is_buffered(self, create, multipart):
        from app.core.body_limit import BodySizeLimitMiddleware

        client = _client()
        client.app.add_middleware(BodySizeLimitMiddleware, max_bytes=64 * 1024)
        if multipart:
            boundary = "b0undary"
            body = (f"--{boundary}\r\nContent-Disposition: form-data; name=\"file\"; filename=\"s.md\"\r\n"
                    f"Content-Type: text/markdown\r\n\r\n{FILE}{'x' * 1_000_000}\r\n--{boundary}--\r\n").encode()
            content_type = f"multipart/form-data; boundary={boundary}"
        else:
            body = json.dumps({"name": "ok", "description": "d", "content": "x" * 1_000_000}).encode()
            content_type = "application/json"

        def chunks():
            for i in range(0, len(body), 4096):
                yield body[i:i + 4096]

        r = client.post("/skills", headers={**_headers(), "content-type": content_type}, content=chunks())
        assert r.status_code == 413
        assert r.json()["detail"]["code"] == "PAYLOAD_TOO_LARGE"
        create.assert_not_called()

    def test_comments_do_not_count_towards_the_size_limit(self, create, monkeypatch):
        monkeypatch.setattr(_skill_routes.settings, "skill_content_max_bytes", 100)
        text = "---\nname: ok\ndescription: d\n---\nshort<!-- " + "x" * 200 + " -->"
        assert _client().post("/skills", headers=_headers(), **_upload(text)).status_code == 201

    @pytest.mark.parametrize(
        "body, code",
        [
            ({"description": "d", "content": "c"}, "SKILL_NAME_REQUIRED"),
            ({"name": "Bad", "description": "d", "content": "c"}, "SKILL_NAME_INVALID"),
            ({"name": "ok", "content": "c"}, "SKILL_DESCRIPTION_REQUIRED"),
            ({"name": "ok", "description": "d"}, "SKILL_CONTENT_REQUIRED"),
            ({"name": "ok", "description": "d", "content": "<!-- only -->"}, "SKILL_CONTENT_REQUIRED"),
            ({"name": "ok", "description": "d", "content": "c", "extra": 1}, "SKILL_REQUEST_INVALID"),
            ({"name": "ok", "description": "d", "content": "c", "global": "yes"}, "SKILL_REQUEST_INVALID"),
            ({"name": 5, "description": "d", "content": "c"}, "SKILL_REQUEST_INVALID"),
        ],
    )
    def test_bad_json_is_422(self, create, body, code):
        r = _client().post("/skills", headers=_headers(), json=body)
        assert r.status_code == 422
        assert r.json()["detail"]["code"] == code
        create.assert_not_called()

    def test_json_that_is_not_json_is_422(self, create):
        r = _client().post(
            "/skills", headers={**_headers(), "Content-Type": "application/json"}, content=b"{not json"
        )
        assert r.status_code == 422
        assert r.json()["detail"]["code"] == "SKILL_REQUEST_INVALID"

    def test_json_oversize_content_is_422(self, create, monkeypatch):
        monkeypatch.setattr(_skill_routes.settings, "skill_content_max_bytes", 10)
        r = _client().post(
            "/skills", headers=_headers(), json={"name": "ok", "description": "d", "content": "x" * 11}
        )
        assert r.status_code == 422
        assert r.json()["detail"]["code"] == "SKILL_CONTENT_TOO_LARGE"

    def test_every_problem_is_listed(self, create):
        r = _client().post("/skills", headers=_headers(), json={"name": "BAD"})
        codes = [e["code"] for e in r.json()["detail"]["errors"]]
        assert codes == ["SKILL_NAME_INVALID", "SKILL_DESCRIPTION_REQUIRED", "SKILL_CONTENT_REQUIRED"]

    def test_other_content_types_are_415(self, create):
        r = _client().post("/skills", headers={**_headers(), "Content-Type": "text/plain"}, content=b"hi")
        assert r.status_code == 415
        assert r.json()["detail"]["code"] == "UNSUPPORTED_MEDIA_TYPE"
        r = _client().post("/skills", headers=_headers())
        assert r.status_code == 415
        create.assert_not_called()


class TestUpdateRequestParsing:
    def test_put_takes_the_same_bodies_and_adds_a_version(self, monkeypatch):
        _, v = _created(version=2)
        add = AsyncMock(return_value=v)
        monkeypatch.setattr(skill_service, "add_skill_version", add)
        sid = uuid.uuid4()
        r = _client().put(f"/skills/{sid}", headers=_headers(), **_upload())
        assert r.status_code == 200
        assert r.json()["meta"]["message"] == "Skill version 2 created."
        assert add.await_args.args[2:] == (sid, add.await_args.args[3])
        assert add.await_args.args[3].content == "# Steps\nRead it."
        r = _client().put(
            f"/skills/{sid}", headers=_headers(), json={"name": "invoice-summary", "description": "d", "content": "c"}
        )
        assert r.status_code == 200
        assert add.await_count == 2

    def test_put_with_a_bad_file_is_422(self, monkeypatch):
        add = AsyncMock()
        monkeypatch.setattr(skill_service, "add_skill_version", add)
        r = _client().put(f"/skills/{uuid.uuid4()}", headers=_headers(), **_upload("no front matter"))
        assert r.status_code == 422
        add.assert_not_called()


# ── tenancy and permissions, through the real services ──────────────────────


def _skill(tenant=TENANT_A, name="invoice-summary", status="active", visibility="private"):
    return SimpleNamespace(id=uuid.uuid4(), tenant_id=tenant, name=name, status=status, visibility=visibility, created_at=NOW,
                           updated_at=NOW, updated_by=None)


def _version(skill, version=1, status="published", content="Read it.", description="Summarise."):
    return SimpleNamespace(
        id=uuid.uuid4(), skill_id=skill.id, version=version, description=description, content=content,
        content_hash="h" * 64, status=status, published_at=NOW if status != "draft" else None, published_by=None,
        created_at=NOW, updated_at=NOW, updated_by=None,
    )


_PATHS = [
    ("get", "/skills/{id}", None),
    ("get", "/skills/{id}/versions/1", None),
    ("put", "/skills/{id}", {"name": "invoice-summary", "description": "d", "content": "c"}),
    ("post", "/skills/{id}/versions/1/publish", None),
    ("post", "/skills/{id}/versions/1/deprecate", None),
    ("delete", "/skills/{id}", None),
]


class TestTenancyAndPermissions:
    @pytest.mark.parametrize("method, path, body", _PATHS)
    def test_every_route_hides_another_tenants_skill(self, monkeypatch, method, path, body):
        skill = _skill(tenant=TENANT_B)
        monkeypatch.setattr(SkillRepository, "get_skill", AsyncMock(return_value=skill))
        kwargs = {"headers": _headers()}
        if body is not None:
            kwargs["json"] = body
        r = getattr(_client(), method)(path.format(id=skill.id), **kwargs)
        assert r.status_code == 404

    @pytest.mark.parametrize("method, path, body", _PATHS)
    def test_unknown_skill_is_404(self, monkeypatch, method, path, body):
        monkeypatch.setattr(SkillRepository, "get_skill", AsyncMock(return_value=None))
        kwargs = {"headers": _headers()}
        if body is not None:
            kwargs["json"] = body
        assert getattr(_client(), method)(path.format(id=uuid.uuid4()), **kwargs).status_code == 404

    def test_a_global_skill_is_readable_by_a_tenant(self, monkeypatch):
        skill = _skill(tenant=None)
        monkeypatch.setattr(SkillRepository, "get_skill", AsyncMock(return_value=skill))
        monkeypatch.setattr(SkillRepository, "list_version_rows", AsyncMock(return_value=[(_version(skill), 9)]))
        r = _client().get(f"/skills/{skill.id}", headers=_headers(roles="[2]"))
        assert r.status_code == 200
        assert r.json()["data"]["tenant_id"] is None

    @pytest.mark.parametrize("method, path, body", [p for p in _PATHS if p[0] != "get"])
    def test_a_tenant_admin_cannot_change_a_global_skill(self, monkeypatch, method, path, body):
        skill = _skill(tenant=None)
        monkeypatch.setattr(SkillRepository, "get_skill", AsyncMock(return_value=skill))
        kwargs = {"headers": _headers(roles="[5]")}
        if body is not None:
            kwargs["json"] = body
        assert getattr(_client(), method)(path.format(id=skill.id), **kwargs).status_code == 403

    def test_an_admin_can_change_a_global_skill(self, monkeypatch):
        skill = _skill(tenant=None)
        monkeypatch.setattr(SkillRepository, "get_skill", AsyncMock(return_value=skill))
        monkeypatch.setattr(SkillRepository, "get_version", AsyncMock(return_value=_version(skill, status="draft")))
        r = _client().post(f"/skills/{skill.id}/versions/1/publish", headers=_headers(roles="[1]"))
        assert r.status_code == 200
        assert r.json()["data"]["status"] == "published"

    def test_reads_need_a_tenant_or_admin(self):
        assert _client().get("/skills", headers=_headers(tenant=None, roles="[2]")).status_code == 403

    def test_writes_need_admin_or_tenant_admin(self):
        assert _client().post("/skills", headers=_headers(roles="[2]"), **_upload()).status_code == 403
        r = _client().post(
            "/skills", headers=_headers(roles="[2]"), json={"name": "a", "description": "d", "content": "c"}
        )
        assert r.status_code == 403
        assert _client().delete(f"/skills/{uuid.uuid4()}", headers=_headers(roles="[2]")).status_code == 403

    def test_global_create_needs_admin(self, monkeypatch):
        add = AsyncMock()
        monkeypatch.setattr(SkillRepository, "get_skill_by_name", AsyncMock(return_value=None))
        monkeypatch.setattr(SkillRepository, "add", add)
        r = _client().post("/skills", headers=_headers(roles="[5]"), **_upload(**{"global": "true"}))
        assert r.status_code == 403
        add.assert_not_called()

    def test_duplicate_name_is_409(self, monkeypatch):
        monkeypatch.setattr(SkillRepository, "get_skill_by_name", AsyncMock(return_value=_skill()))
        r = _client().post("/skills", headers=_headers(), **_upload())
        assert r.status_code == 409

    def test_publishing_twice_is_409(self, monkeypatch):
        skill = _skill()
        monkeypatch.setattr(SkillRepository, "get_skill", AsyncMock(return_value=skill))
        monkeypatch.setattr(SkillRepository, "get_version", AsyncMock(return_value=_version(skill, status="published")))
        r = _client().post(f"/skills/{skill.id}/versions/1/publish", headers=_headers())
        assert r.status_code == 409
        assert r.json()["detail"]["code"] == "VERSION_IMMUTABLE"

    @pytest.mark.parametrize("status", ["draft", "deprecated", "retired"])
    def test_only_a_published_version_can_be_deprecated(self, monkeypatch, status):
        skill = _skill()
        monkeypatch.setattr(SkillRepository, "get_skill", AsyncMock(return_value=skill))
        monkeypatch.setattr(SkillRepository, "get_version", AsyncMock(return_value=_version(skill, status=status)))
        r = _client().post(f"/skills/{skill.id}/versions/1/deprecate", headers=_headers())
        assert r.status_code == 409
        assert r.json()["detail"]["code"] == "INVALID_STATUS_TRANSITION"

    def test_version_number_must_be_positive(self):
        assert _client().post(f"/skills/{uuid.uuid4()}/versions/0/publish", headers=_headers()).status_code == 422

    def test_delete_conflicts_while_in_use_and_needs_admin_for_force(self, monkeypatch):
        skill = _skill()
        monkeypatch.setattr(SkillRepository, "get_skill", AsyncMock(return_value=skill))
        monkeypatch.setattr(SkillRepository, "count_live_agent_bindings", AsyncMock(return_value=2))
        session = _session()
        r = _client(session).delete(f"/skills/{skill.id}", headers=_headers())
        assert r.status_code == 409
        assert r.json()["detail"]["code"] == "SKILL_IN_USE"
        assert skill.status == "active"
        assert _client(session).delete(f"/skills/{skill.id}?force=true", headers=_headers(roles="[5]")).status_code == 403
        r = _client(session).delete(f"/skills/{skill.id}?force=true", headers=_headers(roles="[1]"))
        assert r.status_code == 200
        assert r.json()["data"]["status"] == "retired"
        assert skill.status == "retired"

    def test_delete_of_an_unused_skill_retires_it(self, monkeypatch):
        skill = _skill()
        monkeypatch.setattr(SkillRepository, "get_skill", AsyncMock(return_value=skill))
        monkeypatch.setattr(SkillRepository, "count_live_agent_bindings", AsyncMock(return_value=0))
        r = _client().delete(f"/skills/{skill.id}", headers=_headers())
        assert r.status_code == 200
        assert r.json()["meta"]["message"] == "Skill 'invoice-summary' is retired."
        assert skill.status == "retired"

    def test_a_retired_skill_takes_no_new_version(self, monkeypatch):
        skill = _skill(status="retired")
        monkeypatch.setattr(SkillRepository, "get_skill", AsyncMock(return_value=skill))
        r = _client().put(
            f"/skills/{skill.id}", headers=_headers(),
            json={"name": "invoice-summary", "description": "d", "content": "c"},
        )
        assert r.status_code == 409
        assert r.json()["detail"]["code"] == "SKILL_RETIRED"

    def test_a_different_name_is_422(self, monkeypatch):
        skill = _skill()
        monkeypatch.setattr(SkillRepository, "get_skill", AsyncMock(return_value=skill))
        r = _client().put(
            f"/skills/{skill.id}", headers=_headers(),
            json={"name": "other-name", "description": "d", "content": "c"},
        )
        assert r.status_code == 422
        assert r.json()["detail"]["code"] == "SKILL_NAME_MISMATCH"


class TestReads:
    def test_list_has_no_content_and_passes_the_status_filter(self, monkeypatch):
        skill = _skill()
        list_skills = AsyncMock(return_value=[skill])
        monkeypatch.setattr(SkillRepository, "list_skills", list_skills)
        monkeypatch.setattr(
            SkillRepository, "version_summaries",
            AsyncMock(return_value={skill.id: [(1, "published", "old"), (2, "draft", "newer")]}),
        )
        r = _client().get("/skills?status=active", headers=_headers())
        assert r.status_code == 200
        tenant, query, status = list_skills.await_args.args
        assert (tenant, status, query.owner.value) == (TENANT_A, "active", "all")
        (item,) = r.json()["data"]["items"]
        assert (item["description"], item["latest_version"], item["latest_published_version"]) == ("newer", 2, 1)
        assert "content" not in item
        assert "content" not in json.dumps(r.json())

    def test_list_rejects_an_unknown_status(self):
        assert _client().get("/skills?status=bogus", headers=_headers()).status_code == 422

    def test_detail_lists_versions_without_content(self, monkeypatch):
        skill = _skill()
        monkeypatch.setattr(SkillRepository, "get_skill", AsyncMock(return_value=skill))
        # The list query leaves content unloaded; reading it would raise.
        v1, v2 = _version(skill, 1, content="first"), _version(skill, 2, "draft", "second")
        del v1.content, v2.content
        monkeypatch.setattr(SkillRepository, "list_version_rows", AsyncMock(return_value=[(v1, 5), (v2, 6)]))
        r = _client().get(f"/skills/{skill.id}", headers=_headers())
        assert r.status_code == 200
        data = r.json()["data"]
        assert [(v["version"], v["status"], v["size_bytes"]) for v in data["versions"]] == [
            (1, "published", 5), (2, "draft", 6)
        ]
        assert all("content" not in v for v in data["versions"])

    def test_version_endpoint_returns_one_version_with_content(self, monkeypatch):
        skill = _skill()
        monkeypatch.setattr(SkillRepository, "get_skill", AsyncMock(return_value=skill))
        get_version = AsyncMock(return_value=_version(skill, 2, "draft", "second"))
        monkeypatch.setattr(SkillRepository, "get_version", get_version)
        r = _client().get(f"/skills/{skill.id}/versions/2", headers=_headers())
        assert r.status_code == 200
        assert get_version.await_args.args == (skill.id, 2)
        data = r.json()["data"]
        assert (data["version"], data["content"], data["size_bytes"]) == (2, "second", 6)

    def test_unknown_version_is_404(self, monkeypatch):
        skill = _skill()
        monkeypatch.setattr(SkillRepository, "get_skill", AsyncMock(return_value=skill))
        monkeypatch.setattr(SkillRepository, "get_version", AsyncMock(return_value=None))
        assert _client().get(f"/skills/{skill.id}/versions/9", headers=_headers()).status_code == 404


# ── skills in the agent version and the resolved agent ──────────────────────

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


def _agent(tenant=TENANT_A):
    return SimpleNamespace(id=uuid.uuid4(), tenant_id=tenant, name="helper", status="active",
                           visibility="private", created_at=NOW, updated_at=NOW)


def _agent_version(agent, status="published"):
    return SimpleNamespace(
        id=uuid.uuid4(), agent_id=agent.id, version=3, spec=SPEC, model_service_id="svc-llm", spec_hash="a" * 64,
        status=status, published_at=NOW, published_by=None, created_at=NOW, updated_at=NOW,
        supports_tools=True, supports_parallel_tool_calls=False,
    )


def _binding(av, sv, name, pin_latest=False):
    return SimpleNamespace(agent_version_id=av.id, skill_version_id=sv.id, skill_name=name, pin_latest=pin_latest)


class TestResolvedAgentSkills:
    def _setup(self, monkeypatch, rows):
        agent = _agent()
        av = _agent_version(agent)
        monkeypatch.setattr(AgentRepository, "get_agent", AsyncMock(return_value=agent))
        monkeypatch.setattr(AgentRepository, "latest_published_version", AsyncMock(return_value=av))
        monkeypatch.setattr(AgentRepository, "get_bindings", AsyncMock(return_value=[]))
        monkeypatch.setattr(ToolRepository, "tools_by_id", AsyncMock(return_value={}))
        monkeypatch.setattr(AgentRepository, "model_service_capability", AsyncMock(return_value=None))
        monkeypatch.setattr(
            AgentRepository, "get_skill_bindings",
            AsyncMock(return_value=[(_binding(av, sv, skill.name), sv, skill) for skill, sv in rows]),
        )
        return agent

    def _resolve(self, agent):
        return _client().get(
            f"/internal/agents/{agent.id}/resolved", params={"tenant_id": TENANT_A},
            headers={"X-Internal-Service-Token": "tok"},
        )

    def test_skills_carry_name_description_and_content(self, monkeypatch):
        a, b = _skill(name="alpha"), _skill(name="beta", tenant=None)
        agent = self._setup(monkeypatch, [
            (a, _version(a, description="Alpha does x.", content="# Alpha\nsteps")),
            (b, _version(b, status="deprecated", description="Beta does y.", content="# Beta")),
        ])
        r = self._resolve(agent)
        assert r.status_code == 200
        assert r.json()["skills"] == [
            {"name": "alpha", "description": "Alpha does x.", "content": "# Alpha\nsteps"},
            {"name": "beta", "description": "Beta does y.", "content": "# Beta"},  # deprecated still resolves
        ]

    def test_retired_skills_and_versions_are_left_out(self, monkeypatch):
        live, gone, old = _skill(name="live"), _skill(name="gone", status="retired"), _skill(name="old")
        agent = self._setup(monkeypatch, [
            (live, _version(live)), (gone, _version(gone)), (old, _version(old, status="retired")),
        ])
        assert [s["name"] for s in self._resolve(agent).json()["skills"]] == ["live"]

    def test_no_skills_is_an_empty_list(self, monkeypatch):
        assert self._resolve(self._setup(monkeypatch, [])).json()["skills"] == []

    def test_content_is_not_in_public_agent_responses(self, monkeypatch):
        from app.registry.services import agent_service

        agent = _agent()
        av = _agent_version(agent, status="draft")
        sk = _skill(name="alpha")
        sv = _version(sk, content="SECRET-BODY")
        monkeypatch.setattr(AgentRepository, "get_bindings", AsyncMock(return_value=[]))
        monkeypatch.setattr(
            AgentRepository, "get_skill_bindings", AsyncMock(return_value=[(_binding(av, sv, "alpha", True), sv, sk)])
        )
        import asyncio

        monkeypatch.setattr(SkillRepository, "latest_published_version", AsyncMock(return_value=None))
        item = asyncio.run(agent_service._version_item(MagicMock(), AgentRepository(MagicMock()), av))
        dumped = item.model_dump_json()
        assert "SECRET-BODY" not in dumped
        assert "content" not in item.skills[0].model_dump()
        assert item.skills[0].model_dump() == {
            "skill_id": sk.id, "skill_version_id": sv.id, "name": "alpha", "version": 1, "pin_latest": True,
        }

    def test_pin_latest_binding_shows_the_latest_published_version(self, monkeypatch):
        import asyncio

        from app.registry.services import agent_service

        agent = _agent()
        av = _agent_version(agent, status="draft")
        sk = _skill(name="alpha")
        v1, v2 = _version(sk, version=1), _version(sk, version=2)
        monkeypatch.setattr(AgentRepository, "get_bindings", AsyncMock(return_value=[]))
        monkeypatch.setattr(
            AgentRepository,
            "get_skill_bindings",
            AsyncMock(return_value=[(_binding(av, v1, "alpha", True), v1, sk), (_binding(av, v1, "beta", False), v1, sk)]),
        )
        monkeypatch.setattr(SkillRepository, "latest_published_version", AsyncMock(return_value=v2))
        item = asyncio.run(agent_service._version_item(MagicMock(), AgentRepository(MagicMock()), av))
        pinned, explicit = item.skills
        assert (pinned.version, pinned.skill_version_id, pinned.pin_latest) == (2, v2.id, True)
        assert (explicit.version, explicit.skill_version_id) == (1, v1.id)
