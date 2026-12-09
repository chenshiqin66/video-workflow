"""派欧云 MiniMax 生视频。只接收本仓库的 prompt、首帧地址和输出路径。"""

import base64
import time
import urllib.parse
from pathlib import Path
from typing import Literal

import httpx

from ai_video.domain.services import resolve_asset_file_path

_CREATE_PATH = "/v3/minimax/v2/video_generation"
_QUERY_PATH = "/v3/minimax/v2/query/video_generation"
_LITE_MIN_SECONDS = 4
_LITE_MAX_SECONDS = 11
_MIME_BY_SUFFIX = {
    ".png": "image/png",
    ".jpg": "image/jpeg",
    ".jpeg": "image/jpeg",
    ".webp": "image/webp",
}
MediaStatus = Literal["running", "succeeded", "failed"]


def clamp_lite_duration(seconds: float | None, fallback: int = 4) -> int:
    """MiniMax-H3-Lite 只接受 4–11 秒。缺失时用 fallback，再钳进区间。"""
    raw = fallback if seconds is None else seconds
    whole = int(raw)
    if whole < _LITE_MIN_SECONDS:
        return _LITE_MIN_SECONDS
    if whole > _LITE_MAX_SECONDS:
        return _LITE_MAX_SECONDS
    return whole


def ppio_service_root(base_url: str) -> str:
    root = base_url.strip().rstrip("/")
    if root.endswith("/v1"):
        root = root[: -len("/v1")].rstrip("/")
    return root


class PpioMinimaxVideoProvider:
    """提交后在函数内轮询到文件写完。poll 对已成功的 id 返回 succeeded。"""

    def __init__(
        self,
        api_key: str,
        base_url: str,
        model: str,
        resolution: str,
        duration: int,
        ratio: str,
        storage_root: str = "",
        transport: httpx.BaseTransport | None = None,
        poll_interval: float = 10.0,
        poll_timeout: float = 900.0,
    ) -> None:
        self._api_key = api_key
        self._base_url = base_url
        self._model = model
        self._resolution = resolution
        self._duration = duration
        self._ratio = ratio
        self._storage_root = storage_root
        self._transport = transport
        self._poll_interval = poll_interval
        self._poll_timeout = poll_timeout
        self._succeeded: set[str] = set()

    def submit_video(
        self,
        *,
        prompt: str,
        first_frame_uri: str,
        output_path: Path,
        duration_seconds: float | None = None,
    ) -> str:
        if not self._api_key.strip():
            raise RuntimeError("VIDEO_API_KEY 未配置，无法调用派欧云视频")

        frame = _existing_frame(first_frame_uri, self._storage_root)
        content: list[dict] = [{"type": "text", "text": prompt}]
        if frame is not None:
            content.append(
                {
                    "type": "image_url",
                    "image_url": {"url": _data_url(frame)},
                    "role": "first_frame",
                }
            )
        body = {
            "model": self._model,
            "content": content,
            "resolution": self._resolution,
            "duration": clamp_lite_duration(
                self._duration if duration_seconds is None else duration_seconds
            ),
            "ratio": "adaptive" if frame is not None else self._ratio,
        }
        root = ppio_service_root(self._base_url)
        headers = {"Authorization": f"Bearer {self._api_key}"}
        with httpx.Client(transport=self._transport, timeout=self._poll_timeout) as client:
            created = client.post(
                f"{root}{_CREATE_PATH}",
                headers=headers,
                json=body,
            )
            created.raise_for_status()
            task_id = _task_id(created.json())
            video_url = self._wait_for_video_url(client, root, headers, task_id)
            downloaded = client.get(video_url)
            downloaded.raise_for_status()
            output_path.parent.mkdir(parents=True, exist_ok=True)
            output_path.write_bytes(downloaded.content)

        self._succeeded.add(task_id)
        return task_id

    def poll(self, *, provider_task_id: str) -> MediaStatus:
        if provider_task_id in self._succeeded:
            return "succeeded"
        return "failed"

    def _wait_for_video_url(
        self,
        client: httpx.Client,
        root: str,
        headers: dict[str, str],
        task_id: str,
    ) -> str:
        deadline = time.monotonic() + self._poll_timeout
        query_url = f"{root}{_QUERY_PATH}/{task_id}"
        while True:
            response = client.get(query_url, headers=headers)
            response.raise_for_status()
            status, video_url = _query_result(response.json())
            if status in {"queued", "running"}:
                if time.monotonic() >= deadline:
                    raise RuntimeError("派欧云视频生成超时")
                if self._poll_interval > 0:
                    time.sleep(self._poll_interval)
                continue
            if status == "succeeded":
                if not video_url:
                    raise RuntimeError("派欧云视频响应缺少视频地址")
                return video_url
            if status in {"failed", "cancelled"}:
                raise RuntimeError(f"派欧云视频生成失败：{status}")
            raise RuntimeError(f"派欧云视频返回未知状态：{status}")


def _task_id(payload: dict) -> str:
    task_id = payload.get("task_id") if isinstance(payload, dict) else None
    if not isinstance(task_id, str) or not task_id.strip():
        raise RuntimeError("派欧云视频响应缺少 task_id")
    return task_id.strip()


def _query_result(payload: dict) -> tuple[str, str]:
    try:
        task = payload["task"]
        status = str(task["status"]).strip().lower()
    except (KeyError, TypeError, AttributeError) as exc:
        raise RuntimeError("派欧云视频响应缺少任务状态") from exc
    content = task.get("content") if isinstance(task, dict) else None
    url = ""
    if isinstance(content, dict):
        raw_url = content.get("url")
        if isinstance(raw_url, str):
            url = raw_url
    return status, url


def _existing_frame(uri: str, storage_root: str) -> Path | None:
    text = (uri or "").strip()
    if not text:
        return None
    if text.lower().startswith("file:"):
        candidate = _path_from_file_uri(text)
        if candidate is None:
            return None
        if candidate.is_file():
            return candidate
        if storage_root:
            return resolve_asset_file_path(storage_root, str(candidate))
        return None
    direct = Path(text)
    if direct.is_file():
        return direct
    if not storage_root:
        return None
    return resolve_asset_file_path(storage_root, text)


def _path_from_file_uri(uri: str) -> Path | None:
    parsed = urllib.parse.urlparse(uri)
    path_text = urllib.parse.unquote(parsed.path or "")
    if len(path_text) >= 3 and path_text[0] == "/" and path_text[2] == ":":
        path_text = path_text[1:]
    if not path_text or path_text == "/":
        return None
    return Path(path_text)


def _data_url(path: Path) -> str:
    mime = _MIME_BY_SUFFIX.get(path.suffix.lower(), "image/png")
    encoded = base64.b64encode(path.read_bytes()).decode("ascii")
    return f"data:{mime};base64,{encoded}"
