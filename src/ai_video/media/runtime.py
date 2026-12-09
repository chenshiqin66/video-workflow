"""按 MEDIA_MODE 与 IMAGE_PROVIDER 选择媒体 Provider。"""

from ai_video.config import Settings, get_settings
from ai_video.media.providers.base import MediaProvider
from ai_video.media.providers.composite import CompositeMediaProvider
from ai_video.media.providers.mock import MockMediaProvider
from ai_video.media.providers.ppio_minimax import PpioMinimaxVideoProvider
from ai_video.media.providers.qwen_wanx import QwenWanxImageProvider

_QWEN_IMAGE_PROVIDERS = {"qwen", "wanx", "wan", "dashscope"}
_STUB_PROVIDERS = {"stub", "mock"}
_PPIO_VIDEO_PROVIDERS = {"ppio", "minimax"}


def get_media_provider() -> MediaProvider:
    """双方 stub 仍返回 Mock。图或视频任一侧为真供应商时返回 Composite。"""
    settings = get_settings()
    if settings.media_mode not in {"mock", "real"}:
        raise RuntimeError(f"不支持的 MEDIA_MODE: {settings.media_mode}")
    _ensure_known_video_provider(settings)
    image_qwen = _image_is_qwen(settings)
    video_ppio = _video_is_ppio(settings)
    if not image_qwen and not video_ppio:
        return MockMediaProvider()
    return CompositeMediaProvider(
        image=_qwen_image(settings) if image_qwen else MockMediaProvider(),
        video=_ppio_video(settings) if video_ppio else MockMediaProvider(),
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


def _video_is_ppio(settings: Settings) -> bool:
    provider = (settings.video_provider or "").strip().lower()
    return provider in _PPIO_VIDEO_PROVIDERS


def _ensure_known_video_provider(settings: Settings) -> None:
    provider = (settings.video_provider or "").strip().lower()
    if provider in _STUB_PROVIDERS or provider == "" or provider in _PPIO_VIDEO_PROVIDERS:
        return
    raise RuntimeError(f"VIDEO_PROVIDER={provider} 未接入")


def _qwen_image(settings: Settings) -> QwenWanxImageProvider:
    api_key = settings.image_api_key.strip() or settings.qwen_api_key
    # IMAGE_API_BASE_URL 是旧 HTTP 适配器的完整 POST 地址，不能当作千问服务根。
    base_url = settings.qwen_base_url
    return QwenWanxImageProvider(
        api_key=api_key,
        base_url=base_url,
        model=settings.image_model,
        size=settings.image_size,
        ratio=settings.image_ratio,
    )


def _ppio_video(settings: Settings) -> PpioMinimaxVideoProvider:
    # VIDEO_API_BASE_URL 是旧 HTTP 适配器的完整 POST 地址，不能当作派欧云根。
    # 单镜时长由 submit_video(duration_seconds=...) 传入；缺省回退 VIDEO_DURATION。
    return PpioMinimaxVideoProvider(
        api_key=settings.video_api_key,
        base_url=settings.video_base_url,
        model=settings.video_model,
        resolution=settings.video_resolution,
        duration=settings.video_duration,
        ratio=settings.video_ratio,
        storage_root=settings.storage_root,
    )
