"""POST /api/v1/responses in api_permissions.json: mapped to asr.inference OR
tts.inference (the task comes from the request body's model), so a caller
with no token gets 401 rather than passing /validate as a public endpoint,
and a caller holding either permission gets through to inference-service,
which enforces the exact one."""
from __future__ import annotations

import json
import pathlib
from unittest.mock import MagicMock

import pytest

from app.core.exceptions import AuthenticationRequiredError
from app.core.permission_checker import (
    get_global_endpoint_permission_map,
    parse_required_permission,
    permission_checker,
    set_global_endpoint_permission_map,
)
from app.routes.validation import _check_endpoint_permission, _validate_anonymous

_JSON = pathlib.Path(__file__).resolve().parents[1] / "api_permissions.json"
_ASR, _TTS, _NMT = 61, 62, 60


@pytest.fixture(autouse=True)
def real_permission_map():
    """Load the shipped api_permissions.json the way main.py does."""
    saved = get_global_endpoint_permission_map()
    mappings = json.loads(_JSON.read_text())["apiMappings"]
    set_global_endpoint_permission_map(
        {m["endpoint"]: parse_required_permission(m["permissionRequired"]) for m in mappings}
    )
    yield
    set_global_endpoint_permission_map(saved)


def _request(uri: str, method: str = "POST") -> MagicMock:
    request = MagicMock()
    request.headers = {"X-Original-Method": method, "X-Original-URI": uri}
    return request


def test_responses_requires_asr_or_tts_inference():
    assert permission_checker.get_required_permission("POST", "/api/v1/responses") == (_ASR, _TTS)


def test_anonymous_responses_is_401_not_public():
    request = _request("/api/v1/responses")
    with pytest.raises(AuthenticationRequiredError):
        _validate_anonymous(request)


@pytest.mark.parametrize("ids, allowed", [
    ([_ASR], True),
    ([_TTS], True),
    ([_ASR, _TTS], True),
    ([_NMT], False),
    ([], False),
])
def test_either_permission_passes_the_gateway(ids, allowed):
    assert _check_endpoint_permission(_request("/api/v1/responses"), ids) is allowed


def test_query_string_is_ignored():
    request = _request("/api/v1/responses?x=1")
    with pytest.raises(AuthenticationRequiredError):
        _validate_anonymous(request)


@pytest.mark.parametrize("uri, ids, allowed", [
    ("/api/v1/audio/speech", [_TTS], True),
    ("/api/v1/audio/speech", [_ASR], False),
    ("/api/v1/audio/transcriptions", [_ASR], True),
    ("/api/v1/audio/transcriptions", [_TTS], False),
])
def test_single_permission_endpoints_unchanged(uri, ids, allowed):
    assert _check_endpoint_permission(_request(uri), ids) is allowed


def test_parse_required_permission():
    assert parse_required_permission(62) == 62
    assert parse_required_permission("62") == 62
    assert parse_required_permission([61, "62"]) == (61, 62)
    with pytest.raises(ValueError):
        parse_required_permission([])
