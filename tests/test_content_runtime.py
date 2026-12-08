import json

import httpx
import pytest

from ai_video.agents.providers.openai_compatible import OpenAICompatibleProvider
from ai_video.agents.runtime import run_content_step


def test_mock_runtime_returns_valid_story():
    output = run_content_step(
        role="story",
        source_prompt="一只猫的旅行",
        upstream_artifacts=[{"title": "前序创意简报"}],
    )

    assert output["schema_version"] == "1"
    assert output["source_prompt"] == "一只猫的旅行"
    assert output["beats"]


def test_openai_provider_requires_api_key():
    with pytest.raises(ValueError, match="CONTENT_LLM_API_KEY"):
        OpenAICompatibleProvider(
            api_key="",
            base_url="https://example.test/v1",
            model="test-model",
        )


def test_openai_provider_reads_json_response():
    def handler(request: httpx.Request) -> httpx.Response:
        body = json.loads(request.content)
        assert request.url == "https://example.test/v1/chat/completions"
        assert request.headers["authorization"] == "Bearer secret"
        assert body["response_format"] == {"type": "json_object"}
        return httpx.Response(
            200,
            json={
                "choices": [
                    {"message": {"content": '{"schema_version":"1","title":"猫"}'}}
                ]
            },
        )

    provider = OpenAICompatibleProvider(
        api_key="secret",
        base_url="https://example.test/v1/",
        model="test-model",
        transport=httpx.MockTransport(handler),
    )

    output = provider.generate_json(
        system="系统提示",
        user="用户提示",
        schema_name="story",
    )

    assert output == {"schema_version": "1", "title": "猫"}


def test_openai_provider_retries_once_for_invalid_json():
    calls = 0

    def handler(_: httpx.Request) -> httpx.Response:
        nonlocal calls
        calls += 1
        content = "not-json" if calls == 1 else '{"ok":true}'
        return httpx.Response(
            200,
            json={"choices": [{"message": {"content": content}}]},
        )

    provider = OpenAICompatibleProvider(
        api_key="secret",
        base_url="https://example.test/v1",
        model="test-model",
        transport=httpx.MockTransport(handler),
    )

    assert provider.generate_json(system="s", user="u", schema_name="story") == {
        "ok": True
    }
    assert calls == 2


class InvalidStoryProvider:
    def generate_json(self, *, system: str, user: str, schema_name: str) -> dict:
        return {"schema_version": "1"}


def test_runtime_validates_provider_output():
    with pytest.raises(ValueError, match="story"):
        run_content_step(
            role="story",
            source_prompt="猫",
            upstream_artifacts=[],
            provider=InvalidStoryProvider(),
        )
