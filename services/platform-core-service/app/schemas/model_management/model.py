"""
Pydantic request/response schemas for the Model domain.

API contract preserves the existing camelCase keys used by the deprecated
model-management-service so that consumers (gateway, frontends) do not break
during migration.
"""

from typing import Any, Dict, List, Optional

from pydantic import BaseModel, ConfigDict, Field, StrictBool, field_validator, model_validator

from app.schemas.base import BaseSchema
from app.schemas.common import (
    AsyncApiDetails,
    Benchmark,
    InferenceApiKey,
    LanguagePair,
    LanguagePairLenient,
    MessageMeta,
    RESPONSE_KEY_RE,
    SUPPORTED_OUTPUT_TRANSFORMS,
    SUPPORTED_TRITON_DTYPES,
    Submitter,
    SuccessResponse,
    SuccessResponseWithMeta,
    TaskSpec,
    TaskSpecLenient,
    TrainingDataset,
    is_recognized_schema_task_type,
    schema_matches_task_type,
    validate_entity_name,
    validate_license,
)
from app.schemas.enums.model_management import DomainEnum, TaskTypeEnum, VersionStatusEnum


# ── Create / Update ──


_MODEL_CREATE_EXAMPLE = {
    "name": "ai4bharat/indictrans2-en-hi",
    "version": "v1",
    "description": (
        "Neural machine translation model for English to Hindi, fine-tuned "
        "on parliamentary and news domain text."
    ),
    "refUrl": "https://github.com/AI4Bharat/IndicTrans2",
    "task": {"type": "nmt"},
    "languages": [
        {
            "sourceLanguage": "en",
            "sourceLanguageName": "English",
            "sourceScriptCode": "Latn",
            "targetLanguage": "hi",
            "targetLanguageName": "Hindi",
            "targetScriptCode": "Deva",
        }
    ],
    "isLangDetectionEnabled": False,
    "isMultilingual": False,
    "license": "mit",
    "licenseUrl": "https://opensource.org/licenses/MIT",
    "domain": ["general", "news"],
    "submitter": {
        "name": "AI4Bharat",
        "aboutMe": "Open-source Indic NLP initiative at IIT Madras.",
        "team": [{"name": "AI4Bharat Research Team"}],
    },
    "adapterConfig": {
        "version": "1.0",
        "model_version": "1",
        "inputs": [
            {"tensor": "INPUT_TEXT", "dtype": "BYTES", "shape": [-1, 1], "value_path": "input.source"},
            {"tensor": "INPUT_LANGUAGE_ID", "dtype": "BYTES", "shape": [-1, 1], "value_path": "request.config.language.source_language"},
            {"tensor": "OUTPUT_LANGUAGE_ID", "dtype": "BYTES", "shape": [-1, 1], "value_path": "request.config.language.target_language"},
        ],
        "outputs": [
            {"tensor": "OUTPUT_TEXT", "dtype": "BYTES", "maps_to": "target"},
        ],
    },
    "schema": {
        "taskType": "translation",
        "request": {"language": {"sourceLanguage": "en", "targetLanguage": "hi"}},
        "response": {"output": [{"target": "string"}]},
        "model_name": "indictrans2-en-hi",
    },
    "callbackUrl": "https://inference.example.com/v2/models/indictrans2-en-hi/infer",
    "inferenceApiKey": {"name": "Authorization", "value": "<your-api-key>"},
    "isSyncApi": True,
    "asyncApiDetails": {
        "pollingUrl": "https://inference.example.com/v2/poll",
        "pollInterval": 1000,
    },
    "benchmarks": [],
    "trainingDataset": {
        "description": (
            "Parallel English-Hindi corpus sourced from parliamentary "
            "proceedings and news articles."
        ),
        "datasetId": "indictrans2-en-hi-corpus-v1",
    },
    "classInstance": "NMTTaskService",
}

_PAIR_TASK_TYPES = {TaskTypeEnum.nmt, TaskTypeEnum.transliteration, TaskTypeEnum.llm}


