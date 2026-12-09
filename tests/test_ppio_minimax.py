import base64
import json
from pathlib import Path

import httpx
import pytest

from ai_video.config import get_settings

_CREATE_PATH = "/v3/minimax/v2/video_generation"
_QUERY_PATH = "/v3/minimax/v2/query/video_generation/t1"


@pytest.fixture(autouse=True)
def _clear_settings_cache():
    get_settings.cache_clear()
    yield
    get_settings.cache_clear()


def test_clamp_lite_duration_bounds():
    from ai_video.media.providers.ppio_minimax import clamp_lite_duration

    assert clamp_lite_duration(None) == 4
    assert clamp_lite_duration(1) == 4
    assert clamp_lite_duration(20) == 11
    assert clamp_lite_duration(6) == 6


def test_submit_video_duration_seconds_overrides_settings(tmp_path):
    """单镜 duration_seconds=6 时，POST body 的 duration 是 6，不用构造时的 VIDEO_DURATION。"""
    from ai_video.media.providers.ppio_minimax import PpioMinimaxVideoProvider

    seen: dict = {}

    def handler(request: httpx.Request) -> httpx.Response:
        if request.method == "POST":
            seen["body"] = json.loads(request.content)
            return httpx.Response(200, json={"task_id": "t1"})
        if request.url.path == _QUERY_PATH:
            return httpx.Response(
                200,
                json={
                    "task": {
                        "status": "succeeded",
                        "content": {"url": "https://cdn.test/v.mp4"},
                    }
                },
            )
        return httpx.Response(200, content=b"MP4DATA")

    provider = PpioMinimaxVideoProvider(
        api_key="vid-key",
        base_url="https://api.ppio.com",
        model="MiniMax-H3-Lite",
        resolution="480P",
        duration=4,
        ratio="16:9",
        transport=httpx.MockTransport(handler),
        poll_interval=0,
        poll_timeout=30,
    )
    provider.submit_video(
        prompt="猫走路",
        first_frame_uri=str(tmp_path / "missing.png"),
        output_path=tmp_path / "a.mp4",
        duration_seconds=6,
    )
    assert seen["body"]["duration"] == 6


def test_submit_video_polls_then_writes_file(tmp_path):
    from ai_video.media.providers.ppio_minimax import PpioMinimaxVideoProvider

    queries = {"n": 0}

    def handler(request: httpx.Request) -> httpx.Response:
        if request.method == "POST":
            assert request.url.path == _CREATE_PATH
            assert str(request.url) == f"https://api.ppio.com{_CREATE_PATH}"
            assert request.headers["authorization"] == "Bearer vid-key"
            body = json.loads(request.content)
            assert body["model"] == "MiniMax-H3-Lite"
            assert body["resolution"] == "480P"
            assert body["duration"] == 6
            assert body["ratio"] == "16:9"
            assert body["content"] == [{"type": "text", "text": "猫走路"}]
            return httpx.Response(200, json={"task_id": "t1"})
        if request.method == "GET" and request.url.path == _QUERY_PATH:
            queries["n"] += 1
            if queries["n"] == 1:
                return httpx.Response(200, json={"task": {"status": "queued"}})
            return httpx.Response(
                200,
                json={
                    "task": {
                        "status": "succeeded",
                        "content": {"url": "https://cdn.test/v.mp4"},
                    }
                },
            )
        assert request.method == "GET"
        assert str(request.url) == "https://cdn.test/v.mp4"
        return httpx.Response(200, content=b"MP4DATA")

    provider = PpioMinimaxVideoProvider(
        api_key="vid-key",
        base_url="https://api.ppio.com/v1",
        model="MiniMax-H3-Lite",
        resolution="480P",
        duration=6,
        ratio="16:9",
        transport=httpx.MockTransport(handler),
        poll_interval=0,
        poll_timeout=30,
    )
    out = tmp_path / "nested" / "a.mp4"
    task_id = provider.submit_video(
        prompt="猫走路",
        first_frame_uri=str(tmp_path / "missing.png"),
        output_path=out,
    )
    assert task_id == "t1"
    assert queries["n"] == 2
    assert out.read_bytes() == b"MP4DATA"
    assert provider.poll(provider_task_id=task_id) == "succeeded"
    assert provider.poll(provider_task_id="unknown") == "failed"


def test_local_first_frame_is_data_url_and_adaptive_ratio(tmp_path):
    from ai_video.media.providers.ppio_minimax import PpioMinimaxVideoProvider

    frame = tmp_path / "frame.png"
    frame.write_bytes(b"\x89PNG\r\n\x1a\nframe")
    seen: dict = {}

    def handler(request: httpx.Request) -> httpx.Response:
        if request.method == "POST":
            seen["body"] = json.loads(request.content)
            return httpx.Response(200, json={"task_id": "t1"})
        if request.url.path == _QUERY_PATH:
            return httpx.Response(
                200,
                json={
                    "task": {
                        "status": "succeeded",
                        "content": {"url": "https://cdn.test/v.mp4"},
                    }
                },
            )
        return httpx.Response(200, content=b"MP4DATA")

    provider = PpioMinimaxVideoProvider(
        api_key="vid-key",
        base_url="https://api.ppio.com",
        model="MiniMax-H3-Lite",
        resolution="480P",
        duration=20,
        ratio="16:9",
        transport=httpx.MockTransport(handler),
        poll_interval=0,
        poll_timeout=30,
    )
    provider.submit_video(
        prompt="走",
        first_frame_uri=frame.as_uri(),
        output_path=tmp_path / "a.mp4",
    )
    body = seen["body"]
    assert body["duration"] == 11
    assert body["ratio"] == "adaptive"
    assert body["content"][0] == {"type": "text", "text": "走"}
    image = body["content"][1]
    assert image["type"] == "image_url"
    assert image["role"] == "first_frame"
    url = image["image_url"]["url"]
    assert url.startswith("data:image/png;base64,")
    assert base64.b64decode(url.split(",", 1)[1]) == frame.read_bytes()


