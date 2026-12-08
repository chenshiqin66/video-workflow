"""成片合成：mock 占位或本机 FFmpeg。"""

from pathlib import Path
from typing import Protocol

from ai_video.compose.runtime import get_composer


class Composer(Protocol):
    """按镜把视频与音轨（或静音）合成为一条成片。"""

    def compose(
        self,
        *,
        shots: list[dict],
        output_path: Path,
    ) -> None: ...


__all__ = ["Composer", "get_composer"]
