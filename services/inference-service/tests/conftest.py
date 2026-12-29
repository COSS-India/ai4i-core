"""Shared pytest fixtures for inference-service unit tests."""

import sys
import os

sys.path.insert(0, os.path.join(os.path.dirname(__file__), ".."))

import pytest


class FakeRedis:
    """In-memory stand-in for the async Redis calls response_store makes
    (get / set with nx / delete / a pipeline of sets). Expiry is recorded
    but not enforced."""

    def __init__(self):
        self.data = {}
        self.ttl = {}
        self.fail = False

    def _check(self):
        if self.fail:
            raise ConnectionError("redis down")

    async def get(self, key):
        self._check()
        return self.data.get(key)

    async def set(self, key, value, ex=None, nx=False):
        self._check()
        if nx and key in self.data:
            return None
        self.data[key] = value
        self.ttl[key] = ex
        return True

    async def delete(self, *keys):
        self._check()
        return sum(1 for k in keys if self.data.pop(k, None) is not None)

    def pipeline(self, transaction=True):
        return _FakePipeline(self)


class _FakePipeline:
    def __init__(self, redis):
        self.redis, self.ops = redis, []

    async def __aenter__(self):
        return self

    async def __aexit__(self, *exc):
        return False

    def set(self, *args, **kwargs):
        self.ops.append((args, kwargs))

    async def execute(self):
        return [await self.redis.set(*a, **k) for a, k in self.ops]


@pytest.fixture(autouse=True)
def response_store_redis(monkeypatch):
    """Every test gets its own in-memory Redis for the Responses API store,
    so no test ever writes to a real Redis."""
    from services import response_store
    fake = FakeRedis()
    monkeypatch.setattr(response_store, "_get_redis", lambda: fake)
    return fake


@pytest.fixture
def asr_service():
    from services.asr_service import ASRTaskService
    return ASRTaskService(service_info={
        "name": "whisper", "endpoint": "http://triton:8000",
        "api_key": None, "adapter_config": {},
    })


@pytest.fixture
def tts_service():
    from services.tts_service import TTSTaskService
    return TTSTaskService(service_info={
        "name": "tts-model", "endpoint": "http://triton:8000",
        "api_key": None, "adapter_config": {},
    })


@pytest.fixture
def ner_service():
    from services.ner_service import NERTaskService
    return NERTaskService(service_info={
        "name": "ner-model", "endpoint": "http://triton:8000",
        "api_key": None, "adapter_config": {},
    })


@pytest.fixture
def transliteration_service():
    from services.transliteration_service import TransliterationTaskService
    return TransliterationTaskService(service_info={
        "name": "translit-model", "endpoint": "http://triton:8000",
        "api_key": None, "adapter_config": {},
    })


@pytest.fixture
def speaker_diarization_service():
    from services.speaker_diarization_service import SpeakerDiarizationTaskService
    return SpeakerDiarizationTaskService(service_info={
        "name": "sd-model", "endpoint": "http://triton:8000",
        "api_key": None, "adapter_config": {},
    })


@pytest.fixture
def llm_service():
    from services.llm_service import OpenAIProxyService
    return OpenAIProxyService()
