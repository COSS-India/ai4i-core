"""
Probe Payload Builders for endpoint validation.

Two payload formats are supported:

* **Triton V2** — native ``{"inputs": [...], "outputs": [...]}`` for raw
  Triton Inference Server endpoints (selected when the model exposes a
  ``schema.response.triton`` block).
* **ULCA** — application-level payloads consumed by the wrapping inference
  services (nmt/asr/tts/etc.).

The unified entry point is :func:`build_probe_payload`.
"""

import base64
import io
import struct
from typing import Any, Dict, List, Optional, Tuple


# ── Minimal silent WAV (0.1s, 16 kHz mono 16-bit PCM) ──


def _make_silent_wav_b64(duration_s: float = 0.1, sample_rate: int = 16000) -> str:
    num_samples = int(sample_rate * duration_s)
    data_size = num_samples * 2
    buf = io.BytesIO()
    buf.write(b"RIFF")
    buf.write(struct.pack("<I", 36 + data_size))
    buf.write(b"WAVEfmt ")
    buf.write(struct.pack("<IHHIIHH", 16, 1, 1, sample_rate, sample_rate * 2, 2, 16))
    buf.write(b"data")
    buf.write(struct.pack("<I", data_size))
    buf.write(b"\x00" * data_size)
    return base64.b64encode(buf.getvalue()).decode()


MINIMAL_WAV_B64: str = _make_silent_wav_b64()
# 1×1 white RGB PNG (69 bytes)
MINIMAL_PNG_B64: str = (
    "iVBORw0KGgoAAAANSUhEUgAAAAEAAAABCAIAAACQd1PeAAAADElEQVR4nGP4//8/"
    "AAX+Av4N70a4AAAAAElFTkSuQmCC"
)

AUDIO_INPUT_NAMES = frozenset(
    {"audio", "audio_data", "wav", "wav_data", "audio_content", "raw_audio"}
)
IMAGE_INPUT_NAMES = frozenset(
    {
        "image",
        "image_data",
        "image_content",
        "raw_image",
        "img",
        "pixels",
        "input_image",
        "image_bytes",
        "photo",
        "picture",
    }
)


# ── Triton V2 ──


_TRITON_DTYPE_DEFAULTS: Dict[str, List[Any]] = {
    "BYTES": [""],
    "FP16": [0.0],
    "FP32": [0.0],
    "FP64": [0.0],
    "BOOL": [False],
    "INT8": [0],
    "INT16": [0],
    "INT32": [0],
    "INT64": [0],
    "UINT8": [0],
    "UINT16": [0],
    "UINT32": [0],
    "UINT64": [0],
}


def _shape_dim_to_int(token: str) -> int:
    token = token.strip()
    if not token:
        return 1
    try:
        v = int(token)
        return 1 if v < 0 else max(v, 1)
    except ValueError:
        return 1


def _parse_shape(shape_raw: Any) -> List[int]:
    if isinstance(shape_raw, str):
        shape_raw = shape_raw.strip("[] ")
        parts = [p.strip() for p in shape_raw.split(",") if p.strip()]
        return [_shape_dim_to_int(p) for p in parts] or [1]
    if isinstance(shape_raw, list):
        out: List[int] = []
        for s in shape_raw:
            if isinstance(s, int):
                out.append(1 if s < 0 else max(s, 1))
            else:
                out.append(_shape_dim_to_int(str(s)))
        return out or [1]
    return [1]


def _dummy_data_for_input(name: str, datatype: str, shape: List[int]) -> list:
    """Pick a dummy tensor: silent WAV for audio BYTES, 1×1 PNG for image BYTES."""
    if datatype == "BYTES" and name:
        norm = name.lower().replace("-", "_")
        if norm in AUDIO_INPUT_NAMES:
            unit = [MINIMAL_WAV_B64]
        elif norm in IMAGE_INPUT_NAMES:
            unit = [MINIMAL_PNG_B64]
        else:
            unit = _TRITON_DTYPE_DEFAULTS.get(datatype, [""])
    else:
        unit = _TRITON_DTYPE_DEFAULTS.get(datatype, [""])
    total = 1
    for dim in shape:
        total *= max(dim, 1)
    return unit * total


def _coerce_explicit_data(explicit: Any, total: int) -> list:
    if explicit is None:
        return []
    data = explicit if isinstance(explicit, list) else [explicit]
    if total <= 0 or len(data) == 0:
        return data
    if len(data) == total:
        return data
    if len(data) == 1:
        return data * total
    if len(data) > total:
        return data[:total]
    return data + [data[-1]] * (total - len(data))