def _require_full_pair(task_type: Optional[Any], languages: Optional[List[LanguagePair]]) -> None:
    """Enforce complete language-pair fields for translation/transliteration tasks."""
    if task_type not in _PAIR_TASK_TYPES or not languages:
        return
    for i, lp in enumerate(languages):
        errors = []
        if not lp.sourceLanguageName or not lp.sourceLanguageName.strip():
            errors.append("sourceLanguageName")
        if lp.sourceScriptCode is None:
            errors.append("sourceScriptCode")
        if lp.targetLanguage is None:
            errors.append("targetLanguage")
        if not lp.targetLanguageName or not lp.targetLanguageName.strip():
            errors.append("targetLanguageName")
        if lp.targetScriptCode is None:
            errors.append("targetScriptCode")
        if errors:
            raise ValueError(
                f"languages[{i}]: {', '.join(errors)} are required for "
                f"task type '{task_type}'"
            )


class ModelCreateRequest(BaseSchema):
    """Request body for POST /models.

    Field-level notes below call out which fields are optional and which
    have defaults; everything else listed is required. See the "Example
    Value" tab for a full worked ULCA-conformant payload.
    """

    model_config = ConfigDict(populate_by_name=True, json_schema_extra={"examples": [_MODEL_CREATE_EXAMPLE]})

    version: str = Field(
        ...,
        min_length=1,
        max_length=20,
        description="Required. Version identifier for this model, e.g. 'v1'. 1-20 characters.",
    )
    versionStatus: Optional[VersionStatusEnum] = Field(
        VersionStatusEnum.ACTIVE,
        description=(
            "Optional, default: 'ACTIVE'. Models cannot be created directly "
            "as 'DEPRECATED' — that's a lifecycle transition applied after "
            "creation via PATCH."
        ),
    )
    submittedOn: Optional[int] = Field(
        None, description="Ignored on input — auto-generated server-side (Unix epoch seconds)."
    )
    updatedOn: Optional[int] = Field(
        None, description="Ignored on input — auto-generated server-side (Unix epoch seconds)."
    )
    name: str = Field(
        ...,
        min_length=5,
        max_length=100,
        description=(
            "Required. Model name shown to users. 5-100 characters; "
            "alphanumeric, hyphens, and slashes only (no spaces), "
            "e.g. 'ai4bharat/indictrans2-en-hi'."
        ),
    )
    description: str = Field(
        ...,
        min_length=25,
        max_length=1000,
        description="Required. Brief description of the model and its goal. 25-1000 characters.",
    )
    refUrl: Optional[str] = Field(
        None,
        min_length=5,
        max_length=200,
        description="Optional. GitHub link or URL with more info about the model. 5-200 characters if provided.",
    )
    task: TaskSpec = Field(..., description="Required. The task category this model performs.")
    languages: Optional[List[LanguagePair]] = Field(
        None,
        description=(
            "Optional. Languages (or source/target pairs) this model "
            "supports — see LanguagePair. Restricted to ULCA's Indic + "
            "English language list."
        ),
    )
    isLangDetectionEnabled: StrictBool = Field(
        default=False,
        description="Optional, default: false. True if this model can auto-detect the input language on its own.",
    )
    isMultilingual: StrictBool = Field(
        default=False,
        description="Optional, default: false. True if this single model handles multiple languages itself.",
    )
    license: str = Field(
        ...,
        description=(
            "Required. License under this model is published — one of "
            "ULCA's License values (e.g. 'mit', 'cc-by-4.0', 'gpl-3.0', "
            "'custom-license'). Case-insensitive."
        ),
    )
    licenseUrl: Optional[str] = Field(
        None, max_length=500, description="Optional. URL of the custom license text. Max 500 characters."
    )
    domain: List[DomainEnum] = Field(
        ...,
        description="Required, at least one. Business area(s) this model is relevant to (ULCA Domain enum).",
    )
    adapterConfig: Optional[Dict[str, Any]] = Field(
        None,
        description="Optional. Platform-specific Triton I/O tensor mapping. When provided, must include 'inputs' and 'outputs'.",
    )
    endpoint_schema: Optional[Dict[str, Any]] = Field(
        None,
        alias="schema",
        description=(
            "Optional overall, but when provided must be complete: "
            "'model_name', 'taskType', 'request', and 'response' are all "
            "required. Task-specific inference request/response contract "
            "(e.g. {\"taskType\": \"translation\", \"model_name\": \"...\", "
            "\"request\": {...}, \"response\": {...}}). The nested "
            "``model_name`` key is used by the inference service to "
            "construct the Triton URL; ``taskType``/``request``/``response`` "
            "are what a Service created against this model later derives "
            "its own inferenceEndPoint.schema from."
        ),
    )
    callbackUrl: Optional[str] = Field(
        None,
        description="Optional. The live URL inference requests are POSTed to.",
    )
    inferenceApiKey: Optional[InferenceApiKey] = Field(
        None,
        description="Optional. Auth header expected by callbackUrl.",
    )
    isSyncApi: Optional[StrictBool] = Field(
        None,
        description="Optional. True if inference is synchronous; False means async — asyncApiDetails should also be provided.",
    )
    asyncApiDetails: Optional[AsyncApiDetails] = Field(
        None,
        description="Optional. Required when isSyncApi is False. Provides pollingUrl and pollInterval for async validation.",
    )
    benchmarks: List[Benchmark] = Field(
        default_factory=list, description="Optional, default: []. Performance benchmark entries for this model."
    )
    submitter: Submitter = Field(
        ..., description="Required. The model provider — who submitted this model to the registry."
    )
    trainingDataset: TrainingDataset = Field(
        ...,
        description="Required. Metadata describing the dataset used to train this model (at minimum a description).",
    )
    classInstance: Optional[str] = Field(None, description="Optional. Internal platform classification tag.")

    @model_validator(mode="before")
    @classmethod
    def _reject_inference_end_point(cls, values: Any) -> Any:
        if isinstance(values, dict) and "inferenceEndPoint" in values:
            raise ValueError(
                "'inferenceEndPoint' was removed. "
                "Use top-level fields instead: 'adapterConfig', 'schema', "
                "'callbackUrl', 'inferenceApiKey', 'isSyncApi', 'asyncApiDetails'."
            )
        return values

    @field_validator("endpoint_schema", mode="after")
    @classmethod
    def _require_complete_schema(cls, v: Any) -> Any:
        if v is not None:
            missing = [f for f in ("model_name", "taskType", "request", "response") if f not in v]
            if missing:
                raise ValueError(
                    f"schema must include {missing} — 'model_name' is the "
                    "Triton model identifier used to construct the "
                    "inference URL (e.g. 'indictrans2-en-hi'); "
                    "'taskType'/'request'/'response' together are the "
                    "declared per-task contract that a Service created "
                    "against this model later derives its own "
                    "inferenceEndPoint.schema from when none is supplied "
                    "directly on the Service."
                )
            task_type = v.get("taskType")
            if not is_recognized_schema_task_type(task_type):
                raise ValueError(
                    f"schema.taskType '{task_type}' is not a recognized "
                    "task type — a Service later derives its own "
                    "inferenceEndPoint.schema from this value, and Service "
                    "creation rejects an unrecognized one anyway, so "
                    "catching it here is strictly earlier, not different."
                )
        return v

    @field_validator("adapterConfig", mode="after")
    @classmethod
    def _require_adapter_config_fields(cls, v: Any) -> Any:
        if v is not None:
            missing = [f for f in ("inputs", "outputs") if f not in v]
            if missing:
                raise ValueError(
                    f"adapterConfig must include {missing} — "
                    "the Triton tensor mapping used to build inference requests"
                )
        return v

    @model_validator(mode="after")
    def _validate_adapter_config_shape(self) -> "ModelCreateRequest":
        """adapterConfig's own completeness check (above) only confirms the
        'inputs'/'outputs' keys exist. inference-service's real consumer of
        this data (GenericTritonMapper / AdapterMappingConfig, see
        services/base/config_mapper.py) is far stricter — a config that
        passes model creation today only fails once someone actually calls
        the model, as a RuntimeError with no earlier warning. This mirrors
        that consumer's own validation so the same errors surface here
        instead."""
        ac = self.adapterConfig
        if ac is None:
            return self

        task_type = self.task.type if self.task else None

        # llm models never reach GenericTritonMapper — the OpenAI-compatible
        # proxy (inference-service llm_service.py) reads only
        # adapter_config.model_name — so the Triton version/tensor rules
        # below don't apply to them.
        if task_type == TaskTypeEnum.llm.value:
            if not ac.get("model_name"):
                raise ValueError(
                    "adapterConfig.model_name is required for llm models when "
                    "adapterConfig is provided — the OpenAI-compatible proxy "
                    "uses it as the real upstream model name; without it, the "
                    "client's raw service ID is sent upstream instead, which "
                    "the real LLM server almost certainly rejects with a 404."
                )
            return self

        version = ac.get("version")
        if not isinstance(version, str) or not version.strip():
            raise ValueError(
                "adapterConfig.version is required and must be a non-empty "
                "string — inference-service rejects an empty/missing version "
                "at call time (AdapterMappingConfig.version)."
            )

        inputs = ac.get("inputs")
        if not isinstance(inputs, list) or not inputs:
            raise ValueError(
                "adapterConfig.inputs must be a non-empty list of Triton "
                "input tensor declarations."
            )
        for i, entry in enumerate(inputs):
            if not isinstance(entry, dict):
                raise ValueError(f"adapterConfig.inputs[{i}] must be an object")
            tensor = entry.get("tensor")
            if not tensor or not str(tensor).strip():
                raise ValueError(f"adapterConfig.inputs[{i}].tensor is required")
            dtype = entry.get("dtype")
            if dtype not in SUPPORTED_TRITON_DTYPES:
                raise ValueError(
                    f"adapterConfig.inputs[{i}].dtype '{dtype}' is not a "
                    f"supported Triton dtype — one of {sorted(SUPPORTED_TRITON_DTYPES)}"
                )
            if not entry.get("shape"):
                raise ValueError(f"adapterConfig.inputs[{i}].shape is required and cannot be empty")
            if entry.get("value_path") is None and entry.get("value") is None:
                raise ValueError(
                    f"adapterConfig.inputs[{i}] ('{tensor}') requires 'value_path' or "
                    "'value' — without one, inference-service has nothing to fill this "
                    "tensor from and rejects every real call at runtime."
                )

        outputs = ac.get("outputs")
        if not isinstance(outputs, list) or not outputs:
            raise ValueError(
                "adapterConfig.outputs must be a non-empty list of Triton "
                "output tensor declarations."
            )
        for i, entry in enumerate(outputs):
            if not isinstance(entry, dict):
                raise ValueError(f"adapterConfig.outputs[{i}] must be an object")
            if not entry.get("tensor") or not str(entry.get("tensor")).strip():
                raise ValueError(f"adapterConfig.outputs[{i}].tensor is required")
            dtype = entry.get("dtype")
            if dtype not in SUPPORTED_TRITON_DTYPES:
                raise ValueError(
                    f"adapterConfig.outputs[{i}].dtype '{dtype}' is not a "
                    f"supported Triton dtype — one of {sorted(SUPPORTED_TRITON_DTYPES)}"
                )
            if not entry.get("maps_to") or not str(entry.get("maps_to")).strip():
                raise ValueError(f"adapterConfig.outputs[{i}].maps_to is required")
            transform = entry.get("transform")
            chain = [] if not transform else [transform] if isinstance(transform, str) else transform
            if not isinstance(chain, list):
                raise ValueError(
                    f"adapterConfig.outputs[{i}].transform must be a string or a list of strings"
                )
            for t in chain:
                if t not in SUPPORTED_OUTPUT_TRANSFORMS:
                    raise ValueError(
                        f"adapterConfig.outputs[{i}].transform '{t}' is not a "
                        f"supported transform — one of {sorted(SUPPORTED_OUTPUT_TRANSFORMS)}"
                    )
            response_key = entry.get("response_key")
            if response_key and (
                not isinstance(response_key, str) or not RESPONSE_KEY_RE.fullmatch(response_key)
            ):
                raise ValueError(
                    f"adapterConfig.outputs[{i}].response_key must be 'output[]' "
                    f"or 'output[].<key>', got '{response_key}'"
                )

        if task_type == TaskTypeEnum.tts.value:
            if not any(o.get("tensor") == "OUTPUT_GENERATED_AUDIO" for o in outputs):
                raise ValueError(
                    "adapterConfig.outputs must include an entry with "
                    "tensor 'OUTPUT_GENERATED_AUDIO' for tts models — "
                    "TTSTaskService reads this exact literal tensor name "
                    "from the Triton response and ignores 'maps_to'; any "
                    "other name means every real TTS call raises "
                    "RuntimeError('OUTPUT_GENERATED_AUDIO not found')."
                )

        if task_type == TaskTypeEnum.ner.value:
            def _has_json_parse(o: Dict[str, Any]) -> bool:
                t = o.get("transform")
                return t == "json_parse" or (isinstance(t, list) and "json_parse" in t)

            if not any(o.get("maps_to") == "target" and _has_json_parse(o) for o in outputs):
                raise ValueError(
                    "adapterConfig.outputs must include an entry with "
                    "maps_to 'target' and transform 'json_parse' for ner "
                    "models — NERTaskService expects that field to already "
                    "be parsed JSON; without the transform, every real NER "
                    "call raises ValueError('model returned non-JSON output')."
                )

        return self

    @model_validator(mode="after")
    def _validate_class_instance_required(self) -> "ModelCreateRequest":
        """classInstance is Optional on this schema, but for every task type
        except llm and pipeline it's what inference-service's orchestrator
        uses (TASK_SERVICE_REGISTRY[classInstance]) to pick which class
        actually handles a real inference call — see orchestrator.py. Model
        creation and Service creation both succeed silently without it; only
        a real inference call fails, with RuntimeError('No class_instance
        set on model...'). llm models skip this entirely (they go through a
        separate OpenAI-compatible proxy that never consults classInstance).
        pipeline is exempted too — no TaskService class exists for it yet on
        the registry, so there's no correct value to require here.

        Deliberately NOT validated against the registry's fixed name list
        (ASRTaskService, NMTTaskService, ...): that list is expected to grow
        as new task services are added on the inference-service side, and
        hardcoding it here would make this schema break every time it does,
        for a model that's actually correctly configured.
        """
        if self.task is None:
            return self
        task_type = self.task.type.value if hasattr(self.task.type, "value") else self.task.type
        if task_type in (TaskTypeEnum.llm.value, TaskTypeEnum.pipeline.value):
            return self
        if not self.classInstance or not self.classInstance.strip():
            raise ValueError(
                f"classInstance is required for task type '{task_type}' — "
                "inference-service uses it to pick which class handles a "
                "real inference call for this model; without it, every "
                "call to this model fails at runtime even though model and "
                "Service creation both succeed. See the TASK TYPE REFERENCE "
                "in the sample model JSON for the correct value per task type "
                "(e.g. 'ASRTaskService' for asr, 'NMTTaskService' for nmt)."
            )
        return self

    @field_validator("version", mode="before")
    @classmethod
    def _validate_version(cls, v: Any) -> str:
        if v is None or (isinstance(v, str) and not v.strip()):
            raise ValueError("Version is required and must be a non-empty string")
        if isinstance(v, str):
            return v.strip()
        return str(v)

    @field_validator("name")
    @classmethod
    def _validate_name(cls, v: str) -> str:
        return validate_entity_name(v, field="Model name")

    @field_validator("versionStatus", mode="before")
    @classmethod
    def _validate_version_status(cls, v: Any) -> Any:
        if v is not None and str(v).upper() == VersionStatusEnum.DEPRECATED.value:
            raise ValueError(
                "Models cannot be created with 'DEPRECATED' status. "
                "Newly created models must start in 'ACTIVE' status. "
                "Deprecation is only allowed as a lifecycle transition after creation."
            )
        return v

    @field_validator("license", mode="before")
    @classmethod
    def _validate_license(cls, v: Any) -> Any:
        if v is None or v == "":
            raise ValueError("License field is required")
        return validate_license(v)

    @model_validator(mode="after")
    def _validate_pair_languages(self) -> "ModelCreateRequest":
        _require_full_pair(self.task.type if self.task else None, self.languages)
        return self

    @model_validator(mode="after")
    def _validate_schema_task_type_match(self) -> "ModelCreateRequest":
        """Catch a `schema.taskType` that doesn't describe this model's own
        `task.type` (e.g. an ASR model shipping an NMT schema) at model
        creation, instead of only at Service creation — see
        common.schema_matches_task_type, the same check Service creation
        runs against the schema it derives from this model. Re-added after
        being removed and reconsidered: unlike the LLM callbackUrl check
        that was dropped for good, this one checks the field that really is
        copied verbatim into a Service's derived schema and compared there,
        so catching it here is strictly earlier, not different logic."""
        if self.endpoint_schema is not None and self.task is not None:
            schema_task_type = self.endpoint_schema.get("taskType")
            task_type = self.task.type.value if hasattr(self.task.type, "value") else self.task.type
            if schema_task_type and not schema_matches_task_type(
                task_type, [self.endpoint_schema]
            ):
                raise ValueError(
                    f"schema.taskType ('{schema_task_type}') does not match "
                    f"task.type ('{task_type}') — a Service created "
                    "against this model derives its own inferenceEndPoint.schema "
                    "from this value and would reject the mismatch anyway "
                    "(SCHEMA_TASK_TYPE_MISMATCH); catching it here is strictly earlier."
                )
        return self

    @model_validator(mode="after")
    def _validate_async_details_required_when_async(self) -> "ModelCreateRequest":
        """isSyncApi=False without asyncApiDetails validates today and
        silently falls back to a *sync* probe at Service creation (the async
        branch is only taken when a pollingUrl is actually present) — the
        opposite of what the admin asked for, with no error anywhere. Fail
        loudly here instead."""
        if self.isSyncApi is False and self.asyncApiDetails is None:
            raise ValueError(
                "asyncApiDetails (with pollingUrl and pollInterval) is "
                "required when isSyncApi is false."
            )
        return self