def test_storage_relative_first_frame_resolves_under_root(tmp_path):
    from ai_video.media.providers.ppio_minimax import PpioMinimaxVideoProvider

    root = tmp_path / "storage"
    frame = root / "frames" / "a.png"
    frame.parent.mkdir(parents=True)
    frame.write_bytes(b"PNGREL")
    seen: dict = {}

    def handler(request: httpx.Request) -> httpx.Response:
        if request.method == "POST":
            seen["body"] = json.loads(request.content)
            return httpx.Response(200, json={"task_id": "t1"})
        if request.url.path == _QUERY_PATH:
            return httpx.Response(
                200,
                json={
                    "task": {
                        "status": "succeeded",
                        "content": {"url": "https://cdn.test/v.mp4"},
                    }
                },
            )
        return httpx.Response(200, content=b"MP4DATA")

    provider = PpioMinimaxVideoProvider(
        api_key="vid-key",
        base_url="https://api.ppio.com",
        model="MiniMax-H3-Lite",
        resolution="480P",
        duration=4,
        ratio="16:9",
        storage_root=str(root),
        transport=httpx.MockTransport(handler),
        poll_interval=0,
        poll_timeout=30,
    )
    provider.submit_video(
        prompt="走",
        first_frame_uri="frames/a.png",
        output_path=tmp_path / "a.mp4",
    )
    url = seen["body"]["content"][1]["image_url"]["url"]
    assert base64.b64decode(url.split(",", 1)[1]) == b"PNGREL"
    assert seen["body"]["ratio"] == "adaptive"


def test_query_failed_raises(tmp_path):
    from ai_video.media.providers.ppio_minimax import PpioMinimaxVideoProvider

    def handler(request: httpx.Request) -> httpx.Response:
        if request.method == "POST":
            return httpx.Response(200, json={"task_id": "t1"})
        return httpx.Response(200, json={"task": {"status": "failed"}})

    provider = PpioMinimaxVideoProvider(
        api_key="vid-key",
        base_url="https://api.ppio.com",
        model="MiniMax-H3-Lite",
        resolution="480P",
        duration=4,
        ratio="16:9",
        transport=httpx.MockTransport(handler),
        poll_interval=0,
        poll_timeout=30,
    )
    out = tmp_path / "a.mp4"
    with pytest.raises(RuntimeError):
        provider.submit_video(
            prompt="走",
            first_frame_uri="file://missing.png",
            output_path=out,
        )
    assert not out.exists()


@pytest.mark.parametrize("video_provider", ["ppio", "minimax"])
def test_ppio_empty_key_reports_unconfigured(tmp_path, monkeypatch, video_provider):
    monkeypatch.setenv("IMAGE_PROVIDER", "stub")
    monkeypatch.setenv("VIDEO_PROVIDER", video_provider)
    monkeypatch.setenv("VIDEO_API_KEY", "")
    monkeypatch.setenv("MEDIA_MODE", "mock")
    get_settings.cache_clear()
    from ai_video.media.runtime import get_media_provider

    provider = get_media_provider()
    with pytest.raises(RuntimeError, match="未配置"):
        provider.submit_video(
            prompt="猫走路",
            first_frame_uri="file://x",
            output_path=tmp_path / "a.mp4",
        )
    assert not (tmp_path / "a.mp4").exists()


def test_ppio_ignores_legacy_video_api_base_url(tmp_path, monkeypatch):
    """VIDEO_API_BASE_URL 是旧 HTTP 适配器的完整 POST 地址，不能当作派欧云根。"""
    monkeypatch.setenv("IMAGE_PROVIDER", "stub")
    monkeypatch.setenv("VIDEO_PROVIDER", "ppio")
    monkeypatch.setenv("VIDEO_API_KEY", "vid-key")
    monkeypatch.setenv("VIDEO_BASE_URL", "https://api.ppio.com/v1")
    monkeypatch.setenv("VIDEO_API_BASE_URL", "https://vid.test/generate")
    monkeypatch.setenv("VIDEO_MODEL", "MiniMax-H3-Lite")
    monkeypatch.setenv("VIDEO_RESOLUTION", "480P")
    monkeypatch.setenv("VIDEO_DURATION", "6")
    monkeypatch.setenv("VIDEO_RATIO", "16:9")
    get_settings.cache_clear()
    from ai_video.media.providers.composite import CompositeMediaProvider
    from ai_video.media.runtime import get_media_provider

    def handler(request: httpx.Request) -> httpx.Response:
        if request.method == "POST":
            assert str(request.url) == f"https://api.ppio.com{_CREATE_PATH}"
            assert "vid.test" not in str(request.url)
            return httpx.Response(200, json={"task_id": "t1"})
        if request.url.path == _QUERY_PATH:
            return httpx.Response(
                200,
                json={
                    "task": {
                        "status": "succeeded",
                        "content": {"url": "https://cdn.test/v.mp4"},
                    }
                },
            )
        return httpx.Response(200, content=b"MP4DATA")

    provider = get_media_provider()
    assert isinstance(provider, CompositeMediaProvider)
    provider._video._transport = httpx.MockTransport(handler)
    out = tmp_path / "a.mp4"
    task_id = provider.submit_video(
        prompt="猫走路",
        first_frame_uri=str(tmp_path / "missing.png"),
        output_path=out,
    )
    assert out.read_bytes() == b"MP4DATA"
    assert provider.poll(provider_task_id=task_id) == "succeeded"
