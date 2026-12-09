import base64
import json

import httpx
import pytest

from ai_video.config import get_settings


@pytest.fixture(autouse=True)
def _clear_settings_cache():
    get_settings.cache_clear()
    yield
    get_settings.cache_clear()


def test_mock_provider_writes_image(tmp_path):
    from ai_video.media.providers.mock import MockMediaProvider

    provider = MockMediaProvider()
    out = tmp_path / "a.png"
    task_id = provider.submit_image(prompt="cat", output_path=out)
    assert out.exists()
    assert out.stat().st_size > 0
    assert out.read_bytes()[:8] == b"\x89PNG\r\n\x1a\n"
    assert provider.poll(provider_task_id=task_id) == "succeeded"


def test_mock_provider_writes_video_and_poll_always_succeeds(tmp_path):
    from ai_video.media.providers.mock import MockMediaProvider

    provider = MockMediaProvider()
    out = tmp_path / "nested" / "a.mp4"
    task_id = provider.submit_video(
        prompt="cat walks",
        first_frame_uri="file://x",
        output_path=out,
    )
    assert out.exists()
    assert b"ftyp" in out.read_bytes()[:64]
    assert provider.poll(provider_task_id=task_id) == "succeeded"
    assert provider.poll(provider_task_id="unknown") == "succeeded"


def test_build_video_prompt_schema():
    from ai_video.media.prompts import build_video_prompt

    data = build_video_prompt(
        shot={"shot_number": 1},
        first_frame_uri="file://x",
        storyboard_shot={"visual_description": "猫走路"},
    )
    assert data["schema_version"] == "1"
    assert "prompt" in data
    assert "猫走路" in data["prompt"]
    assert "file://x" in data["prompt"]


def test_build_video_prompt_includes_revision_note():
    from ai_video.media.prompts import build_video_prompt

    data = build_video_prompt(
        shot={"shot_number": 1},
        first_frame_uri="file://x",
        storyboard_shot={"visual_description": "猫走路"},
        revision_note="镜头再慢一点",
    )
    assert "镜头再慢一点" in data["prompt"]


def test_get_media_provider_defaults_to_mock(tmp_path, monkeypatch):
    monkeypatch.setenv("MEDIA_MODE", "mock")
    get_settings.cache_clear()
    from ai_video.media.providers.mock import MockMediaProvider
    from ai_video.media.runtime import get_media_provider

    provider = get_media_provider()
    assert isinstance(provider, MockMediaProvider)
    out = tmp_path / "a.png"
    task_id = provider.submit_image(prompt="cat", output_path=out)
    assert out.exists()
    assert provider.poll(provider_task_id=task_id) == "succeeded"


def test_qwen_image_provider_requires_key(tmp_path, monkeypatch):
    monkeypatch.setenv("IMAGE_PROVIDER", "qwen")
    monkeypatch.setenv("VIDEO_PROVIDER", "stub")
    monkeypatch.setenv("QWEN_API_KEY", "")
    monkeypatch.setenv("IMAGE_API_KEY", "")
    get_settings.cache_clear()
    from ai_video.media.providers.composite import CompositeMediaProvider
    from ai_video.media.runtime import get_media_provider

    provider = get_media_provider()
    assert isinstance(provider, CompositeMediaProvider)
    with pytest.raises(RuntimeError, match="QWEN_API_KEY|未配置"):
        provider.submit_image(prompt="cat", output_path=tmp_path / "a.png")


def test_video_stub_stays_playable_even_with_video_api_key(tmp_path, monkeypatch):
    monkeypatch.setenv("MEDIA_MODE", "mock")
    monkeypatch.setenv("IMAGE_PROVIDER", "stub")
    monkeypatch.setenv("VIDEO_PROVIDER", "stub")
    monkeypatch.setenv("VIDEO_API_KEY", "secret")
    get_settings.cache_clear()
    from ai_video.media.providers.mock import MockMediaProvider
    from ai_video.media.runtime import get_media_provider

    provider = get_media_provider()
    assert isinstance(provider, MockMediaProvider)
    out = tmp_path / "a.mp4"
    provider.submit_video(
        prompt="cat",
        first_frame_uri="file://x",
        output_path=out,
    )
    assert b"ftyp" in out.read_bytes()[:64]