def build_triton_v2_payload(
    triton_schema: Optional[Dict[str, Any]],
) -> Optional[Dict[str, Any]]:
    """Build a Triton V2 probe from ``schema.response.triton`` metadata."""
    if not triton_schema or not isinstance(triton_schema, dict):
        return None
    input_defs = triton_schema.get("inputs")
    if not input_defs or not isinstance(input_defs, list):
        return None

    inputs = []
    for inp in input_defs:
        name = inp.get("name", "")
        datatype = inp.get("datatype", "BYTES")
        shape = _parse_shape(inp.get("shape", "[1]"))
        total = 1
        for dim in shape:
            total *= max(dim, 1)
        if "data" in inp and inp.get("data") is not None:
            data = _coerce_explicit_data(inp.get("data"), total)
        else:
            data = _dummy_data_for_input(name, datatype, shape)
        inputs.append(
            {"name": name, "datatype": datatype, "shape": shape, "data": data}
        )

    payload: Dict[str, Any] = {"inputs": inputs}
    output_defs = triton_schema.get("outputs")
    if output_defs and isinstance(output_defs, list):
        payload["outputs"] = [{"name": o.get("name")} for o in output_defs]
    return payload


# ── ULCA ──


_ULCA_DUMMY_PAYLOADS: Dict[str, Dict[str, Any]] = {
    "nmt": {
        "input": [{"source": "Hello, how are you?"}],
        "config": {"language": {"sourceLanguage": "en", "targetLanguage": "hi"}},
    },
    "tts": {
        "input": [{"source": "Hello"}],
        "config": {"language": {"sourceLanguage": "en"}, "gender": "female"},
    },
    "asr": {"audio": [{"audioContent": ""}], "config": {"language": {"sourceLanguage": "en"}}},
    # OpenAI chat-completions-shaped, not the ULCA input/config envelope
    # every other entry here uses — _ULCA_EXPECTED_SHAPES["llm"] already
    # commits the *response* side to that same OpenAI shape (see AI4IDS-1844
    # follow-up), so the request dummy has to match or it can never
    # round-trip against a real OpenAI-compatible server. "model" is added
    # by build_ulca_payload below when model_name is available.
    "llm": {"messages": [{"role": "user", "content": "Hello"}]},
    "transliteration": {
        "input": [{"source": "namaste"}],
        "config": {"language": {"sourceLanguage": "hi", "targetLanguage": "en"}},
    },
    "language-detection": {"input": [{"source": "Hello, how are you?"}], "config": {}},
    "ocr": {
        "image": [{"imageContent": ""}],
        "config": {"language": {"sourceLanguage": "en"}},
    },
    "ner": {
        "input": [{"source": "John went to New York."}],
        "config": {"language": {"sourceLanguage": "en"}},
    },
    "speaker-diarization": {"audio": [{"audioContent": ""}], "config": {}},
    "audio-lang-detection": {"audio": [{"audioContent": ""}], "config": {}},
    "language-diarization": {"audio": [{"audioContent": ""}], "config": {}},
}


# ── Expected response shapes (default per task type) ──

# The default response shape a service's live probe is checked against
# when the admin doesn't supply an explicit expectedResponseSchema override
# — mirrors _ULCA_DUMMY_PAYLOADS above, one entry per task type, but for the
# *response* side instead of the request.
#
# Deliberately light: only the envelope + the one field every conformant
# response of that task type must carry, never optional/extra fields — a
# real endpoint's additional fields must never trip a false rejection.
# Task types not listed here have no well-established single response
# contract; the shape check is simply skipped for them unless the admin
# supplies an explicit expectedResponseSchema.
#
# "llm" is deliberately NOT a ULCA output/target envelope like the other
# entries: real-world LLM deployments (vLLM, TGI, OpenAI, Azure OpenAI,
# Anthropic-compatible gateways, ...) are overwhelmingly OpenAI
# chat-completions-shaped, not ULCA-wrapped — defaulting to ULCA's shape
# here would reject the common case rather than the exception (see
# AI4IDS-1844 follow-up: a real vLLM deployment returning
# {"choices": [{"message": {"content": "..."}}]}).
_ULCA_EXPECTED_SHAPES: Dict[str, Dict[str, Any]] = {
    "nmt": {"output": [{"target": "sample translated text"}]},
    "llm": {"choices": [{"message": {"content": "sample generated text"}}]},
    "transliteration": {"output": [{"target": "sample transliterated text"}]},
    "asr": {"output": [{"source": "sample transcript"}]},
    "ocr": {"output": [{"source": "sample extracted text"}]},
    "ner": {"output": [{"source": "sample text"}]},
    "language-detection": {"output": [{"langPrediction": [{"langCode": "en"}]}]},
    "tts": {"audio": [{"audioContent": "sample-base64-audio"}]},
}


def get_expected_response_shape(task_type: Optional[str]) -> Optional[Dict[str, Any]]:
    """Built-in default response shape for *task_type*, or ``None`` if this
    task type has no established ULCA response contract (the shape check is
    then skipped, never guessed)."""
    if not task_type:
        return None
    return _ULCA_EXPECTED_SHAPES.get(task_type.lower())


