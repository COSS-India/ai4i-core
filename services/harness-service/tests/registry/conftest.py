"""Registry test support: model tool capability comes from platform-core's
model management API, so tests register what each model service reports."""

from typing import Dict

import pytest

from app.registry.services import model_capability
from app.registry.services.publish_validation import ModelServiceInfo

# service_id -> what model management reports for it; unknown ids are "not found".
MODEL_SERVICES: Dict[str, ModelServiceInfo] = {}


def register_model_service(
    service_id: str, *, published: bool = True, supports_tools: bool = True, supports_parallel_tool_calls: bool = False
) -> str:
    MODEL_SERVICES[service_id] = ModelServiceInfo(
        is_published=published,
        supports_tools=supports_tools,
        supports_parallel_tool_calls=supports_parallel_tool_calls,
    )
    return service_id


@pytest.fixture(autouse=True)
def _model_capability(monkeypatch):
    async def fetch(_http_client, service_id: str):
        return MODEL_SERVICES.get(service_id)

    monkeypatch.setattr(model_capability, "fetch", fetch)
    yield
    MODEL_SERVICES.clear()