_MODEL_UPDATE_EXAMPLE = {
    "modelId": "65bca5f3baae454fdb411646432ed1a2",  # sha256("ai4bharat/indictrans2-en-hi:v1")[:32] — matches the create example above
    "version": "v1",
    "description": (
        "Updated: neural machine translation model for English to Hindi, "
        "retrained on an expanded parliamentary and news corpus."
    ),
    "license": "cc-by-4.0",
    "licenseUrl": "https://creativecommons.org/licenses/by/4.0/",
    "isMultilingual": True,
    # Partial updates: only the keys sent are merged — omit any field to leave it unchanged.
    "adapterConfig": {"version": "2"},
    "callbackUrl": "https://inference.example.com/v2/models/indictrans2-en-hi/infer",
    "inferenceApiKey": {"name": "Authorization", "value": "<your-api-key>"},
    "isSyncApi": False,
    "asyncApiDetails": {
        "pollingUrl": "https://inference.example.com/v2/poll",
        "pollInterval": 1000,
    },
    "trainingDataset": {
        "description": (
            "Expanded parallel English-Hindi corpus, now including "
            "web-crawled news data."
        ),
        "datasetId": "indictrans2-en-hi-corpus-v2",
    },
}


class ModelUpdateRequest(BaseSchema):
    """Request body for PATCH /models.

    modelId + version identify the target and are the only fields required;
    every other field is optional — omit any field to leave it unchanged.
    See the "Example Value" tab for a realistic partial update.
    """

    model_config = ConfigDict(populate_by_name=True, json_schema_extra={"examples": [_MODEL_UPDATE_EXAMPLE]})

    modelId: str = Field(..., description="Required. Identifies the model to update, together with version.")
    version: Optional[str] = Field(
        None, min_length=1, max_length=20, description="Required. The specific version to update."
    )
    versionStatus: Optional[VersionStatusEnum] = Field(
        None, description="Optional — omit to leave unchanged. 'ACTIVE' or 'DEPRECATED'."
    )
    description: Optional[str] = Field(
        None, min_length=25, max_length=1000, description="Optional — omit to leave unchanged. 25-1000 characters."
    )
    refUrl: Optional[str] = Field(
        None, min_length=5, max_length=200, description="Optional — omit to leave unchanged."
    )
    task: Optional[TaskSpec] = Field(None, description="Optional — omit to leave unchanged.")
    languages: Optional[List[LanguagePair]] = Field(None, description="Optional — omit to leave unchanged.")
    isLangDetectionEnabled: Optional[StrictBool] = Field(None, description="Optional — omit to leave unchanged.")
    isMultilingual: Optional[StrictBool] = Field(None, description="Optional — omit to leave unchanged.")
    license: Optional[str] = Field(
        None, description="Optional — omit to leave unchanged. Must be a valid ULCA License value if provided."
    )
    licenseUrl: Optional[str] = Field(
        None, max_length=500, description="Optional — omit to leave unchanged. Max 500 characters."
    )
    domain: Optional[List[DomainEnum]] = Field(None, description="Optional — omit to leave unchanged.")
    adapterConfig: Optional[Dict[str, Any]] = Field(
        None,
        description="Optional — omit to leave unchanged. Sent keys are deep-merged into the stored adapterConfig.",
    )
    endpoint_schema: Optional[Dict[str, Any]] = Field(
        None,
        alias="schema",
        description=(
            "Optional — omit to leave unchanged. Replaces the stored "
            "schema entirely when provided; only 'model_name' is required "
            "(looser than create's full-completeness rule, so a model "
            "whose stored schema predates that rule can still be PATCHed "
            "without also having to backfill 'taskType'/'request'/"
            "'response' in the same request)."
        ),
    )
    callbackUrl: Optional[str] = Field(None, description="Optional — omit to leave unchanged.")
    inferenceApiKey: Optional[InferenceApiKey] = Field(None, description="Optional — omit to leave unchanged.")
    isSyncApi: Optional[StrictBool] = Field(None, description="Optional — omit to leave unchanged.")
    asyncApiDetails: Optional[AsyncApiDetails] = Field(None, description="Optional — omit to leave unchanged.")
    benchmarks: Optional[List[Benchmark]] = Field(None, description="Optional — omit to leave unchanged.")
    submitter: Optional[Submitter] = Field(None, description="Optional — omit to leave unchanged.")
    trainingDataset: Optional[TrainingDataset] = Field(None, description="Optional — omit to leave unchanged.")
    classInstance: Optional[str] = Field(None, description="Optional — omit to leave unchanged.")

    @model_validator(mode="before")
    @classmethod
    def _reject_inference_end_point(cls, values: Any) -> Any:
        if isinstance(values, dict) and "inferenceEndPoint" in values:
            raise ValueError(
                "'inferenceEndPoint' was removed. "
                "Use top-level fields instead: 'adapterConfig', 'schema', "
                "'callbackUrl', 'inferenceApiKey', 'isSyncApi', 'asyncApiDetails'."
            )
        return values

    # Deliberately NOT the same strictness as ModelCreateRequest's
    # _require_complete_schema (PR review): PATCH replaces the stored
    # `schema` outright, so requiring the full set here would 422 a
    # GET-edit-PATCH round trip on any model whose stored schema predates
    # that stricter rule (or was itself only ever PATCHed, since this has
    # always been the only check on the update path) — exactly the rows
    # ServiceService._resolve_inference_schema's backfill exists to handle.
    # Keep this at model_name only until/unless those rows get migrated.
    @field_validator("endpoint_schema", mode="after")
    @classmethod
    def _require_model_name_in_schema(cls, v: Any) -> Any:
        if v is not None and "model_name" not in v:
            raise ValueError(
                "schema must include 'model_name' — the Triton model identifier "
                "used to construct the inference URL (e.g. 'indictrans2-en-hi')"
            )
        return v

    @field_validator("license", mode="before")
    @classmethod
    def _validate_license(cls, v: Any) -> Any:
        return validate_license(v)

    @model_validator(mode="after")
    def _validate_pair_languages(self) -> "ModelUpdateRequest":
        _require_full_pair(self.task.type if self.task else None, self.languages)
        return self