def test_real_provider_requires_key(tmp_path, monkeypatch):
    monkeypatch.setenv("MEDIA_MODE", "real")
    monkeypatch.delenv("IMAGE_PROVIDER", raising=False)
    monkeypatch.setenv("VIDEO_PROVIDER", "stub")
    monkeypatch.setenv("IMAGE_API_KEY", "")
    monkeypatch.setenv("QWEN_API_KEY", "")
    monkeypatch.setenv("VIDEO_API_KEY", "")
    get_settings.cache_clear()
    from ai_video.media.runtime import get_media_provider

    provider = get_media_provider()
    with pytest.raises(RuntimeError, match="QWEN_API_KEY|未配置"):
        provider.submit_image(prompt="cat", output_path=tmp_path / "a.png")
    out = tmp_path / "a.mp4"
    provider.submit_video(
        prompt="cat",
        first_frame_uri="file://x",
        output_path=out,
    )
    assert b"ftyp" in out.read_bytes()[:64]


def test_empty_image_provider_with_media_mode_real_opens_qwen(tmp_path, monkeypatch):
    monkeypatch.setenv("MEDIA_MODE", "real")
    monkeypatch.setenv("IMAGE_PROVIDER", "")
    monkeypatch.setenv("VIDEO_PROVIDER", "stub")
    monkeypatch.setenv("IMAGE_API_KEY", "")
    monkeypatch.setenv("QWEN_API_KEY", "")
    get_settings.cache_clear()
    from ai_video.media.runtime import get_media_provider

    provider = get_media_provider()
    with pytest.raises(RuntimeError, match="QWEN_API_KEY|未配置"):
        provider.submit_image(prompt="cat", output_path=tmp_path / "a.png")


def test_unrecognized_image_provider_raises_and_skips_mock_png(tmp_path, monkeypatch):
    monkeypatch.setenv("IMAGE_PROVIDER", "openai")
    monkeypatch.setenv("MEDIA_MODE", "mock")
    monkeypatch.setenv("VIDEO_PROVIDER", "stub")
    get_settings.cache_clear()
    from ai_video.media.runtime import get_media_provider

    out = tmp_path / "a.png"
    with pytest.raises(RuntimeError, match="未接入"):
        provider = get_media_provider()
        provider.submit_image(prompt="cat", output_path=out)
    assert not out.exists()


def test_qwen_composite_unknown_poll_is_not_succeeded(monkeypatch):
    monkeypatch.setenv("IMAGE_PROVIDER", "qwen")
    monkeypatch.setenv("VIDEO_PROVIDER", "stub")
    monkeypatch.setenv("QWEN_API_KEY", "dummy-key")
    monkeypatch.setenv("IMAGE_API_KEY", "")
    get_settings.cache_clear()
    from ai_video.media.runtime import get_media_provider

    provider = get_media_provider()
    assert provider.poll(provider_task_id="unknown") != "succeeded"


@pytest.mark.parametrize("image_provider", ["stub", "mock"])
def test_explicit_stub_image_never_calls_qwen(tmp_path, monkeypatch, image_provider):
    monkeypatch.setenv("IMAGE_PROVIDER", image_provider)
    monkeypatch.setenv("MEDIA_MODE", "real")
    monkeypatch.setenv("VIDEO_PROVIDER", "stub")
    monkeypatch.setenv("QWEN_API_KEY", "")
    monkeypatch.setenv("IMAGE_API_KEY", "")
    get_settings.cache_clear()
    from ai_video.media.providers.composite import CompositeMediaProvider
    from ai_video.media.providers.mock import MockMediaProvider
    from ai_video.media.runtime import get_media_provider

    provider = get_media_provider()
    assert isinstance(provider, (MockMediaProvider, CompositeMediaProvider))
    out = tmp_path / "a.png"
    task_id = provider.submit_image(prompt="cat", output_path=out)
    assert out.read_bytes()[:8] == b"\x89PNG\r\n\x1a\n"
    assert provider.poll(provider_task_id=task_id) == "succeeded"


