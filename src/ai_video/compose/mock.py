"""确定性的本地合成器。复制可播短 mp4。"""

from pathlib import Path

from ai_video.media.playable import copy_playable_video


class MockComposer:
    """不调用 FFmpeg，把入库 clip 复制到 output_path。"""

    def compose(self, *, shots: list[dict], output_path: Path) -> None:
        del shots
        copy_playable_video(output_path)