# ── View / Response ──


class ModelViewRequest(BaseSchema):
    """Optional body for POST /models/{model_id} — pinning a specific version."""

    version: Optional[str] = None


class InferenceEndpointSchema(BaseSchema):
    """Task-specific inference request/response contract (the ``schema`` field).

    ``model_name`` (the Triton model identifier used to construct the
    inference URL, e.g. 'indictrans2-en-hi') is the only key the write-side
    validator requires — everything else genuinely varies per task type, so
    it's left optional here too (defensively — this is a response model, it
    must not fail to read back a row written before that validator existed)
    and any other key is preserved as-is.
    """

    model_config = ConfigDict(extra="allow", populate_by_name=True)

    model_name: Optional[str] = None
    taskType: Optional[str] = Field(None, description="e.g. 'translation'.")


class AdapterConfigSchema(BaseSchema):
    """Platform-specific Triton I/O tensor mapping (the ``adapterConfig`` field).

    ``inputs``/``outputs`` are the two keys the create-time validator
    requires present (their internal tensor-descriptor shape isn't enforced
    beyond that, so they stay loosely typed). ``model_name`` is the
    authoritative real model identifier used for LLM (OpenAI-compatible)
    deployments (see ``utils/probe_payloads.py``, ``utils/endpoint_validator.py``).
    All fields are optional here — defensively, since this is a response
    model reading back whatever was actually persisted. Any other key is
    preserved as-is.
    """

    model_config = ConfigDict(extra="allow")

    inputs: Optional[Any] = Field(None, description="Triton input tensor mapping.")
    outputs: Optional[Any] = Field(None, description="Triton output tensor mapping.")
    model_name: Optional[str] = Field(
        None, description="Authoritative real model identifier — used for LLM task-type deployments."
    )


