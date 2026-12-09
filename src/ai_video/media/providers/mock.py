"""确定性的本地媒体 Provider。"""

import uuid
from pathlib import Path
from typing import Literal

from ai_video.media.playable import copy_playable_image, copy_playable_video


class MockMediaProvider:
    """把可播短图/视频写到 output_path，poll 恒为 succeeded。"""

    def submit_image(self, *, prompt: str, output_path: Path) -> str:
        del prompt
        copy_playable_image(output_path)
        return uuid.uuid4().hex

    def submit_video(
        self,
        *,
        prompt: str,
        first_frame_uri: str,
        output_path: Path,
        duration_seconds: float | None = None,
    ) -> str:
        del prompt, first_frame_uri, duration_seconds
        copy_playable_video(output_path)
        return uuid.uuid4().hex

    def poll(
        self, *, provider_task_id: str
    ) -> Literal["running", "succeeded", "failed"]:
        del provider_task_id
        return "succeeded"
