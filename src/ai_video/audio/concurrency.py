"""进程内语音提交并发闸。不跨进程，也不接入工作流节点。与媒体闸相互独立。"""

from __future__ import annotations

import threading

from ai_video.config import get_settings


class AudioConcurrencyGate:
    """用有界信号量限制同一进程内同时持有的语音提交数。只包 submit，poll 不占槽。"""

    def __init__(self, limit: int) -> None:
        if limit < 1:
            raise ValueError(f"语音并发上限必须 >= 1：{limit}")
        self._limit = limit
        self._semaphore = threading.BoundedSemaphore(limit)

    @property
    def limit(self) -> int:
        return self._limit

    def acquire(self) -> None:
        self._semaphore.acquire()

    def release(self) -> None:
        self._semaphore.release()

    def __enter__(self) -> AudioConcurrencyGate:
        self.acquire()
        return self

    def __exit__(self, *args: object) -> None:
        self.release()


_gate: AudioConcurrencyGate | None = None
_gate_lock = threading.Lock()


def get_audio_concurrency_gate() -> AudioConcurrencyGate:
    """返回进程单例。上限来自 Settings.audio_max_concurrency。"""
    global _gate
    if _gate is None:
        with _gate_lock:
            if _gate is None:
                _gate = AudioConcurrencyGate(get_settings().audio_max_concurrency)
    return _gate


def reset_audio_concurrency_gate() -> None:
    """丢弃进程单例，供测试在替换 Settings 后重建。"""
    global _gate
    with _gate_lock:
        _gate = None
