"""
Shared building-block schemas used by both Model and Service domains.
"""

import re
from typing import Any, Dict, Generic, List, Optional, TypeVar
from pydantic import BaseModel, ConfigDict, Field, field_validator

from ai4i_core.exceptions import ErrorDetail
from app.schemas.base import BaseSchema
from app.schemas.enums.model_management import (
    LicenseEnum,
    OAuthProviderEnum,
    SupportedLanguagesEnum,
    SupportedScriptsEnum,
    TaskTypeEnum,
)

_T = TypeVar("_T")


class SuccessResponse(BaseModel, Generic[_T]):
    success: bool
    data: _T


class SuccessResponseWithMeta(SuccessResponse):
    """``SuccessResponse`` plus a ``meta`` sibling — ``{"success": true, "data": ..., "meta": ...}``.

    Route response classes override both ``data`` and ``meta`` directly with
    concrete types, the same way plain ``SuccessResponse`` subclasses override
    only ``data``.
    """

    meta: Any


# ── Error envelope (shared across all platform-core domains) ────────────────


_ERROR_RESPONSE_EXAMPLE = {
    "detail": {
        "message": "The requested resource could not be found.",
        "code": "NOT_FOUND",
        "timestamp": 1735689600.0,
    }
}


class ErrorResponse(BaseModel):
    """Wire format of platform-core errors: ``{"detail": {code, message, timestamp}}``.

    Reuses ai4i_core's ``ErrorDetail`` (``code``/``timestamp`` optional, defaulted)
    rather than a narrower local copy — the shared handlers in
    ``ai4i_core.exceptions.handlers`` don't always populate every field (e.g. a
    raw ``HTTPException(detail={"code", "message"})`` never gets a timestamp).
    """

    model_config = ConfigDict(json_schema_extra={"examples": [_ERROR_RESPONSE_EXAMPLE]})

    detail: ErrorDetail


_ERROR_DESCRIPTIONS = {
    400: "Bad request.",
    401: "Not authenticated.",
    403: "Not authorized.",
    404: "Not found.",
    409: "Conflict.",
    413: "Payload too large.",
    415: "Unsupported media type.",
    429: "Rate limit exceeded.",
    503: "Service unavailable.",
}


def error_responses(*status_codes: int) -> Dict[int, Dict[str, Any]]:
    """Attach the common ``ErrorResponse`` schema to the given HTTP statuses.

    422 is deliberately never accepted here: FastAPI's own request-validation
    handler returns ``{"detail": [...]}`` (a list), while the app-level
    ``ValidationError`` handler returns ``{"detail": {code, message, timestamp}}``
    (an object) — two different shapes under the same status code, so no single
    model can document it correctly. Let FastAPI's default 422 entry stand.
    """
    return {
        code: {"model": ErrorResponse, "description": _ERROR_DESCRIPTIONS[code]}
        for code in status_codes
    }


# ── Small reusable envelope pieces (``data``/``meta`` shapes shared by CRUD routes) ──


class MessageMeta(BaseModel):
    """``meta`` shape for envelopes that only confirm an action: ``{"message": "..."}``."""

    message: str


class TotalMeta(BaseModel):
    """``meta`` shape for unpaginated list envelopes: ``{"total": N}``."""

    total: int


class DeletedIdData(BaseModel):
    """``data`` shape returned after a delete: ``{"id": ...}``."""

    id: int


# ── Shared regex for entity name format: alphanumeric, hyphen, slash ──
_NAME_PATTERN = re.compile(r"^[a-zA-Z0-9/-]+$")


def validate_entity_name(value: str, *, field: str = "name") -> str:
    """Common validator for model/service names."""
    if not value:
        raise ValueError(f"{field} is required")
    if not _NAME_PATTERN.match(value):
        raise ValueError(
            f"{field} must contain only alphanumeric characters, hyphens (-), "
            f"and forward slashes (/). Example: 'ai4bharat/indictrans-gpu'. "
            f"Got: '{value}'"
        )
    return value


class TaskSpec(BaseSchema):
    """Strict task type — used on input."""

    type: TaskTypeEnum = Field(
        ...,
        description="Required. The category of task this model performs.",
    )

    @field_validator("type", mode="before")
    @classmethod
    def normalize_task_type(cls, v: Any) -> Any:
        if isinstance(v, TaskTypeEnum):
            return v.value
        if isinstance(v, str):
            v_normalized = v.lower()
            for member in TaskTypeEnum:
                if member.value.lower() == v_normalized:
                    return member.value
            valid = [m.value for m in TaskTypeEnum]
            raise ValueError(f"Invalid task type '{v}'. Valid types: {', '.join(valid)}")
        return v


class TaskSpecLenient(BaseSchema):
    """Lenient task type for response paths — tolerates legacy/invalid values in DB."""

    type: str

    @field_validator("type", mode="before")
    @classmethod
    def normalize_task_type(cls, v: Any) -> Any:
        if isinstance(v, TaskTypeEnum):
            return v.value
        if isinstance(v, str):
            v_normalized = v.lower()
            for member in TaskTypeEnum:
                if member.value.lower() == v_normalized:
                    return member.value
            return v
        return v


