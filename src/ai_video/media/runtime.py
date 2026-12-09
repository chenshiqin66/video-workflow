"""按 MEDIA_MODE 与 IMAGE_PROVIDER 选择媒体 Provider。"""

from ai_video.config import Settings, get_settings
from ai_video.media.providers.base import MediaProvider
from ai_video.media.providers.composite import CompositeMediaProvider
from ai_video.media.providers.mock import MockMediaProvider
from ai_video.media.providers.qwen_wanx import QwenWanxImageProvider

_QWEN_IMAGE_PROVIDERS = {"qwen", "wanx", "wan", "dashscope"}
_STUB_PROVIDERS = {"stub", "mock"}
# ppio / minimax 留到任务 4 才接真视频；在此之前与 stub 一样走占位。
_PLACEHOLDER_VIDEO_PROVIDERS = {"ppio", "minimax"}


def get_media_provider() -> MediaProvider:
    """双方 stub 仍返回 Mock；千问图配占位视频时返回 Composite。"""
    settings = get_settings()
    if settings.media_mode not in {"mock", "real"}:
        raise RuntimeError(f"不支持的 MEDIA_MODE: {settings.media_mode}")
    _ensure_known_video_provider(settings)
    if not _image_is_qwen(settings):
        return MockMediaProvider()
    return CompositeMediaProvider(
        image=_qwen_image(settings),
        video=MockMediaProvider(),
    )


def _image_is_qwen(settings: Settings) -> bool:
    raw = settings.image_provider
    if raw is None or not str(raw).strip():
        return settings.media_mode == "real"
    provider = str(raw).strip().lower()
    if provider in _QWEN_IMAGE_PROVIDERS:
        return True
    if provider in _STUB_PROVIDERS:
        return False
    raise RuntimeError(f"IMAGE_PROVIDER={provider} 未接入")


def _ensure_known_video_provider(settings: Settings) -> None:
    provider = (settings.video_provider or "").strip().lower()
    if provider in _STUB_PROVIDERS or provider == "" or provider in _PLACEHOLDER_VIDEO_PROVIDERS:
        return
    raise RuntimeError(f"VIDEO_PROVIDER={provider} 未接入")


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
