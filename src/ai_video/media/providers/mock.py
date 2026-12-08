"""确定性的本地媒体 Provider。"""

import uuid
from pathlib import Path
from typing import Literal


class MockMediaProvider:
    """把占位文件写到 output_path，poll 恒为 succeeded。"""

    def submit_image(self, *, prompt: str, output_path: Path) -> str:
        self._write(output_path, f"mock-image\n{prompt}\n".encode())
        return uuid.uuid4().hex

    def submit_video(
        self, *, prompt: str, first_frame_uri: str, output_path: Path
    ) -> str:
        self._write(
            output_path,
            f"mock-video\n{prompt}\n{first_frame_uri}\n".encode(),
        )
        return uuid.uuid4().hex

    def poll(
        self, *, provider_task_id: str
    ) -> Literal["running", "succeeded", "failed"]:
        del provider_task_id
        return "succeeded"

    @staticmethod
    def _write(output_path: Path, data: bytes) -> None:
        output_path.parent.mkdir(parents=True, exist_ok=True)
        output_path.write_bytes(data)
