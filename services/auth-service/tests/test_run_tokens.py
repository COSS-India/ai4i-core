"""Agent run tokens: internal mint/revoke endpoints and the /auth/validate run path.

Real RS256 signing + JWTVerifier, real CacheService/APIKeyService over an
in-memory Redis stand-in; only the DB-backed key lookup at mint and the
inference-type catalogue are stubbed.
"""
import time
from contextlib import asynccontextmanager
from datetime import datetime, timedelta, timezone
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock, patch
from uuid import uuid4

import jwt
import pytest
from cryptography.hazmat.primitives import serialization
from cryptography.hazmat.primitives.asymmetric import rsa
from fastapi import FastAPI
from fastapi.testclient import TestClient
from pydantic import SecretStr

from app.core.config import settings
from app.core.constants import RUN_TOKEN_MAX_TTL_SECONDS
from app.core.jwt_verifier import JWTVerifier
from app.core.redis import get_redis
from app.core.security import RSAKeyPair, key_manager
from app.dependencies.services import get_api_key_service, get_cache_service
from app.routes.internal import router as internal_router
from app.routes.validation import router as validation_router
from app.services.cache_service import CacheService
from app.services.token_service import TokenService

SECRET = "s3cret-internal"
API_KEY_VALUE = "ab" * 16
TENANT_ID = 1
APP_ID = 7
API_KEY_ID = 12
CHAT = ("POST", "/api/v1/chat/completions")


class FakeRedis:
    """The subset of redis.asyncio (decode_responses=True) these paths use."""

    def __init__(self) -> None:
        self.kv: dict[str, str] = {}
        self.ttl: dict[str, int] = {}
        self.hashes: dict[str, dict[str, str]] = {}

    async def get(self, key):
        return self.kv.get(key)

    async def set(self, key, value):
        self.kv[key] = str(value)
        self.ttl.pop(key, None)

    async def setex(self, key, ttl, value):
        self.kv[key] = str(value)
        self.ttl[key] = ttl

    async def delete(self, *keys):
        for key in keys:
            self.kv.pop(key, None)
            self.hashes.pop(key, None)

    async def exists(self, *keys):
        return sum(1 for k in keys if k in self.kv or k in self.hashes)

    async def hgetall(self, key):
        return dict(self.hashes.get(key, {}))

    async def hmget(self, key, *fields):
        h = self.hashes.get(key, {})
        return [h.get(f) for f in fields]


@pytest.fixture
def signing_key(monkeypatch):
    private_key = rsa.generate_private_key(public_exponent=65537, key_size=2048)
    pair = RSAKeyPair(kid="key_test", private_key=private_key, public_key=private_key.public_key())
    monkeypatch.setattr(key_manager, "_keys", [pair])
    monkeypatch.setattr(key_manager, "_keys_by_kid", {"key_test": pair})
    monkeypatch.setattr(key_manager, "_active_index", 0)
    verifier = JWTVerifier(issuer=settings.jwt_issuer, audience=settings.jwt_audience)
    verifier.load_public_key(
        "key_test",
        pair.public_key.public_bytes(
            encoding=serialization.Encoding.PEM,
            format=serialization.PublicFormat.SubjectPublicKeyInfo,
        ),
    )
    with patch("app.routes.validation.get_jwt_verifier", return_value=verifier):
        yield pair


@pytest.fixture
def redis():
    r = FakeRedis()
    r.hashes[f"auth:apikey:{API_KEY_VALUE}"] = {
        "id": str(API_KEY_ID),
        "application_id": str(APP_ID),
        "tenant_id": str(TENANT_ID),
        "permissions": "[1]",
        "user_id": "",
    }
    return r


@pytest.fixture
def api_keys():
    svc = SimpleNamespace()
    svc.get_by_id_for_scope = AsyncMock(
        side_effect=lambda key_id, tenant_id: SimpleNamespace(
            api_key=API_KEY_VALUE,
            is_active=True,
            is_expired=lambda: False,
            application_id=APP_ID,
        )
        if (key_id, tenant_id) == (API_KEY_ID, TENANT_ID)
        else None
    )
    return svc


