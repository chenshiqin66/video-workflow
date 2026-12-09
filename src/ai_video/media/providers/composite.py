"""把图、视频两个本仓库 Provider 拼成一个媒体入口。"""

from pathlib import Path
from typing import Literal

MediaStatus = Literal["running", "succeeded", "failed"]


class CompositeMediaProvider:
    """submit 分发给对应一侧；poll 先问图，再问视频，任一侧 succeeded 即成功。"""

    def __init__(self, image, video) -> None:
        self._image = image
        self._video = video

    def submit_image(self, *, prompt: str, output_path: Path) -> str:
        return self._image.submit_image(prompt=prompt, output_path=output_path)

    def submit_video(
        self, *, prompt: str, first_frame_uri: str, output_path: Path
    ) -> str:
        return self._video.submit_video(
            prompt=prompt,
            first_frame_uri=first_frame_uri,
            output_path=output_path,
        )

    def poll(self, *, provider_task_id: str) -> MediaStatus:
        image_status = self._image.poll(provider_task_id=provider_task_id)
        if image_status == "succeeded":
            return "succeeded"
        video_status = self._video.poll(provider_task_id=provider_task_id)
        if video_status == "succeeded":
            return "succeeded"
        if image_status == "running" or video_status == "running":
            return "running"
        return "failed"
