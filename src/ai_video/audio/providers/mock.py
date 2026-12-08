"""确定性的本地语音 Provider。写入最小合法 WAV，供后续 FFmpeg 消费。"""

import struct
import uuid
from pathlib import Path
from typing import Literal


def _minimal_silence_wav() -> bytes:
    """44 字节 PCM header + 若干 16-bit 单声道静音帧。"""
    sample_rate = 8000
    num_channels = 1
    bits_per_sample = 16
    num_frames = 80
    block_align = num_channels * bits_per_sample // 8
    byte_rate = sample_rate * block_align
    data_size = num_frames * block_align
    header = struct.pack(
        "<4sI4s4sIHHIIHH4sI",
        b"RIFF",
        36 + data_size,
        b"WAVE",
        b"fmt ",
        16,
        1,
        num_channels,
        sample_rate,
        byte_rate,
        block_align,
        bits_per_sample,
        b"data",
        data_size,
    )
    return header + (b"\x00" * data_size)


class MockAudioProvider:
    """把最小合法 WAV 写到 output_path，poll 恒为 succeeded。"""

    def submit_speech(self, *, text: str, output_path: Path) -> str:
        del text
        output_path.parent.mkdir(parents=True, exist_ok=True)
        output_path.write_bytes(_minimal_silence_wav())
        return uuid.uuid4().hex

    def poll(
        self, *, provider_task_id: str
    ) -> Literal["running", "succeeded", "failed"]:
        del provider_task_id
        return "succeeded"
