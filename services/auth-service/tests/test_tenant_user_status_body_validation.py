"""PATCH /auth/tenants/{tenant_id}/users/{user_id}/status must 422 on a bad body.

`is_active` was previously `Optional[StrictBool] = None`, so an empty `{}`
body passed Pydantic validation and reached the service layer with
`is_active=None`. That value then hit the `users.is_active` column's NOT NULL
constraint, surfacing as an uncaught 500 instead of a 422 naming the missing
field. `is_active` is now required.
"""

from unittest.mock import MagicMock
from uuid import uuid4

from fastapi import FastAPI
from fastapi.testclient import TestClient


def _client(svc=None) -> TestClient:
    from app.core.exceptions import register_exception_handlers
    from app.dependencies.auth import get_current_user
    from app.dependencies.services import get_tenant_service
    from app.routes import tenants as tenant_routes

    app = FastAPI()
    register_exception_handlers(app)
    app.include_router(tenant_routes.router)
    app.dependency_overrides[get_current_user] = lambda: MagicMock(id=uuid4(), tenant_id=1)
    app.dependency_overrides[get_tenant_service] = lambda: svc or MagicMock()
    return TestClient(app)


def test_empty_body_returns_422_naming_is_active():
    svc = MagicMock()
    client = _client(svc)

    response = client.patch(f"/auth/tenants/1/users/{uuid4()}/status", json={})

    assert response.status_code == 422, response.text
    errors = response.json()["detail"]
    assert any(err["loc"][-1] == "is_active" for err in errors)
    svc.update_tenant_user_status.assert_not_called()


def test_missing_body_returns_422_not_500():
    svc = MagicMock()
    client = _client(svc)

    response = client.patch(f"/auth/tenants/1/users/{uuid4()}/status")

    assert response.status_code == 422, response.text
    svc.update_tenant_user_status.assert_not_called()


def test_wrong_type_for_is_active_returns_422():
    svc = MagicMock()
    client = _client(svc)

    response = client.patch(
        f"/auth/tenants/1/users/{uuid4()}/status", json={"is_active": "yes"}
    )

    assert response.status_code == 422, response.text
    svc.update_tenant_user_status.assert_not_called()
