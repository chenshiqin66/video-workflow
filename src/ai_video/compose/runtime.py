"""按 COMPOSE_MODE 选择合成器。"""

from ai_video.compose.ffmpeg import FfmpegComposer
from ai_video.compose.mock import MockComposer
from ai_video.config import get_settings


def get_composer():
    """mock 写占位 mp4；ffmpeg 走本机 FFMPEG_PATH。"""
    settings = get_settings()
    if settings.compose_mode == "mock":
        return MockComposer()
    if settings.compose_mode == "ffmpeg":
        return FfmpegComposer(ffmpeg_path=settings.ffmpeg_path)
    raise RuntimeError(f"不支持的 COMPOSE_MODE: {settings.compose_mode}")
