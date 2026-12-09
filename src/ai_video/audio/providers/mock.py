"""确定性的本地语音 Provider。写入最小合法 WAV，供后续 FFmpeg 消费。"""

import uuid
from pathlib import Path
from typing import Literal

from ai_video.media.playable import copy_playable_audio


class MockAudioProvider:
    """把最小合法 WAV 写到 output_path，poll 恒为 succeeded。"""

    def submit_speech(self, *, text: str, output_path: Path) -> str:
        del text
        copy_playable_audio(output_path)
        return uuid.uuid4().hex

    def poll(
        self, *, provider_task_id: str
    ) -> Literal["running", "succeeded", "failed"]:
        del provider_task_id
        return "succeeded"
