"""Shared pytest fixtures for inference-service unit tests."""

import sys
import os

sys.path.insert(0, os.path.join(os.path.dirname(__file__), ".."))

import pytest


class FakeRedis:
    """In-memory stand-in for the async Redis calls response_store makes
    (get / set with nx / delete / the pending sorted set / a pipeline of
    those writes). Expiry is recorded but not enforced."""

    def __init__(self):
        self.data = {}
        self.ttl = {}
        self.zsets = {}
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

    async def zadd(self, key, mapping, nx=False, xx=False):
        self._check()
        zset = self.zsets.setdefault(key, {})
        added = 0
        for member, score in mapping.items():
            if (nx and member in zset) or (xx and member not in zset):
                continue
            added += member not in zset
            zset[member] = score
        return added

    async def zrem(self, key, *members):
        self._check()
        zset = self.zsets.get(key, {})
        return sum(1 for m in members if zset.pop(m, None) is not None)

    async def zscore(self, key, member):
        self._check()
        return self.zsets.get(key, {}).get(member)

    async def zrange(self, key, start, end, withscores=False):
        self._check()
        items = sorted(self.zsets.get(key, {}).items(), key=lambda kv: kv[1])
        items = items[start:None if end == -1 else end + 1]
        return items if withscores else [m for m, _ in items]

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
        self.ops.append(("set", args, kwargs))

    def zadd(self, *args, **kwargs):
        self.ops.append(("zadd", args, kwargs))

    def zrem(self, *args, **kwargs):
        self.ops.append(("zrem", args, kwargs))

    async def execute(self):
        return [await getattr(self.redis, op)(*a, **k) for op, a, k in self.ops]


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
