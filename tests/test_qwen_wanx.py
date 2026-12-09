import json
from pathlib import Path

import httpx
import pytest

_GENERATION_SUFFIX = "/api/v1/services/aigc/multimodal-generation/generation"


def test_submit_image_posts_text_only_and_downloads(tmp_path):
    from ai_video.media.providers.qwen_wanx import QwenWanxImageProvider

    def handler(request: httpx.Request) -> httpx.Response:
        if request.method == "POST":
            assert str(request.url).endswith(_GENERATION_SUFFIX)
            assert request.headers["authorization"] == "Bearer qwen-key"
            body = json.loads(request.content)
            assert body["model"] == "wan2.7-image"
            assert body["parameters"]["size"] == "1920*1080"
            assert body["parameters"]["n"] == 1
            assert body["parameters"]["watermark"] is False
            content = body["input"]["messages"][0]["content"]
            assert content == [{"text": "一只猫"}]
            return httpx.Response(
                200,
                json={
                    "output": {
                        "choices": [
                            {
                                "message": {
                                    "content": [
                                        {"image": "https://cdn.test/a.png"}
                                    ]
                                }
                            }
                        ]
                    }
                },
            )
        assert request.method == "GET"
        assert str(request.url) == "https://cdn.test/a.png"
        return httpx.Response(200, content=b"PNGDATA")

    provider = QwenWanxImageProvider(
        api_key="qwen-key",
        base_url="https://token-plan.cn-beijing.maas.aliyuncs.com/compatible-mode/v1",
        model="wan2.7-image",
        size="1.5K",
        ratio="16:9",
        transport=httpx.MockTransport(handler),
    )
    out = tmp_path / "nested" / "a.png"
    task_id = provider.submit_image(prompt="一只猫", output_path=out)
    assert out.read_bytes() == b"PNGDATA"
    assert provider.poll(provider_task_id=task_id) == "succeeded"
    assert provider.poll(provider_task_id="unknown") == "failed"


def test_submit_image_missing_key_is_chinese():
    from ai_video.media.providers.qwen_wanx import QwenWanxImageProvider

    provider = QwenWanxImageProvider(
        api_key="  ",
        base_url="https://token-plan.cn-beijing.maas.aliyuncs.com/compatible-mode/v1",
        model="wan2.7-image",
        size="1.5K",
        ratio="16:9",
    )
    with pytest.raises(RuntimeError, match="QWEN_API_KEY|未配置"):
        provider.submit_image(prompt="cat", output_path=Path("a.png"))


def test_composite_poll_succeeds_when_either_side_succeeded():
    from ai_video.media.providers.composite import CompositeMediaProvider

    class _Image:
        def submit_image(self, *, prompt, output_path):
            del prompt, output_path
            return "img-1"

        def poll(self, *, provider_task_id):
            if provider_task_id == "img-1":
                return "succeeded"
            return "failed"

    class _Video:
        def submit_video(self, *, prompt, first_frame_uri, output_path, duration_seconds=None):
            del prompt, first_frame_uri, output_path, duration_seconds
            return "vid-1"

        def poll(self, *, provider_task_id):
            if provider_task_id == "vid-1":
                return "succeeded"
            return "failed"

    provider = CompositeMediaProvider(image=_Image(), video=_Video())
    assert provider.submit_image(prompt="cat", output_path=None) == "img-1"
    assert provider.submit_video(
        prompt="walk", first_frame_uri="file://x", output_path=None
    ) == "vid-1"
    assert provider.poll(provider_task_id="img-1") == "succeeded"
    assert provider.poll(provider_task_id="vid-1") == "succeeded"
    assert provider.poll(provider_task_id="missing") == "failed"


def test_composite_poll_ignores_video_side_that_always_succeeds():
    from ai_video.media.providers.composite import CompositeMediaProvider

    class _Image:
        def submit_image(self, *, prompt, output_path):
            del prompt, output_path
            return "img-1"

        def poll(self, *, provider_task_id):
            if provider_task_id == "img-1":
                return "succeeded"
            return "failed"

    class _AlwaysSucceedVideo:
        def submit_video(self, *, prompt, first_frame_uri, output_path, duration_seconds=None):
            del prompt, first_frame_uri, output_path, duration_seconds
            return "vid-1"

        def poll(self, *, provider_task_id):
            del provider_task_id
            return "succeeded"

    provider = CompositeMediaProvider(image=_Image(), video=_AlwaysSucceedVideo())
    assert provider.submit_image(prompt="cat", output_path=None) == "img-1"
    assert provider.submit_video(
        prompt="walk", first_frame_uri="file://x", output_path=None
    ) == "vid-1"
    assert provider.poll(provider_task_id="img-1") == "succeeded"
    assert provider.poll(provider_task_id="vid-1") == "succeeded"
    assert provider.poll(provider_task_id="unknown") != "succeeded"
