"""语音生成 Provider 的公共接口。"""

from pathlib import Path
from typing import Literal, Protocol


class AudioProvider(Protocol):
    """语音合成的最小提交/轮询接口。"""

    def submit_speech(self, *, text: str, output_path: Path) -> str:
        """提交 TTS 任务，返回 provider_task_id。mock 可立即写 WAV。"""

    def poll(
        self, *, provider_task_id: str
    ) -> Literal["running", "succeeded", "failed"]:
        """查询外部任务状态，映射为本地统一状态。"""
