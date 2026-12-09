"""可配置的单一 HTTP 媒体适配器。"""

import base64
import time
from pathlib import Path
from typing import Literal

import httpx

MediaStatus = Literal["running", "succeeded", "failed"]
_MAX_ATTEMPTS = 3  # 首次请求 + 最多 2 次重试


class HttpMediaProvider:
    """向配置的 base URL POST；5xx/超时有限退避，4xx 不重试。"""

    def __init__(
        self,
        *,
        image_api_key: str,
        image_api_base_url: str,
        image_api_model: str,
        video_api_key: str,
        video_api_base_url: str,
        video_api_model: str,
        transport: httpx.BaseTransport | None = None,
        timeout: float = 60.0,
        retry_backoff: float = 0.5,
    ) -> None:
        self._image_api_key = image_api_key
        self._image_api_base_url = image_api_base_url.rstrip("/")
        self._image_api_model = image_api_model
        self._video_api_key = video_api_key
        self._video_api_base_url = video_api_base_url.rstrip("/")
        self._video_api_model = video_api_model
        self._transport = transport
        self._timeout = timeout
        self._retry_backoff = retry_backoff
        self._tasks: dict[str, MediaStatus] = {}

    def submit_image(self, *, prompt: str, output_path: Path) -> str:
        self._require_key(self._image_api_key, "IMAGE_API_KEY")
        self._require_url(self._image_api_base_url, "IMAGE_API_BASE_URL")
        return self._submit(
            url=self._image_api_base_url,
            api_key=self._image_api_key,
            body={"model": self._image_api_model, "prompt": prompt},
            output_path=output_path,
        )

    def submit_video(
        self,
        *,
        prompt: str,
        first_frame_uri: str,
        output_path: Path,
        duration_seconds: float | None = None,
    ) -> str:
        del duration_seconds
        self._require_key(self._video_api_key, "VIDEO_API_KEY")
        self._require_url(self._video_api_base_url, "VIDEO_API_BASE_URL")
        return self._submit(
            url=self._video_api_base_url,
            api_key=self._video_api_key,
            body={
                "model": self._video_api_model,
                "prompt": prompt,
                "first_frame_uri": first_frame_uri,
            },
            output_path=output_path,
        )

    def poll(self, *, provider_task_id: str) -> MediaStatus:
        return self._tasks.get(provider_task_id, "failed")

    def _submit(
        self,
        *,
        url: str,
        api_key: str,
        body: dict[str, str],
        output_path: Path,
    ) -> str:
        response = self._post_with_retry(url=url, api_key=api_key, body=body)
        payload = response.json()
        task_id = payload.get("task_id")
        status = payload.get("status")
        if not isinstance(task_id, str) or not task_id:
            raise RuntimeError("媒体 Provider 响应缺少 task_id")
        if status not in ("running", "succeeded", "failed"):
            raise RuntimeError(f"媒体 Provider 返回未知状态: {status}")

        self._tasks[task_id] = status
        if status == "succeeded":
            encoded = payload.get("content_base64") or ""
            data = base64.b64decode(encoded) if encoded else b""
            output_path.parent.mkdir(parents=True, exist_ok=True)
            output_path.write_bytes(data)
        return task_id

    def _post_with_retry(
        self, *, url: str, api_key: str, body: dict[str, str]
    ) -> httpx.Response:
        last_error: httpx.TimeoutException | httpx.HTTPStatusError | None = None
        for attempt in range(_MAX_ATTEMPTS):
            try:
                with httpx.Client(
                    transport=self._transport,
                    timeout=self._timeout,
                ) as client:
                    response = client.post(
                        url,
                        headers={"Authorization": f"Bearer {api_key}"},
                        json=body,
                    )
                    response.raise_for_status()
                return response
            except httpx.TimeoutException as exc:
                last_error = exc
            except httpx.HTTPStatusError as exc:
                if exc.response.status_code < 500:
                    raise
                last_error = exc

            if attempt < _MAX_ATTEMPTS - 1:
                time.sleep(self._retry_backoff)

        assert last_error is not None
        raise last_error

    @staticmethod
    def _require_key(value: str, name: str) -> None:
        if not value.strip():
            raise RuntimeError(f"{name} 未配置，无法使用 real 模式")

    @staticmethod
    def _require_url(value: str, name: str) -> None:
        if not value.strip():
            raise RuntimeError(f"{name} 未配置，无法使用 real 模式")