# A `schema`/`inferenceEndPoint.schema` entry's `taskType` may legitimately
# use either our own TaskTypeEnum values or ULCA's own discriminator
# vocabulary where the two differ (nmt vs translation, language-detection
# vs txt-lang-detection). Shared by Model's `schema` validator and Service's
# `inferenceEndPoint.schema` validator so the recognized set can't drift
# between the two independently-maintained copies.
INFERENCE_SCHEMA_TASK_TYPES = {m.value for m in TaskTypeEnum} | {"translation", "txt-lang-detection"}


def is_recognized_schema_task_type(task_type: Any) -> bool:
    """True if `task_type` is a recognized value for a schema entry's
    `taskType` — see INFERENCE_SCHEMA_TASK_TYPES above."""
    return task_type in INFERENCE_SCHEMA_TASK_TYPES


# Mirrors inference-service's SUPPORTED_TRITON_DTYPES
# (services/base/config_mapper.py) — the set of Triton datatypes its
# GenericTritonMapper accepts for adapterConfig input/output tensors. Kept
# here so Model creation can reject an unsupported dtype before it reaches a
# real inference call, where it currently only surfaces as a RuntimeError.
SUPPORTED_TRITON_DTYPES = {
    "BOOL",
    "BYTES",
    "FP16",
    "FP32",
    "FP64",
    "INT8",
    "INT16",
    "INT32",
    "INT64",
    "UINT8",
    "UINT16",
    "UINT32",
    "UINT64",
}

# Mirrors inference-service's SUPPORTED_OUTPUT_TRANSFORMS and _RESPONSE_KEY_RE
# (services/base/config_mapper.py) — GenericTritonMapper rejects an output
# tensor whose `transform` (or any step of a transform chain) is outside this
# set, or whose `response_key` isn't 'output[]' / 'output[].<key>', but only
# at call time as a RuntimeError. Kept here so Model creation catches both.
SUPPORTED_OUTPUT_TRANSFORMS = {"json_parse", "base64_encode", "unwrap_scalar", "wrap_list"}
RESPONSE_KEY_RE = re.compile(r"output\[\](?:\.(\w+))?$")


# Same equivalence used on both sides of a `taskType` comparison: a model's
# own `task.type` (or a service's) vs. a `schema` entry's `taskType`. Shared
# by Model.schema and Service.inferenceEndPoint.schema so a mismatch (e.g. an
# `asr` model shipping an `nmt` schema) is caught once, consistently, instead
# of each domain maintaining its own copy that can drift apart.
TASK_TYPE_SCHEMA_EQUIVALENTS: Dict[str, set] = {
    "nmt": {"nmt", "translation"},
    "translation": {"nmt", "translation"},
    "language-detection": {"language-detection", "txt-lang-detection"},
    "txt-lang-detection": {"language-detection", "txt-lang-detection"},
}


def schema_matches_task_type(
    task_type: Optional[str], schema_entries: Optional[List[Dict[str, Any]]]
) -> bool:
    """True if at least one `schema` entry's taskType is ULCA-equivalent to
    `task_type`. With nothing to compare (`task_type`/`schema_entries` not
    yet known) this returns True — callers decide separately whether either
    side is required at all; this only catches an outright mismatch when
    both are present."""
    if not task_type or not schema_entries:
        return True
    equivalents = TASK_TYPE_SCHEMA_EQUIVALENTS.get(task_type, {task_type})
    return any(entry.get("taskType") in equivalents for entry in schema_entries)


# ── Inference endpoint supporting types ──


class InferenceApiKey(BaseModel):
    """Auth header expected by the model's callback URL."""

    model_config = ConfigDict(from_attributes=True, populate_by_name=True, extra="ignore")

    name: str = Field(
        default="Authorization",
        description="Header name the callback URL expects the API key under. Defaults to 'Authorization'.",
    )
    value: str = Field(..., description="The API key/token value sent in that header.")


class AsyncApiDetails(BaseModel):
    """Polling details for async inference (ULCA AsyncApiDetails)."""

    model_config = ConfigDict(from_attributes=True, populate_by_name=True, extra="ignore")

    pollingUrl: str = Field(..., description="Required. Endpoint to poll for async inference status.")
    pollInterval: int = Field(..., description="Required. Polling interval in milliseconds.")
    asyncApiSchema: Optional[Dict[str, Any]] = Field(
        None, description="Optional. Task-specific async request/response schema."
    )
    asyncApiPollingSchema: Optional[Dict[str, Any]] = Field(
        None, description="Optional. Task-specific polling response schema."
    )


# ── Submitter / team ──