class ModelResponse(BaseSchema):
    """Single-model response shape (preserves model-management camelCase)."""

    model_config = ConfigDict(populate_by_name=True)

    modelId: str
    name: str
    version: str
    submittedOn: Optional[int] = None
    versionStatus: Optional[str] = None
    versionStatusUpdatedAt: Optional[str] = None
    description: Optional[str] = None
    # LanguagePairLenient, not the strict LanguagePair used on create/update —
    # live rows have been observed with sourceLanguage: "*" (a wildcard),
    # which isn't a SupportedLanguagesEnum member and 500s GET /models
    # entirely if this field is enum-typed. See LanguagePairLenient's docstring.
    languages: List[LanguagePairLenient] = Field(default_factory=list)
    isLangDetectionEnabled: bool = False
    isMultilingual: bool = False
    domain: List[str] = Field(default_factory=list)
    submitter: Optional[Submitter] = None
    providerName: Optional[str] = None
    license: Optional[str] = None
    licenseUrl: Optional[str] = None
    adapterConfig: Optional[AdapterConfigSchema] = None
    endpoint_schema: Optional[InferenceEndpointSchema] = Field(None, alias="schema")
    callbackUrl: Optional[str] = None
    inferenceApiKey: Optional[InferenceApiKey] = None
    isSyncApi: Optional[bool] = None
    asyncApiDetails: Optional[AsyncApiDetails] = None
    source: Optional[str] = None  # alias for refUrl
    task: TaskSpecLenient
    trainingDataset: Optional[TrainingDataset] = None
    classInstance: Optional[str] = None
    # Tool-calling flags; set only through PATCH /models/{model_id}/tool-capability.
    supportsTools: bool = False
    supportsParallelToolCalls: bool = False
    toolCallParser: Optional[str] = None
    createdAt: Optional[str] = None
    createdBy: Optional[str] = None
    updatedBy: Optional[str] = None


