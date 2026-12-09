"""千问语音合成。只接收对白文本与输出路径。"""

import uuid
from pathlib import Path
from typing import Literal

import httpx

from ai_video.media.qwen_urls import qwen_service_root

_SPEECH_PATH = "/api/v1/services/audio/tts/SpeechSynthesizer"
AudioStatus = Literal["running", "succeeded", "failed"]


class QwenTtsProvider:
    """同步 POST SpeechSynthesizer 并下载 wav；成功后的 poll 为 succeeded。"""

    def __init__(
        self,
        api_key: str,
        base_url: str,
        model: str,
        voice: str,
        sample_rate: int,
        transport: httpx.BaseTransport | None = None,
        timeout: float = 300.0,
    ) -> None:
        self._api_key = api_key
        self._base_url = base_url
        self._model = model
        self._voice = voice
        self._sample_rate = sample_rate
        self._transport = transport
        self._timeout = timeout
        self._succeeded: set[str] = set()

    def submit_speech(self, *, text: str, output_path: Path) -> str:
        if not self._api_key.strip():
            raise RuntimeError("QWEN_API_KEY 未配置，无法调用千问语音")

        root = qwen_service_root(self._base_url)
        body = {
            "model": self._model,
            "input": {
                "text": text,
                "voice": self._voice,
                "format": "wav",
                "sample_rate": self._sample_rate,
            },
        }
        with httpx.Client(transport=self._transport, timeout=self._timeout) as client:
            response = client.post(
                f"{root}{_SPEECH_PATH}",
                headers={"Authorization": f"Bearer {self._api_key}"},
                json=body,
            )
            response.raise_for_status()
            audio_url = _audio_url(response.json())
            downloaded = client.get(audio_url)
            downloaded.raise_for_status()
            output_path.parent.mkdir(parents=True, exist_ok=True)
            output_path.write_bytes(downloaded.content)

        task_id = uuid.uuid4().hex
        self._succeeded.add(task_id)
        return task_id

    def poll(self, *, provider_task_id: str) -> AudioStatus:
        if provider_task_id in self._succeeded:
            return "succeeded"
        return "failed"


def _audio_url(payload: dict) -> str:
    try:
        url = payload["output"]["audio"]["url"]
    except (KeyError, TypeError) as exc:
        raise RuntimeError("千问语音响应缺少音频地址") from exc
    if not isinstance(url, str) or not url:
        raise RuntimeError("千问语音响应缺少音频地址")
    return url
