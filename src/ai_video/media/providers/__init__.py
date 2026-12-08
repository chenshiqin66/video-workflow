"""可切换的媒体 Provider。"""

from ai_video.media.providers.base import MediaProvider
from ai_video.media.providers.http_adapter import HttpMediaProvider
from ai_video.media.providers.mock import MockMediaProvider

__all__ = [
    "HttpMediaProvider",
    "MediaProvider",
    "MockMediaProvider",
]
