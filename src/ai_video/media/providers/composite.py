"""把图、视频两个本仓库 Provider 拼成一个媒体入口。"""

from pathlib import Path
from typing import Literal

MediaStatus = Literal["running", "succeeded", "failed"]


class CompositeMediaProvider:
    """submit 记下任务属于哪一侧；poll 只问拥有该 id 的一侧。"""

    def __init__(self, image, video) -> None:
        self._image = image
        self._video = video
        self._owners: dict[str, str] = {}

    def submit_image(self, *, prompt: str, output_path: Path) -> str:
        task_id = self._image.submit_image(prompt=prompt, output_path=output_path)
        self._owners[task_id] = "image"
        return task_id

    def submit_video(
        self,
        *,
        prompt: str,
        first_frame_uri: str,
        output_path: Path,
        duration_seconds: float | None = None,
    ) -> str:
        task_id = self._video.submit_video(
            prompt=prompt,
            first_frame_uri=first_frame_uri,
            output_path=output_path,
            duration_seconds=duration_seconds,
        )
        self._owners[task_id] = "video"
        return task_id

    def poll(self, *, provider_task_id: str) -> MediaStatus:
        owner = self._owners.get(provider_task_id)
        if owner == "image":
            return self._image.poll(provider_task_id=provider_task_id)
        if owner == "video":
            return self._video.poll(provider_task_id=provider_task_id)
        return "failed"
