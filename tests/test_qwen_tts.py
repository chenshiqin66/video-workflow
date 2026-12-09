import json
from pathlib import Path

import httpx
import pytest

from ai_video.config import get_settings

_SPEECH_PATH = "/api/v1/services/audio/tts/SpeechSynthesizer"


@pytest.fixture(autouse=True)
def _clear_settings_cache():
    get_settings.cache_clear()
    yield
    get_settings.cache_clear()


def test_submit_speech_posts_text_and_downloads(tmp_path):
    from ai_video.audio.providers.qwen_tts import QwenTtsProvider

    def handler(request: httpx.Request) -> httpx.Response:
        if request.method == "POST":
            assert request.url.path == _SPEECH_PATH
            assert str(request.url).startswith(
                "https://token-plan.cn-beijing.maas.aliyuncs.com"
            )
            assert request.headers["authorization"] == "Bearer qwen-key"
            body = json.loads(request.content)
            assert body["model"] == "qwen-audio-3.0-tts-plus"
            assert body["input"]["text"] == "你好"
            assert body["input"]["voice"] == "longanlingxin"
            assert body["input"]["format"] == "wav"
            assert body["input"]["sample_rate"] == 24000
            return httpx.Response(
                200,
                json={"output": {"audio": {"url": "https://cdn.test/a.wav"}}},
            )
        assert request.method == "GET"
        assert str(request.url) == "https://cdn.test/a.wav"
        return httpx.Response(200, content=b"WAVDATA")

    provider = QwenTtsProvider(
        api_key="qwen-key",
        base_url="https://token-plan.cn-beijing.maas.aliyuncs.com/compatible-mode/v1",
        model="qwen-audio-3.0-tts-plus",
        voice="longanlingxin",
        sample_rate=24000,
        transport=httpx.MockTransport(handler),
    )
    assert provider._timeout == 300.0
    out = tmp_path / "nested" / "a.wav"
    task_id = provider.submit_speech(text="你好", output_path=out)
    assert out.read_bytes() == b"WAVDATA"
    assert provider.poll(provider_task_id=task_id) == "succeeded"
    assert provider.poll(provider_task_id="unknown") == "failed"


def test_submit_speech_missing_key_is_chinese():
    from ai_video.audio.providers.qwen_tts import QwenTtsProvider

    provider = QwenTtsProvider(
        api_key="  ",
        base_url="https://token-plan.cn-beijing.maas.aliyuncs.com/compatible-mode/v1",
        model="qwen-audio-3.0-tts-plus",
        voice="longanlingxin",
        sample_rate=24000,
    )
    with pytest.raises(RuntimeError, match="QWEN_API_KEY|未配置"):
        provider.submit_speech(text="hi", output_path=Path("a.wav"))


def test_qwen_audio_provider_requires_key(tmp_path, monkeypatch):
    monkeypatch.setenv("AUDIO_PROVIDER", "qwen")
    monkeypatch.setenv("AUDIO_API_KEY", "")
    monkeypatch.setenv("QWEN_API_KEY", "")
    get_settings.cache_clear()
    from ai_video.audio.providers.qwen_tts import QwenTtsProvider
    from ai_video.audio.runtime import get_audio_provider

    provider = get_audio_provider()
    assert isinstance(provider, QwenTtsProvider)
    with pytest.raises(RuntimeError, match="QWEN_API_KEY|未配置"):
        provider.submit_speech(text="hi", output_path=tmp_path / "a.wav")


def test_audio_mode_real_without_provider_uses_qwen(monkeypatch):
    monkeypatch.setenv("AUDIO_MODE", "real")
    monkeypatch.delenv("AUDIO_PROVIDER", raising=False)
    monkeypatch.setenv("AUDIO_MODEL", "from-audio-model")
    monkeypatch.setenv("AUDIO_API_MODEL", "legacy-http-model")
    monkeypatch.setenv("AUDIO_API_KEY", "")
    monkeypatch.setenv("QWEN_API_KEY", "shared-key")
    monkeypatch.setenv("AUDIO_VOICE", "longxiaochun")
    monkeypatch.setenv("AUDIO_SAMPLE_RATE", "16000")
    get_settings.cache_clear()
    from ai_video.audio.providers.qwen_tts import QwenTtsProvider
    from ai_video.audio.runtime import get_audio_provider

    provider = get_audio_provider()
    assert isinstance(provider, QwenTtsProvider)
    assert provider._model == "from-audio-model"
    assert provider._model != "legacy-http-model"
    assert provider._api_key == "shared-key"
    assert provider._voice == "longxiaochun"
    assert provider._sample_rate == 16000


