import base64
import json
import os
import wave

import httpx
import pytest

from ai_video.config import get_settings


@pytest.fixture(autouse=True)
def _clear_settings_cache():
    get_settings.cache_clear()
    yield
    get_settings.cache_clear()


def test_mock_provider_writes_valid_wav(tmp_path):
    from ai_video.audio.providers.mock import MockAudioProvider

    provider = MockAudioProvider()
    out = tmp_path / "nested" / "a.wav"
    task_id = provider.submit_speech(text="你好", output_path=out)
    assert out.exists()
    data = out.read_bytes()
    assert data[:4] == b"RIFF"
    assert data[8:12] == b"WAVE"
    with wave.open(str(out), "rb") as wav:
        assert wav.getnchannels() >= 1
        assert wav.getsampwidth() >= 1
        assert wav.getframerate() > 0
        assert wav.getnframes() > 0
    assert provider.poll(provider_task_id=task_id) == "succeeded"
    assert provider.poll(provider_task_id="unknown") == "succeeded"


def test_get_audio_provider_defaults_to_mock(tmp_path, monkeypatch):
    monkeypatch.setenv("AUDIO_MODE", "mock")
    monkeypatch.delenv("AUDIO_PROVIDER", raising=False)
    get_settings.cache_clear()
    from ai_video.audio.providers.mock import MockAudioProvider
    from ai_video.audio.runtime import get_audio_provider

    provider = get_audio_provider()
    assert isinstance(provider, MockAudioProvider)
    out = tmp_path / "a.wav"
    task_id = provider.submit_speech(text="hello", output_path=out)
    assert out.exists()
    assert provider.poll(provider_task_id=task_id) == "succeeded"


def test_real_provider_requires_key_and_url(tmp_path):
    """旧 HTTP 适配器直接构造。AUDIO_MODE=real 不再从工厂返回它。"""
    from ai_video.audio.providers.http_adapter import HttpAudioProvider

    provider = HttpAudioProvider(
        audio_api_key="",
        audio_api_base_url="",
        audio_api_model="tts-model",
    )
    with pytest.raises(RuntimeError, match="AUDIO_API_KEY"):
        provider.submit_speech(text="hi", output_path=tmp_path / "a.wav")

    provider = HttpAudioProvider(
        audio_api_key="audio-key",
        audio_api_base_url="",
        audio_api_model="tts-model",
    )
    with pytest.raises(RuntimeError, match="AUDIO_API_BASE_URL"):
        provider.submit_speech(text="hi", output_path=tmp_path / "a.wav")


def _adapter(**overrides):
    from ai_video.audio.providers.http_adapter import HttpAudioProvider

    params = {
        "audio_api_key": "audio-key",
        "audio_api_base_url": "https://tts.test/generate",
        "audio_api_model": "tts-model",
        "retry_backoff": 0,
    }
    params.update(overrides)
    return HttpAudioProvider(**params)


def test_http_adapter_posts_text_and_writes_file(tmp_path):
    payload = base64.b64encode(b"WAVDATA").decode()

    def handler(request: httpx.Request) -> httpx.Response:
        body = json.loads(request.content)
        assert str(request.url) == "https://tts.test/generate"
        assert request.headers["authorization"] == "Bearer audio-key"
        assert body == {"model": "tts-model", "text": "你好"}
        return httpx.Response(
            200,
            json={
                "task_id": "task-tts",
                "status": "succeeded",
                "content_base64": payload,
            },
        )

    provider = _adapter(transport=httpx.MockTransport(handler))
    out = tmp_path / "a.wav"
    task_id = provider.submit_speech(text="你好", output_path=out)
    assert task_id == "task-tts"
    assert out.read_bytes() == b"WAVDATA"
    assert provider.poll(provider_task_id=task_id) == "succeeded"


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
    out = tmp_path / "a.wav"
    task_id = provider.submit_speech(text="hi", output_path=out)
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
        provider.submit_speech(text="hi", output_path=tmp_path / "a.wav")
    assert calls == 3
    assert not (tmp_path / "a.wav").exists()


def test_http_adapter_does_not_retry_client_error(tmp_path):
    calls = 0

    def handler(_: httpx.Request) -> httpx.Response:
        nonlocal calls
        calls += 1
        return httpx.Response(400, json={"error": "bad text"})

    provider = _adapter(transport=httpx.MockTransport(handler))
    with pytest.raises(httpx.HTTPStatusError):
        provider.submit_speech(text="hi", output_path=tmp_path / "a.wav")
    assert calls == 1


def test_http_adapter_poll_maps_running_status(tmp_path):
    def handler(_: httpx.Request) -> httpx.Response:
        return httpx.Response(
            200,
            json={"task_id": "task-run", "status": "running"},
        )

    provider = _adapter(transport=httpx.MockTransport(handler))
    task_id = provider.submit_speech(text="hi", output_path=tmp_path / "a.wav")
    assert task_id == "task-run"
    assert provider.poll(provider_task_id=task_id) == "running"
    assert not (tmp_path / "a.wav").exists()


@pytest.mark.audio
def test_real_tts_skipped_unless_audio_mode_real():
    if os.environ.get("AUDIO_MODE", "mock") != "real":
        pytest.skip(
            "默认跳过旧 HTTP TTS 冒烟。需 AUDIO_MODE=real 且 AUDIO_API_KEY、AUDIO_API_BASE_URL；不证明千问。"
        )
    missing = [
        name
        for name in ("AUDIO_API_KEY", "AUDIO_API_BASE_URL")
        if not os.environ.get(name)
    ]
    if missing:
        pytest.skip("真 TTS 缺少配置：" + ", ".join(missing))

    from ai_video.audio.providers.http_adapter import HttpAudioProvider

    provider = HttpAudioProvider(
        audio_api_key=os.environ["AUDIO_API_KEY"],
        audio_api_base_url=os.environ["AUDIO_API_BASE_URL"],
        audio_api_model=os.environ.get("AUDIO_API_MODEL", ""),
    )
    assert isinstance(provider, HttpAudioProvider)