def test_unknown_video_provider_raises_not_wired(monkeypatch):
    monkeypatch.setenv("IMAGE_PROVIDER", "stub")
    monkeypatch.setenv("VIDEO_PROVIDER", "openai")
    monkeypatch.setenv("MEDIA_MODE", "mock")
    get_settings.cache_clear()
    from ai_video.media.runtime import get_media_provider

    with pytest.raises(RuntimeError, match="未接入"):
        get_media_provider()


def test_ppio_empty_key_is_unconfigured_not_playable_stub(tmp_path, monkeypatch):
    monkeypatch.setenv("IMAGE_PROVIDER", "stub")
    monkeypatch.setenv("VIDEO_PROVIDER", "ppio")
    monkeypatch.setenv("MEDIA_MODE", "mock")
    monkeypatch.setenv("VIDEO_API_KEY", "")
    get_settings.cache_clear()
    from ai_video.media.runtime import get_media_provider

    provider = get_media_provider()
    out = tmp_path / "a.mp4"
    with pytest.raises(RuntimeError, match="未配置"):
        provider.submit_video(
            prompt="cat",
            first_frame_uri="file://x",
            output_path=out,
        )
    assert not out.exists()


def test_qwen_image_url_ignores_image_api_base_url(tmp_path, monkeypatch):
    """IMAGE_API_BASE_URL 是旧 HTTP 适配器的完整 POST 地址，不能覆盖千问根。"""
    qwen_base = "https://token-plan.cn-beijing.maas.aliyuncs.com/compatible-mode/v1"
    monkeypatch.setenv("IMAGE_PROVIDER", "qwen")
    monkeypatch.setenv("VIDEO_PROVIDER", "stub")
    monkeypatch.setenv("IMAGE_API_BASE_URL", "https://img.test/generate")
    monkeypatch.setenv("QWEN_BASE_URL", qwen_base)
    monkeypatch.setenv("IMAGE_API_KEY", "image-key")
    monkeypatch.setenv("QWEN_API_KEY", "qwen-key")
    get_settings.cache_clear()
    from ai_video.media.providers.composite import CompositeMediaProvider
    from ai_video.media.qwen_urls import qwen_service_root
    from ai_video.media.runtime import get_media_provider

    generation = "/api/v1/services/aigc/multimodal-generation/generation"
    image_url = f"{qwen_service_root(qwen_base)}{generation}"

    def handler(request: httpx.Request) -> httpx.Response:
        if request.method == "POST":
            assert str(request.url) == image_url
            assert "img.test" not in str(request.url)
            assert request.headers["authorization"] == "Bearer image-key"
            return httpx.Response(
                200,
                json={
                    "output": {
                        "choices": [
                            {
                                "message": {
                                    "content": [{"image": "https://cdn.test/a.png"}]
                                }
                            }
                        ]
                    }
                },
            )
        return httpx.Response(200, content=b"PNGDATA")

    provider = get_media_provider()
    assert isinstance(provider, CompositeMediaProvider)
    provider._image._transport = httpx.MockTransport(handler)
    out = tmp_path / "a.png"
    provider.submit_image(prompt="一只猫", output_path=out)
    assert out.read_bytes() == b"PNGDATA"


def _adapter(**overrides):
    from ai_video.media.providers.http_adapter import HttpMediaProvider

    params = {
        "image_api_key": "img-key",
        "image_api_base_url": "https://img.test/generate",
        "image_api_model": "img-model",
        "video_api_key": "vid-key",
        "video_api_base_url": "https://vid.test/generate",
        "video_api_model": "vid-model",
        "retry_backoff": 0,
    }
    params.update(overrides)
    return HttpMediaProvider(**params)


