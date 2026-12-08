"""可切换的语音生成。"""

from ai_video.audio.providers.base import AudioProvider
from ai_video.audio.runtime import get_audio_provider

__all__ = [
    "AudioProvider",
    "get_audio_provider",
]