def test_qwen_speech_url_ignores_audio_api_base_url(tmp_path, monkeypatch):
    """AUDIO_API_BASE_URL 是旧 HTTP 适配器的完整 POST 地址，不能覆盖千问根。"""
    qwen_base = "https://token-plan.cn-beijing.maas.aliyuncs.com/compatible-mode/v1"
    monkeypatch.setenv("AUDIO_MODE", "real")
    monkeypatch.setenv("AUDIO_PROVIDER", "")
    monkeypatch.setenv("AUDIO_API_BASE_URL", "https://tts.test/generate")
    monkeypatch.setenv("QWEN_BASE_URL", qwen_base)
    monkeypatch.setenv("AUDIO_API_KEY", "audio-key")
    monkeypatch.setenv("QWEN_API_KEY", "qwen-key")
    get_settings.cache_clear()
    from ai_video.audio.providers.qwen_tts import QwenTtsProvider
    from ai_video.audio.runtime import get_audio_provider
    from ai_video.media.qwen_urls import qwen_service_root

    provider = get_audio_provider()
    assert isinstance(provider, QwenTtsProvider)
    assert provider._api_key == "audio-key"
    speech_url = f"{qwen_service_root(qwen_base)}{_SPEECH_PATH}"

    def handler(request: httpx.Request) -> httpx.Response:
        if request.method == "POST":
            assert str(request.url) == speech_url
            assert "tts.test" not in str(request.url)
            return httpx.Response(
                200,
                json={"output": {"audio": {"url": "https://cdn.test/a.wav"}}},
            )
        return httpx.Response(200, content=b"WAVDATA")

    provider._transport = httpx.MockTransport(handler)
    out = tmp_path / "a.wav"
    provider.submit_speech(text="你好", output_path=out)
    assert out.read_bytes() == b"WAVDATA"


@pytest.mark.parametrize("audio_provider", ["stub", "mock"])
def test_explicit_stub_audio_never_calls_qwen(tmp_path, monkeypatch, audio_provider):
    monkeypatch.setenv("AUDIO_PROVIDER", audio_provider)
    monkeypatch.setenv("AUDIO_MODE", "real")
    monkeypatch.setenv("QWEN_API_KEY", "")
    monkeypatch.setenv("AUDIO_API_KEY", "")
    get_settings.cache_clear()
    from ai_video.audio.providers.mock import MockAudioProvider
    from ai_video.audio.runtime import get_audio_provider

    provider = get_audio_provider()
    assert isinstance(provider, MockAudioProvider)
    out = tmp_path / "a.wav"
    task_id = provider.submit_speech(text="hi", output_path=out)
    assert out.read_bytes()[:4] == b"RIFF"
    assert provider.poll(provider_task_id=task_id) == "succeeded"


def test_unrecognized_audio_provider_raises(monkeypatch):
    monkeypatch.setenv("AUDIO_PROVIDER", "openai")
    monkeypatch.setenv("AUDIO_MODE", "mock")
    get_settings.cache_clear()
    from ai_video.audio.runtime import get_audio_provider

    with pytest.raises(RuntimeError, match="未接入"):
        get_audio_provider()


def test_dashscope_alias_uses_qwen(monkeypatch):
    monkeypatch.setenv("AUDIO_PROVIDER", "dashscope")
    monkeypatch.setenv("QWEN_API_KEY", "k")
    get_settings.cache_clear()
    from ai_video.audio.providers.qwen_tts import QwenTtsProvider
    from ai_video.audio.runtime import get_audio_provider

    assert isinstance(get_audio_provider(), QwenTtsProvider)