class OAuthId(BaseSchema):
    """OAuth identity of a contributor/submitter (ULCA ``OAuthIdentity``)."""

    identifier: Optional[str] = Field(None, description="Optional. System identifier for the contributor.")
    oauthId: Optional[str] = Field(None, description="Optional. Social/OAuth identifier returned after auth.")
    provider: Optional[OAuthProviderEnum] = Field(None, description="Optional. Auth provider used.")


class TeamMember(BaseModel):
    """A contributor on the submitter's team (ULCA ``Contributor``)."""

    model_config = ConfigDict(from_attributes=True, populate_by_name=True, extra="ignore")

    name: str = Field(..., min_length=5, max_length=50, description="Required. 5-50 characters.")
    aboutMe: Optional[str] = Field(None, description="Optional. Short bio for this contributor.")
    oauthId: Optional[OAuthId] = Field(None, description="Optional.")


class Submitter(BaseSchema):
    """The model provider — who submitted this model (ULCA ``Submitter``)."""

    name: str = Field(
        ...,
        min_length=3,
        max_length=50,
        description="Required. Name of the model provider/organization. 3-50 characters.",
    )
    oauthId: Optional[OAuthId] = Field(None, description="Optional.")
    aboutMe: Optional[str] = Field(None, description="Optional. Short description of the submitter.")
    team: List[TeamMember] = Field(
        default_factory=list,
        description="Optional, default: []. Contributors on the submitting team.",
    )


# ── Language ──


class LanguagePair(BaseSchema):
    """A language, or source/target language pair, a model supports (ULCA
    ``LanguagePair``). Leave ``targetLanguage`` unset to indicate a single
    language rather than a pair (e.g. ASR, TTS, OCR). Scope note: only
    ULCA's Indic + English language list is accepted — see
    SupportedLanguagesEnum."""

    sourceLanguage: SupportedLanguagesEnum = Field(
        ..., description="Required. ISO-639-1/2 Indic language code, or 'en'."
    )
    sourceLanguageName: Optional[str] = Field(None, description="Optional. Human-readable name, e.g. 'Hindi'.")
    sourceScriptCode: Optional[SupportedScriptsEnum] = Field(
        None, description="Optional. ISO-15924 script code, e.g. 'Deva'."
    )
    targetLanguage: Optional[SupportedLanguagesEnum] = Field(
        None, description="Optional. Omit/null for a single-language entry rather than a pair."
    )
    targetLanguageName: Optional[str] = Field(None, description="Optional. Human-readable name.")
    targetScriptCode: Optional[SupportedScriptsEnum] = Field(None, description="Optional. ISO-15924 script code.")


class LanguagePairLenient(BaseSchema):
    """Read-side mirror of ``LanguagePair`` — string-typed rather than
    enum-typed. Live model/service rows have been observed with
    ``sourceLanguage: "*"`` (a wildcard, not a ``SupportedLanguagesEnum``
    member); the strict enum 500s the whole list response on any such row,
    so a response model reading back whatever was actually persisted must
    not be stricter than the data really is."""

    model_config = ConfigDict(extra="allow")

    sourceLanguage: Optional[str] = None
    sourceLanguageName: Optional[str] = None
    sourceScriptCode: Optional[str] = None
    targetLanguage: Optional[str] = None
    targetLanguageName: Optional[str] = None
    targetScriptCode: Optional[str] = None


# ── Training dataset ──


class TrainingDataset(BaseSchema):
    """Training dataset metadata used to train the model (ULCA ``TrainingDataset``)."""

    description: str = Field(..., description="Required. Explain the dataset used to train this model.")
    datasetId: Optional[str] = Field(
        None,
        description="Optional. Identifier of a dataset already exported from the ULCA system, if applicable.",
    )


# ── Benchmarks ──


class Score(BaseSchema):
    metricName: str
    score: str


class BenchmarkLanguage(BaseSchema):
    sourceLanguage: Optional[str] = None
    targetLanguage: Optional[str] = None


class Benchmark(BaseSchema):
    benchmarkId: str
    name: str
    description: str
    domain: str
    createdOn: str  # ISO datetime string
    languages: BenchmarkLanguage
    score: List[Score]


class BenchmarkEntry(BaseModel):
    """Performance benchmark entry attached to a service."""

    model_config = ConfigDict(from_attributes=True, populate_by_name=True, extra="ignore")

    output_length: Optional[int] = None
    generated: Optional[int] = None
    actual: Optional[int] = None
    throughput: Optional[int] = None
    p50: Optional[float] = Field(default=None, alias="50%")
    p99: Optional[float] = Field(default=None, alias="99%")
    language: Optional[str] = None


# ── License validator helper ──


def validate_license(value: Any) -> Any:
    """Normalize an incoming license string to a known LicenseEnum value."""
    if value is None:
        return value
    if isinstance(value, LicenseEnum):
        return value.value
    if isinstance(value, str):
        normalized = value.strip()
        for member in LicenseEnum:
            if member.value.lower() == normalized.lower():
                return member.value
        valid = [m.value for m in LicenseEnum]
        raise ValueError(f"Invalid license '{value}'. Valid licenses: {', '.join(valid)}")
    return value