class ModelListItem(ModelResponse):
    """One row in a list response — extends ModelResponse with list-only fields."""

    noOfServices: Optional[int] = None


class ModelListResponse(BaseSchema):
    """Wrapped list response so we can attach metadata (count, filters)."""

    items: List[ModelListItem]
    total: int


# ── Route-specific ``data`` / ``meta`` shapes ──


class CreateModelData(BaseSchema):
    """``data`` shape for ``POST /models``."""

    modelId: str
    name: str
    version: str


class UpdateModelData(BaseSchema):
    """``data`` shape for ``PATCH /models``."""

    modelId: str
    version: str


class DeleteModelData(BaseSchema):
    """``data`` shape for ``DELETE /models/{model_id}``."""

    modelId: str


class ModelListMeta(BaseSchema):
    """``meta`` shape for ``GET /models`` — pagination info alongside the page of items."""

    total: int
    offset: int
    limit: int


# ── Route response envelopes — ``{"success": true, "data": ..., "meta": ...}`` ──


class ListModelsResponse(SuccessResponseWithMeta):
    """GET /models"""

    data: List[Dict[str, Any]]
    meta: ModelListMeta


class GetModelResponse(SuccessResponse):
    """GET /models/{model_id}"""

    data: ModelResponse


class CreateModelResponse(SuccessResponseWithMeta):
    """POST /models"""

    data: CreateModelData
    meta: MessageMeta


class UpdateModelResponse(SuccessResponseWithMeta):
    """PATCH /models"""

    data: UpdateModelData
    meta: MessageMeta


class DeleteModelResponse(SuccessResponseWithMeta):
    """DELETE /models/{model_id}"""

    data: DeleteModelData
    meta: MessageMeta


class ToolCapabilityUpdate(BaseModel):
    """PATCH /models/{model_id}/tool-capability: the tool-calling flags of one model version."""

    model_config = ConfigDict(extra="forbid")

    supports_tools: bool = Field(..., strict=True)
    supports_parallel_tool_calls: bool = Field(..., strict=True)
    tool_call_parser: Optional[str] = Field(None, min_length=1, max_length=32)

    @model_validator(mode="after")
    def parallel_needs_tools(self):
        if self.supports_parallel_tool_calls and not self.supports_tools:
            raise ValueError("supports_parallel_tool_calls requires supports_tools")
        return self


class ToolCapabilityData(BaseModel):
    model_id: str
    supports_tools: bool
    supports_parallel_tool_calls: bool
    tool_call_parser: Optional[str] = None


class UpdateToolCapabilityResponse(SuccessResponseWithMeta):
    data: ToolCapabilityData
    meta: MessageMeta