@pytest.fixture
def client(signing_key, redis, api_keys, monkeypatch):
    monkeypatch.setattr(settings, "internal_service_shared_secret", SecretStr(SECRET))
    app = FastAPI()
    app.include_router(internal_router, prefix="/internal")
    app.include_router(validation_router, prefix="/api/v1")

    async def _redis():
        yield redis

    app.dependency_overrides[get_redis] = _redis
    app.dependency_overrides[get_cache_service] = lambda: CacheService(redis)
    app.dependency_overrides[get_api_key_service] = lambda: api_keys
    with patch("app.routes.validation._resolve_service", AsyncMock(return_value=None)):
        yield TestClient(app)


def _mint_body(**overrides) -> dict:
    body = {
        "tenant_id": TENANT_ID,
        "user_id": str(uuid4()),
        "application_id": APP_ID,
        "api_key_id": None,
        "tier_id": None,
        "agent_id": str(uuid4()),
        "agent_name": "usage-helper",
        "agent_version_id": str(uuid4()),
        "run_id": str(uuid4()),
        "run_created_at": datetime.now(timezone.utc).isoformat(),
        "ttl_seconds": 360,
    }
    body.update(overrides)
    return body


def _mint(client, **overrides):
    body = _mint_body(**overrides)
    resp = client.post("/internal/run-tokens", json=body, headers={"X-Internal-Service-Token": SECRET})
    return resp, body


def _validate(client, token, route=CHAT):
    method, uri = route
    return client.get(
        "/api/v1/auth/validate",
        headers={
            "Authorization": f"Bearer {token}",
            "X-Original-Method": method,
            "X-Original-URI": uri,
        },
    )


class TestMint:
    def test_claims(self, client, signing_key):
        resp, body = _mint(client, tier_id="tier-1")
        assert resp.status_code == 200
        token = resp.json()["token"]
        assert jwt.get_unverified_header(token)["kid"] == "key_test"
        claims = jwt.decode(token, options={"verify_signature": False})
        assert claims["type"] == "run"
        assert claims["iss"] == settings.jwt_issuer
        assert claims["sub"] == f"agent:{body['agent_id']}"
        assert claims["permission_ids"] == []
        for name in ("tenant_id", "user_id", "application_id", "api_key_id", "tier_id",
                     "agent_id", "agent_name", "agent_version_id", "run_id"):
            assert claims[name] == body[name]
        assert claims["jti"]
        assert claims["iat"]
        expires_at = datetime.fromisoformat(resp.json()["expires_at"].replace("Z", "+00:00"))
        assert int(expires_at.timestamp()) == claims["exp"]

    @pytest.mark.parametrize("name", ["", "-lead", "has space", "a\r\nX-Evil: 1", "x" * 65])
    def test_agent_name_must_be_a_registry_name(self, client, name):
        # It becomes the X-Agent-Name header: nothing outside the registry's name rule.
        resp, _ = _mint(client, agent_name=name)
        assert resp.status_code == 422

    def test_a_token_needs_a_user_or_an_api_key(self, client):
        # Neither: the token would skip the logout check and never be billed.
        resp, _ = _mint(client, user_id=None, api_key_id=None)
        assert resp.status_code == 422

    def test_a_ttl_over_the_cap_is_refused_not_cut(self, client):
        # A cut lifetime would expire the token mid-run with nothing pointing at the cause.
        resp, _ = _mint(client, ttl_seconds=RUN_TOKEN_MAX_TTL_SECONDS + 1)
        assert resp.status_code == 422

    def test_ttl_up_to_the_cap_is_kept(self, client):
        resp, _ = _mint(client, ttl_seconds=RUN_TOKEN_MAX_TTL_SECONDS)
        claims = jwt.decode(resp.json()["token"], options={"verify_signature": False})
        assert RUN_TOKEN_MAX_TTL_SECONDS - 1 <= claims["exp"] - claims["iat"] <= RUN_TOKEN_MAX_TTL_SECONDS

    @pytest.mark.parametrize("headers", [{}, {"X-Internal-Service-Token": "wrong"}])
    def test_missing_or_wrong_internal_token_403(self, client, headers):
        resp = client.post("/internal/run-tokens", json=_mint_body(), headers=headers)
        assert resp.status_code == 403

    def test_unset_secret_fails_closed(self, client, monkeypatch):
        monkeypatch.setattr(settings, "internal_service_shared_secret", None)
        resp = client.post("/internal/run-tokens", json=_mint_body(), headers={"X-Internal-Service-Token": ""})
        assert resp.status_code == 403

    @pytest.mark.parametrize(
        "method,path",
        [("post", "/internal/runs/r1/revoke"), ("post", "/internal/agents/a1/revoke"),
         ("delete", "/internal/agents/a1/revoke")],
    )
    def test_revoke_endpoints_gated(self, client, method, path):
        resp = getattr(client, method)(path, headers={"X-Internal-Service-Token": "wrong"})
        assert resp.status_code == 403

    def test_api_key_of_other_tenant_rejected(self, client):
        resp, _ = _mint(client, tenant_id=2, api_key_id=API_KEY_ID)
        assert resp.status_code == 400


