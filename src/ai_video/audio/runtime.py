"""按 AUDIO_MODE 与 AUDIO_PROVIDER 选择语音 Provider。"""

from ai_video.audio.providers.base import AudioProvider
from ai_video.audio.providers.mock import MockAudioProvider
from ai_video.audio.providers.qwen_tts import QwenTtsProvider
from ai_video.config import Settings, get_settings

_QWEN_AUDIO_PROVIDERS = {"qwen", "dashscope"}
_STUB_PROVIDERS = {"stub", "mock"}


def get_audio_provider() -> AudioProvider:
    """未设 provider 且 AUDIO_MODE=real 走千问；显式 stub/mock 始终写本地 WAV。"""
    settings = get_settings()
    if settings.audio_mode not in {"mock", "real"}:
        raise RuntimeError(f"不支持的 AUDIO_MODE: {settings.audio_mode}")
    if _audio_is_qwen(settings):
        return _qwen_tts(settings)
    return MockAudioProvider()


def _audio_is_qwen(settings: Settings) -> bool:
    raw = settings.audio_provider
    if raw is None or not str(raw).strip():
        return settings.audio_mode == "real"
    provider = str(raw).strip().lower()
    if provider in _QWEN_AUDIO_PROVIDERS:
        return True
    if provider in _STUB_PROVIDERS:
        return False
    raise RuntimeError(f"AUDIO_PROVIDER={provider} 未接入")


def _qwen_tts(settings: Settings) -> QwenTtsProvider:
    api_key = settings.audio_api_key.strip() or settings.qwen_api_key
    # AUDIO_API_BASE_URL 是旧 HTTP 适配器的完整 POST 地址，不能当作千问服务根。
    base_url = settings.qwen_base_url
    return QwenTtsProvider(
        api_key=api_key,
        base_url=base_url,
        model=settings.audio_model,
        voice=settings.audio_voice,
        sample_rate=settings.audio_sample_rate,
    )
