"""按 MEDIA_MODE 选择媒体 Provider。"""

from ai_video.config import get_settings
from ai_video.media.providers.base import MediaProvider
from ai_video.media.providers.http_adapter import HttpMediaProvider
from ai_video.media.providers.mock import MockMediaProvider


def get_media_provider() -> MediaProvider:
    """mock 写占位文件；real 走可配置 HTTP 适配器。"""
    settings = get_settings()
    if settings.media_mode == "mock":
        return MockMediaProvider()
    if settings.media_mode == "real":
        return HttpMediaProvider(
            image_api_key=settings.image_api_key,
            image_api_base_url=settings.image_api_base_url,
            image_api_model=settings.image_api_model,
            video_api_key=settings.video_api_key,
            video_api_base_url=settings.video_api_base_url,
            video_api_model=settings.video_api_model,
        )
    raise RuntimeError(f"不支持的 MEDIA_MODE: {settings.media_mode}")
