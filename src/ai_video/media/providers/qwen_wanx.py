"""千问万相文生图。只接收 prompt 与输出路径。"""

import uuid
from pathlib import Path
from typing import Literal

import httpx

from ai_video.media.qwen_urls import qwen_service_root, wanx_size_parameter

_GENERATION_PATH = "/api/v1/services/aigc/multimodal-generation/generation"
MediaStatus = Literal["running", "succeeded", "failed"]


class QwenWanxImageProvider:
    """同步 POST 万相并下载图片；成功后的 poll 为 succeeded。"""

    def __init__(
        self,
        api_key: str,
        base_url: str,
        model: str,
        size: str,
        ratio: str,
        transport: httpx.BaseTransport | None = None,
        timeout: float = 300.0,
    ) -> None:
        self._api_key = api_key
        self._base_url = base_url
        self._model = model
        self._size = size
        self._ratio = ratio
        self._transport = transport
        self._timeout = timeout
        self._succeeded: set[str] = set()

    def submit_image(self, *, prompt: str, output_path: Path) -> str:
        if not self._api_key.strip():
            raise RuntimeError("QWEN_API_KEY 未配置，无法调用千问生图")

        root = qwen_service_root(self._base_url)
        body = {
            "model": self._model,
            "input": {
                "messages": [
                    {"role": "user", "content": [{"text": prompt}]},
                ]
            },
            "parameters": {
                "size": wanx_size_parameter(self._size, self._ratio),
                "n": 1,
                "watermark": False,
            },
        }
        with httpx.Client(transport=self._transport, timeout=self._timeout) as client:
            response = client.post(
                f"{root}{_GENERATION_PATH}",
                headers={"Authorization": f"Bearer {self._api_key}"},
                json=body,
            )
            response.raise_for_status()
            image_url = _first_image_url(response.json())
            downloaded = client.get(image_url)
            downloaded.raise_for_status()
            output_path.parent.mkdir(parents=True, exist_ok=True)
            output_path.write_bytes(downloaded.content)

        task_id = uuid.uuid4().hex
        self._succeeded.add(task_id)
        return task_id

    def poll(self, *, provider_task_id: str) -> MediaStatus:
        if provider_task_id in self._succeeded:
            return "succeeded"
        return "failed"


def _first_image_url(payload: dict) -> str:
    try:
        content = payload["output"]["choices"][0]["message"]["content"]
    except (KeyError, IndexError, TypeError) as exc:
        raise RuntimeError("千问生图响应缺少图片地址") from exc
    if isinstance(content, list):
        for item in content:
            if isinstance(item, dict):
                image = item.get("image")
                if isinstance(image, str) and image:
                    return image
    raise RuntimeError("千问生图响应缺少图片地址")
