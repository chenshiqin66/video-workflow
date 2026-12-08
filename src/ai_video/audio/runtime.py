"""按 AUDIO_MODE 选择语音 Provider。"""

from ai_video.audio.providers.base import AudioProvider
from ai_video.audio.providers.http_adapter import HttpAudioProvider
from ai_video.audio.providers.mock import MockAudioProvider
from ai_video.config import get_settings


def get_audio_provider() -> AudioProvider:
    """mock 写占位 WAV；real 走可配置 HTTP 适配器。"""
    settings = get_settings()
    if settings.audio_mode == "mock":
        return MockAudioProvider()
    if settings.audio_mode == "real":
        return HttpAudioProvider(
            audio_api_key=settings.audio_api_key,
            audio_api_base_url=settings.audio_api_base_url,
            audio_api_model=settings.audio_api_model,
        )
    raise RuntimeError(f"不支持的 AUDIO_MODE: {settings.audio_mode}")
