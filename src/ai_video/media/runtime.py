"""按 MEDIA_MODE 与 IMAGE_PROVIDER 选择媒体 Provider。"""

from ai_video.config import Settings, get_settings
from ai_video.media.providers.base import MediaProvider
from ai_video.media.providers.composite import CompositeMediaProvider
from ai_video.media.providers.mock import MockMediaProvider
from ai_video.media.providers.qwen_wanx import QwenWanxImageProvider

_QWEN_IMAGE_PROVIDERS = {"qwen", "wanx", "wan", "dashscope"}
_STUB_IMAGE_PROVIDERS = {"stub", "mock", ""}


def get_media_provider() -> MediaProvider:
    """双方 stub 仍返回 Mock；千问图配 stub 视频时返回 Composite。"""
    settings = get_settings()
    if settings.media_mode not in {"mock", "real"}:
        raise RuntimeError(f"不支持的 MEDIA_MODE: {settings.media_mode}")
    if not _image_is_qwen(settings):
        return MockMediaProvider()
    return CompositeMediaProvider(
        image=_qwen_image(settings),
        video=MockMediaProvider(),
    )


def _image_is_qwen(settings: Settings) -> bool:
    provider = (settings.image_provider or "stub").lower()
    if provider in _QWEN_IMAGE_PROVIDERS:
        return True
    if provider in _STUB_IMAGE_PROVIDERS and settings.media_mode == "real":
        return True
    return False


def _qwen_image(settings: Settings) -> QwenWanxImageProvider:
    api_key = settings.image_api_key.strip() or settings.qwen_api_key
    base_url = settings.image_api_base_url.strip() or settings.qwen_base_url
    return QwenWanxImageProvider(
        api_key=api_key,
        base_url=base_url,
        model=settings.image_model,
        size=settings.image_size,
        ratio=settings.image_ratio,
    )
