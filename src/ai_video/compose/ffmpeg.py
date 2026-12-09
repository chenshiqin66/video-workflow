"""通过 subprocess 调用本机 FFmpeg 按镜混音再拼接。"""

from __future__ import annotations

import shutil
import subprocess
import tempfile
from collections.abc import Callable, Sequence
from pathlib import Path

from ai_video.config import get_settings

Runner = Callable[..., object]


def _resolve_ffmpeg(ffmpeg_path: str) -> str:
    candidate = Path(ffmpeg_path)
    if candidate.is_file():
        return str(candidate)
    found = shutil.which(ffmpeg_path)
    if found:
        return found
    raise FileNotFoundError(
        f"未找到 FFmpeg 可执行文件「{ffmpeg_path}」。请安装 FFmpeg 或正确设置 FFMPEG_PATH。"
    )


def _media_path(uri: str) -> str:
    if uri.startswith("file://"):
        return uri[7:]
    return uri


def _duration_seconds(shot: dict) -> float:
    value = shot.get("duration_seconds")
    try:
        seconds = float(value)
    except (TypeError, ValueError):
        return 1.0
    return seconds if seconds > 0 else 1.0


def _format_duration(seconds: float) -> str:
    if seconds == int(seconds):
        return str(int(seconds))
    return str(seconds)


def _use_silence(shot: dict) -> bool:
    if shot.get("audio_skipped") or shot.get("skipped"):
        return True
    return shot.get("audio_uri") is None


class FfmpegComposer:
    """按 shot_number 为每镜混音（或缺轨用 anullsrc），再 concat。"""

    def __init__(
        self,
        ffmpeg_path: str | None = None,
        *,
        runner: Runner | None = None,
    ) -> None:
        self.ffmpeg_path = ffmpeg_path or get_settings().ffmpeg_path
        self._runner = runner or subprocess.run

    def compose(self, *, shots: list[dict], output_path: Path) -> None:
        ffmpeg = _resolve_ffmpeg(self.ffmpeg_path)
        output_path.parent.mkdir(parents=True, exist_ok=True)
        ordered = sorted(shots, key=lambda item: item.get("shot_number", 0))
        with tempfile.TemporaryDirectory(prefix="ai-video-compose-") as tmp:
            work = Path(tmp)
            segments: list[Path] = []
            for index, shot in enumerate(ordered, start=1):
                segment = work / f"shot_{index:03d}.mp4"
                self._mux_shot(ffmpeg, shot, segment)
                segments.append(segment)
            self._concat(ffmpeg, segments, output_path)

    def _mux_shot(self, ffmpeg: str, shot: dict, segment: Path) -> None:
        video = _media_path(str(shot["video_uri"]))
        duration = _format_duration(_duration_seconds(shot))
        argv: list[str] = [ffmpeg, "-y", "-i", video]
        if _use_silence(shot):
            argv.extend(
                [
                    "-f",
                    "lavfi",
                    "-i",
                    "anullsrc=channel_layout=stereo:sample_rate=44100",
                ]
            )
        else:
            argv.extend(["-i", _media_path(str(shot["audio_uri"]))])
        argv.extend(
            [
                "-t",
                duration,
                "-c:v",
                "copy",
                "-c:a",
                "aac",
                "-shortest",
                str(segment),
            ]
        )
        self._invoke(argv)

    def _concat(self, ffmpeg: str, segments: Sequence[Path], output_path: Path) -> None:
        list_file = segments[0].parent / "concat.txt"
        lines = []
        for segment in segments:
            escaped = str(segment).replace("\\", "/").replace("'", r"'\''")
            lines.append(f"file '{escaped}'")
        list_file.write_text("\n".join(lines) + "\n", encoding="utf-8")
        self._invoke(
            [
                ffmpeg,
                "-y",
                "-f",
                "concat",
                "-safe",
                "0",
                "-i",
                str(list_file),
                "-c",
                "copy",
                str(output_path),
            ]
        )

    def _invoke(self, argv: list[str]) -> None:
        result = self._runner(
            argv,
            check=True,
            capture_output=True,
            text=True,
            encoding="utf-8",
            errors="replace",
        )
        del result
