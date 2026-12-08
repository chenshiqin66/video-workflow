"""可切换的语音 Provider。"""

from ai_video.audio.providers.base import AudioProvider
from ai_video.audio.providers.http_adapter import HttpAudioProvider
from ai_video.audio.providers.mock import MockAudioProvider

__all__ = [
    "AudioProvider",
    "HttpAudioProvider",
    "MockAudioProvider",
]