def test_http_adapter_posts_image_and_writes_file(tmp_path):
    payload = base64.b64encode(b"PNGDATA").decode()

    def handler(request: httpx.Request) -> httpx.Response:
        body = json.loads(request.content)
        assert str(request.url) == "https://img.test/generate"
        assert request.headers["authorization"] == "Bearer img-key"
        assert body == {"model": "img-model", "prompt": "cat"}
        return httpx.Response(
            200,
            json={
                "task_id": "task-img",
                "status": "succeeded",
                "content_base64": payload,
            },
        )

    provider = _adapter(transport=httpx.MockTransport(handler))
    out = tmp_path / "a.png"
    task_id = provider.submit_image(prompt="cat", output_path=out)
    assert task_id == "task-img"
    assert out.read_bytes() == b"PNGDATA"
    assert provider.poll(provider_task_id=task_id) == "succeeded"


def test_http_adapter_posts_video_with_first_frame(tmp_path):
    payload = base64.b64encode(b"MP4DATA").decode()

    def handler(request: httpx.Request) -> httpx.Response:
        body = json.loads(request.content)
        assert str(request.url) == "https://vid.test/generate"
        assert request.headers["authorization"] == "Bearer vid-key"
        assert body["prompt"] == "walk"
        assert body["first_frame_uri"] == "file://frame.png"
        assert body["model"] == "vid-model"
        return httpx.Response(
            200,
            json={
                "task_id": "task-vid",
                "status": "succeeded",
                "content_base64": payload,
            },
        )

    provider = _adapter(transport=httpx.MockTransport(handler))
    out = tmp_path / "a.mp4"
    task_id = provider.submit_video(
        prompt="walk",
        first_frame_uri="file://frame.png",
        output_path=out,
    )
    assert task_id == "task-vid"
    assert out.read_bytes() == b"MP4DATA"


def test_http_adapter_retries_5xx_twice_then_succeeds(tmp_path):
    calls = 0
    payload = base64.b64encode(b"OK").decode()

    def handler(_: httpx.Request) -> httpx.Response:
        nonlocal calls
        calls += 1
        if calls <= 2:
            return httpx.Response(503, json={"error": "unavailable"})
        return httpx.Response(
            200,
            json={
                "task_id": "task-retry",
                "status": "succeeded",
                "content_base64": payload,
            },
        )

    provider = _adapter(transport=httpx.MockTransport(handler))
    out = tmp_path / "a.png"
    task_id = provider.submit_image(prompt="cat", output_path=out)
    assert task_id == "task-retry"
    assert calls == 3
    assert out.read_bytes() == b"OK"


def test_http_adapter_fails_after_two_retries(tmp_path):
    calls = 0

    def handler(_: httpx.Request) -> httpx.Response:
        nonlocal calls
        calls += 1
        return httpx.Response(502, json={"error": "bad gateway"})

    provider = _adapter(transport=httpx.MockTransport(handler))
    with pytest.raises(httpx.HTTPStatusError):
        provider.submit_image(prompt="cat", output_path=tmp_path / "a.png")
    assert calls == 3
    assert not (tmp_path / "a.png").exists()


def test_http_adapter_does_not_retry_client_error(tmp_path):
    calls = 0

    def handler(_: httpx.Request) -> httpx.Response:
        nonlocal calls
        calls += 1
        return httpx.Response(400, json={"error": "bad prompt"})

    provider = _adapter(transport=httpx.MockTransport(handler))
    with pytest.raises(httpx.HTTPStatusError):
        provider.submit_image(prompt="cat", output_path=tmp_path / "a.png")
    assert calls == 1


def test_http_adapter_poll_maps_running_status(tmp_path):
    def handler(_: httpx.Request) -> httpx.Response:
        return httpx.Response(
            200,
            json={"task_id": "task-run", "status": "running"},
        )

    provider = _adapter(transport=httpx.MockTransport(handler))
    task_id = provider.submit_image(prompt="cat", output_path=tmp_path / "a.png")
    assert task_id == "task-run"
    assert provider.poll(provider_task_id=task_id) == "running"
    assert not (tmp_path / "a.png").exists()