class TestValidate:
    def test_allowed_route_200_with_headers(self, client, redis):
        resp, body = _mint(client, api_key_id=API_KEY_ID, tier_id="tier-1")
        r = _validate(client, resp.json()["token"], ("POST", "/api/v1/chat/completions?stream=true"))
        assert r.status_code == 200, r.text
        h = r.headers
        assert h["X-User-ID"] == body["user_id"]
        assert h["X-Tenant-ID"] == str(TENANT_ID)
        assert h["X-Tenant-Name"]
        assert h["X-Application-ID"] == str(APP_ID)
        assert h["X-API-Key-ID"] == str(API_KEY_ID)
        assert h["X-Tier-ID"] == "tier-1"
        assert h["X-Auth-Type"] == "run"
        assert h["X-Permission-IDS"] == "[]"
        assert h["X-Agent-ID"] == body["agent_id"]
        assert h["X-Agent-Name"] == body["agent_name"]
        assert h["X-Agent-Version-ID"] == body["agent_version_id"]
        assert h["X-Run-ID"] == body["run_id"]
        assert h["X-Rate-Limit"] == str(settings.run_rate_limit) == "120"
        assert r.json()["token_type"] == "run"

    def test_no_api_key_run_allowed(self, client):
        resp, _ = _mint(client)
        r = _validate(client, resp.json()["token"], ("POST", "/internal/v1/tool-calls"))
        assert r.status_code == 200
        # Sent empty, so the gateway overwrites any X-API-Key-ID the client sent.
        assert r.headers["X-API-Key-ID"] == ""

    @pytest.mark.parametrize(
        "route", [("GET", "/api/v1/chat/completions"), ("POST", "/api/v1/auth/api-keys"),
                  ("POST", "/api/v1/chat/completions/extra")],
    )
    def test_disallowed_route_403(self, client, route):
        resp, _ = _mint(client)
        r = _validate(client, resp.json()["token"], route)
        assert r.status_code == 403
        assert r.json()["error"] == "INSUFFICIENT_PERMISSIONS"

    def test_missing_original_headers_403(self, client):
        resp, _ = _mint(client)
        r = client.get("/api/v1/auth/validate", headers={"Authorization": f"Bearer {resp.json()['token']}"})
        assert r.status_code == 403

    def test_revoked_run_401(self, client, redis):
        resp, body = _mint(client)
        assert client.post(f"/internal/runs/{body['run_id']}/revoke",
                           headers={"X-Internal-Service-Token": SECRET}).status_code == 204
        assert redis.ttl[f"run:revoked:{body['run_id']}"] == 900
        assert _validate(client, resp.json()["token"]).status_code == 401

    def test_revoked_agent_401_and_unrevoke(self, client, redis):
        resp, body = _mint(client)
        token = resp.json()["token"]
        path = f"/internal/agents/{body['agent_id']}/revoke"
        assert client.post(path, headers={"X-Internal-Service-Token": SECRET}).status_code == 204
        assert f"agent:revoked:{body['agent_id']}" not in redis.ttl
        assert _validate(client, token).status_code == 401
        assert client.delete(path, headers={"X-Internal-Service-Token": SECRET}).status_code == 204
        assert _validate(client, token).status_code == 200

    def test_expired_401(self, client, signing_key):
        token, _ = TokenService().create_run_token(
            tenant_id=TENANT_ID, user_id=None, application_id=None, api_key_id=None, tier_id=None,
            agent_id=str(uuid4()), agent_name="usage-helper", agent_version_id=str(uuid4()), run_id=str(uuid4()),
            run_created_at=datetime.now(timezone.utc), ttl_seconds=-10,
        )
        assert _validate(client, token).status_code == 401

    def test_global_logout_revokes_run_token(self, client, redis):
        resp, body = _mint(client)
        claims = jwt.decode(resp.json()["token"], options={"verify_signature": False})
        redis.kv[f"auth:logout:{body['user_id']}"] = str(claims["iat"] + 1)
        assert _validate(client, resp.json()["token"]).status_code == 401

    def test_logout_after_run_start_refuses_a_reminted_token(self, client, redis):
        started = datetime.now(timezone.utc) - timedelta(seconds=60)
        body = _mint_body(run_created_at=started.isoformat())
        redis.kv[f"auth:logout:{body['user_id']}"] = str(started.timestamp() + 30)
        r = client.post("/internal/run-tokens", json=body, headers={"X-Internal-Service-Token": SECRET})
        assert r.status_code == 401

    def test_token_minted_after_logout_is_refused_at_validate(self, client, redis, signing_key):
        started = datetime.now(timezone.utc) - timedelta(seconds=60)
        user = str(uuid4())
        token, _ = TokenService().create_run_token(
            tenant_id=TENANT_ID, user_id=user, application_id=None, api_key_id=None, tier_id=None,
            agent_id=str(uuid4()), agent_name="usage-helper", agent_version_id=str(uuid4()), run_id=str(uuid4()),
            run_created_at=started, ttl_seconds=300,
        )
        # Logged out after the run began but before this token was minted (iat = now).
        redis.kv[f"auth:logout:{user}"] = str(started.timestamp() + 30)
        assert _validate(client, token).status_code == 401

    def test_logout_before_run_start_does_not_affect_the_run(self, client, redis):
        body = _mint_body()
        redis.kv[f"auth:logout:{body['user_id']}"] = str(datetime.now(timezone.utc).timestamp() - 3600)
        r = client.post("/internal/run-tokens", json=body, headers={"X-Internal-Service-Token": SECRET})
        assert r.status_code == 200
        assert _validate(client, r.json()["token"]).status_code == 200

    def test_logout_of_key_creator_does_not_end_api_key_run(self, client, redis):
        resp, body = _mint(client, api_key_id=API_KEY_ID)
        claims = jwt.decode(resp.json()["token"], options={"verify_signature": False})
        redis.kv[f"auth:logout:{body['user_id']}"] = str(claims["iat"] + 1)
        assert _validate(client, resp.json()["token"]).status_code == 200

    def test_evicted_run_key_mapping_is_restored_from_db(self, client, redis):
        resp, _ = _mint(client, api_key_id=API_KEY_ID)
        claims = jwt.decode(resp.json()["token"], options={"verify_signature": False})
        redis.kv.pop(f"auth:run:apikey:{claims['run_id']}", None)
        db_key = MagicMock(api_key=API_KEY_VALUE)
        repo = MagicMock(get_by_id=AsyncMock(return_value=db_key))

        @asynccontextmanager
        async def _session():
            yield MagicMock()

        with patch("app.services.api_key_service._open_db_session", _session), \
                patch("app.services.api_key_service.APIKeyRepository", return_value=repo):
            assert _validate(client, resp.json()["token"]).status_code == 200
        repo.get_by_id.assert_awaited_once_with(API_KEY_ID)
        assert redis.kv[f"auth:run:apikey:{claims['run_id']}"] == API_KEY_VALUE

    def test_run_cannot_reach_a_route_its_api_key_cannot(self, client, redis):
        resp, _ = _mint(client, api_key_id=API_KEY_ID)
        with patch("app.routes.validation._check_endpoint_permission", return_value=False):
            r = _validate(client, resp.json()["token"])
        assert r.status_code == 403

    def test_budget_exhausted_propagates_429(self, client, redis):
        resp, _ = _mint(client, api_key_id=API_KEY_ID)
        redis.hashes[f"auth:apikey:{API_KEY_VALUE}"]["budget-exhausted"] = "1"
        r = _validate(client, resp.json()["token"])
        assert r.status_code == 429
        assert r.json()["error"] == "BUDGET_EXHAUSTED"

    @staticmethod
    def _db_key(value):
        repo = MagicMock(get_by_id=AsyncMock(return_value=MagicMock(api_key=value)))

        @asynccontextmanager
        async def _session():
            yield MagicMock()

        return (patch("app.services.api_key_service._open_db_session", _session),
                patch("app.services.api_key_service.APIKeyRepository", return_value=repo))

    def test_revoked_api_key_kills_run(self, client, redis):
        resp, _ = _mint(client, api_key_id=API_KEY_ID)
        redis.hashes[f"auth:apikey:{API_KEY_VALUE}"] = {"is_already_invalid": "1"}
        p1, p2 = self._db_key(API_KEY_VALUE)  # the key still has that value: genuinely revoked
        with p1, p2:
            assert _validate(client, resp.json()["token"]).status_code == 401

    def test_rotated_api_key_keeps_the_run_going(self, client, redis):
        resp, _ = _mint(client, api_key_id=API_KEY_ID)
        claims = jwt.decode(resp.json()["token"], options={"verify_signature": False})
        new_value = "cd" * 16
        redis.hashes[f"auth:apikey:{new_value}"] = dict(redis.hashes[f"auth:apikey:{API_KEY_VALUE}"])
        redis.hashes[f"auth:apikey:{API_KEY_VALUE}"] = {"is_already_invalid": "1"}  # old value expired
        p1, p2 = self._db_key(new_value)
        with p1, p2:
            assert _validate(client, resp.json()["token"]).status_code == 200
        assert redis.kv[f"auth:run:apikey:{claims['run_id']}"] == new_value

    def test_api_key_run_reports_the_keys_current_tier(self, client, redis):
        resp, _ = _mint(client, api_key_id=API_KEY_ID, tier_id="tier-at-mint")
        redis.hashes[f"auth:apikey:{API_KEY_VALUE}"]["tier_id"] = "tier-now"
        with patch("app.routes.validation.tier_lookup.get_tier", AsyncMock(return_value=("ACTIVE", None))):
            r = _validate(client, resp.json()["token"])
        assert r.status_code == 200
        assert r.headers["X-Tier-ID"] == "tier-now"

    def test_run_token_never_takes_access_path(self, client):
        """Run tokens carry no permission_ids and are dispatched before the
        access-token path, so a non-allowlisted route stays closed even if
        it's public to access tokens with permissions."""
        resp, _ = _mint(client)
        with patch("app.routes.validation._check_endpoint_permission", return_value=True):
            r = _validate(client, resp.json()["token"], ("GET", "/api/v1/auth/me"))
        assert r.status_code == 403


@pytest.mark.asyncio
class TestLogoutTtlCoversRunTokens:
    async def test_revoke_all_sessions_ttl_at_least_run_token_lifetime(self, monkeypatch):
        monkeypatch.setattr(settings, "access_token_expire_minutes", 5)
        r = FakeRedis()
        await CacheService(r).revoke_all_sessions("u1")
        assert r.ttl["auth:logout:u1"] == 900
        assert abs(float(r.kv["auth:logout:u1"]) - time.time()) < 5
