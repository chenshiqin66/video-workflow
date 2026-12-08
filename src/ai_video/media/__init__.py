"""可切换的媒体生成与视频提示词。"""

from ai_video.media.prompts import build_video_prompt
from ai_video.media.providers.base import MediaProvider
from ai_video.media.runtime import get_media_provider

__all__ = [
    "MediaProvider",
    "build_video_prompt",
    "get_media_provider",
]
