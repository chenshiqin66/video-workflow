"""媒体生成 Provider 的公共接口。"""

from pathlib import Path
from typing import Literal, Protocol


class MediaProvider(Protocol):
    """图片与视频生成的最小提交/轮询接口。"""

    def submit_image(self, *, prompt: str, output_path: Path) -> str:
        """提交生图任务，返回 provider_task_id。mock 可立即写文件。"""

    def submit_video(
        self, *, prompt: str, first_frame_uri: str, output_path: Path
    ) -> str:
        """提交生视频任务，返回 provider_task_id。"""

    def poll(
        self, *, provider_task_id: str
    ) -> Literal["running", "succeeded", "failed"]:
        """查询外部任务状态，映射为本地统一状态。"""