# Top-level request_schema keys whose sample value is a real identifier a
# strict server validates against a known/allowed value — not free-text the
# server just echoes or transcribes. Blindly overwriting these with a
# generic placeholder makes the probe request itself invalid before the
# response even matters (discovered against a real OpenAI-compatible vLLM
# deployment: sending {"model": "test", ...} 404s with "The model `test`
# does not exist" — the endpoint is live and correct, but every probe fails
# because of the placeholder, not the endpoint). These are sent verbatim
# from the model card's configured sample instead of being replaced.
_PRESERVE_VERBATIM_KEYS = frozenset(
    {
        "model",
        "modelname",
        "modelid",
        "modelversion",
        "deployment",
        "deploymentname",
        "deploymentid",
        "engine",
        "engineid",
    }
)


def _normalize_key(key: str) -> str:
    return key.strip().lower().replace("-", "").replace("_", "")


def build_ulca_payload(
    task_type: str,
    request_schema: Optional[Dict[str, Any]] = None,
    model_name: Optional[str] = None,
) -> Dict[str, Any]:
    """Build a ULCA test payload, preferring *request_schema* when present.

    *model_name* is the model card's ``inferenceEndPoint.adapterConfig.model_name``
    — the authoritative real model identifier for LLM (OpenAI-compatible)
    deployments. ``schema.request.model`` (or ``modelName``/``modelId``/
    ``deployment``/``engine``/... — any of ``_PRESERVE_VERBATIM_KEYS``) is
    only a sample the admin typed in and has repeatedly been found
    stale/wrong in practice (AI4IDS-1844 follow-up); *model_name* always
    wins for ``task_type == "llm"``, and for an OpenAI speech TTS sample
    (see ``is_openai_speech_request``), when supplied. Whichever
    identifier-like key the sample actually used gets overwritten in place
    (never both an old spelling AND a new literal ``"model"`` key); a
    sample with no such key at all — including no ``request_schema``,
    where the built-in dummy for "llm" also has none — gets ``"model"``
    added fresh.
    """
    payload = _payload_from_sample(request_schema)

    if not payload:
        # dict(...) copies the module-level template so the model_name
        # injection below never mutates a shared _ULCA_DUMMY_PAYLOADS entry.
        payload = dict(_ULCA_DUMMY_PAYLOADS.get(task_type, {"input": [{"source": "test"}]}))

    if model_name and _takes_model_name(task_type, request_schema):
        model_key = next(
            (k for k in payload if _normalize_key(k) in _PRESERVE_VERBATIM_KEYS),
            "model",
        )
        payload[model_key] = model_name

    return payload


def _sample_value(key: str, value: Any) -> Any:
    """The probe value for one field of a request sample: free text becomes
    "test", identifiers (see _PRESERVE_VERBATIM_KEYS) and structures are
    kept, and an empty list gets one placeholder item."""
    if isinstance(value, str):
        return value if _normalize_key(key) in _PRESERVE_VERBATIM_KEYS else "test"
    if isinstance(value, list) and not value:
        return ["test"]
    return value


def _payload_from_sample(request_schema: Optional[Dict[str, Any]]) -> Dict[str, Any]:
    return {key: _sample_value(key, value) for key, value in (request_schema or {}).items()}


def _takes_model_name(task_type: str, request_schema: Optional[Dict[str, Any]]) -> bool:
    """Whether adapterConfig.model_name is the real model id to send: for
    OpenAI-compatible servers, i.e. llm and OpenAI speech tts."""
    if task_type == "llm":
        return True
    return task_type == "tts" and is_openai_speech_request(request_schema)


def build_probe_payload(
    task_type: str,
    request_schema: Optional[Dict[str, Any]] = None,
    triton_schema: Optional[Dict[str, Any]] = None,
    model_name: Optional[str] = None,
) -> Tuple[Dict[str, Any], str]:
    """Return ``(payload, kind)`` where *kind* is ``"triton_v2"`` or ``"ulca"``."""
    triton_payload = build_triton_v2_payload(triton_schema)
    if triton_payload:
        return triton_payload, "triton_v2"
    return build_ulca_payload(task_type, request_schema, model_name), "ulca"


# ── OpenAI-compatible text-to-speech (/v1/audio/speech) ──

def is_openai_speech_request(request_schema: Optional[Dict[str, Any]]) -> bool:
    """True when a TTS request sample is OpenAI speech-shaped.

    OpenAI's ``/v1/audio/speech`` takes the text as a plain string
    (``{"model", "input": "...", "voice"}``); ULCA TTS takes a list
    (``{"input": [{"source": "..."}], "config": ...}``).
    """
    return isinstance(request_schema, dict) and isinstance(request_schema.get("input"), str)

