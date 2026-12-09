import os
import shutil
from pathlib import Path

import pytest

from ai_video.config import get_settings


@pytest.fixture(autouse=True)
def _clear_settings_cache():
    get_settings.cache_clear()
    yield
    get_settings.cache_clear()


def _shot(**overrides):
    data = {
        "shot_number": 1,
        "video_uri": "clip.mp4",
        "audio_uri": "voice.wav",
        "duration_seconds": 1.5,
        "audio_skipped": False,
    }
    data.update(overrides)
    return data


def test_mock_composer_writes_playable_mp4(tmp_path):
    from ai_video.compose.mock import MockComposer

    out = tmp_path / "nested" / "compose.mp4"
    MockComposer().compose(shots=[_shot()], output_path=out)
    assert b"ftyp" in out.read_bytes()[:64]


def test_get_composer_defaults_to_mock(tmp_path, monkeypatch):
    monkeypatch.setenv("COMPOSE_MODE", "mock")
    get_settings.cache_clear()
    from ai_video.compose.mock import MockComposer
    from ai_video.compose.runtime import get_composer

    composer = get_composer()
    assert isinstance(composer, MockComposer)
    out = tmp_path / "out.mp4"
    composer.compose(shots=[_shot()], output_path=out)
    assert out.exists()


def test_get_composer_ffmpeg_mode(monkeypatch):
    monkeypatch.setenv("COMPOSE_MODE", "ffmpeg")
    get_settings.cache_clear()
    from ai_video.compose.ffmpeg import FfmpegComposer
    from ai_video.compose.runtime import get_composer

    assert isinstance(get_composer(), FfmpegComposer)


def test_ffmpeg_missing_binary_raises_chinese_error(tmp_path):
    from ai_video.compose.ffmpeg import FfmpegComposer

    missing = tmp_path / "no-such-ffmpeg"
    composer = FfmpegComposer(ffmpeg_path=str(missing))
    with pytest.raises(FileNotFoundError, match="未找到 FFmpeg") as exc:
        composer.compose(
            shots=[_shot(video_uri=str(tmp_path / "v.mp4"))],
            output_path=tmp_path / "out.mp4",
        )
    assert "FFMPEG_PATH" in str(exc.value)


def _stub_ffmpeg(tmp_path: Path) -> Path:
    fake = tmp_path / "ffmpeg.exe"
    fake.write_bytes(b"")
    return fake


def _collecting_runner(commands: list[list[str]]):
    def run(argv, **kwargs):
        del kwargs
        commands.append(list(argv))
        if "-i" in argv:
            out = Path(argv[-1])
            out.parent.mkdir(parents=True, exist_ok=True)
            out.write_bytes(b"fake-segment")
        return type("Completed", (), {"returncode": 0, "stdout": "", "stderr": ""})()

    return run


def test_ffmpeg_uses_anullsrc_when_audio_skipped_or_missing(tmp_path):
    from ai_video.compose.ffmpeg import FfmpegComposer

    video = tmp_path / "shot.mp4"
    video.write_bytes(b"vid")
    commands: list[list[str]] = []
    composer = FfmpegComposer(
        ffmpeg_path=str(_stub_ffmpeg(tmp_path)),
        runner=_collecting_runner(commands),
    )
    composer.compose(
        shots=[
            _shot(
                shot_number=1,
                video_uri=str(video),
                audio_uri=str(tmp_path / "ignored.wav"),
                audio_skipped=True,
                duration_seconds=2,
            ),
            _shot(
                shot_number=2,
                video_uri=str(video),
                audio_uri=None,
                audio_skipped=False,
                duration_seconds=3,
            ),
        ],
        output_path=tmp_path / "out.mp4",
    )
    mux_cmds = [
        cmd
        for cmd in commands
        if any(str(part).startswith("anullsrc") for part in cmd)
    ]
    assert len(mux_cmds) == 2
    assert any("-t" in cmd and "2" in cmd for cmd in mux_cmds)
    assert any("-t" in cmd and "3" in cmd for cmd in mux_cmds)


def test_duration_seconds_floor_is_one():
    from ai_video.compose.ffmpeg import _duration_seconds

    assert _duration_seconds({"duration_seconds": None}) == 1.0
    assert _duration_seconds({"duration_seconds": 0}) == 1.0
    assert _duration_seconds({"duration_seconds": -1}) == 1.0
    assert _duration_seconds({"duration_seconds": "x"}) == 1.0
    assert _duration_seconds({}) == 1.0
    assert _duration_seconds({"duration_seconds": 2.5}) == 2.5


def test_ffmpeg_duration_floor_when_missing_or_non_positive(tmp_path):
    from ai_video.compose.ffmpeg import FfmpegComposer

    video = tmp_path / "shot.mp4"
    video.write_bytes(b"vid")
    commands: list[list[str]] = []
    composer = FfmpegComposer(
        ffmpeg_path=str(_stub_ffmpeg(tmp_path)),
        runner=_collecting_runner(commands),
    )
    composer.compose(
        shots=[
            _shot(
                video_uri=str(video),
                audio_uri=None,
                duration_seconds=None,
            ),
            _shot(
                shot_number=2,
                video_uri=str(video),
                audio_uri=None,
                duration_seconds=0,
            ),
            _shot(
                shot_number=3,
                video_uri=str(video),
                audio_uri=None,
                duration_seconds=-1,
            ),
        ],
        output_path=tmp_path / "out.mp4",
    )
    mux_cmds = [
        cmd
        for cmd in commands
        if any(str(part).startswith("anullsrc") for part in cmd)
    ]
    assert len(mux_cmds) == 3
    for cmd in mux_cmds:
        t_index = cmd.index("-t")
        assert float(cmd[t_index + 1]) == 1


def _ffmpeg_executable() -> str | None:
    raw = os.environ.get("FFMPEG_PATH") or "ffmpeg"
    candidate = Path(raw)
    if candidate.is_file():
        return str(candidate)
    return shutil.which(raw) or shutil.which("ffmpeg")


@pytest.mark.compose
def test_real_ffmpeg_compose_writes_ftyp(tmp_path):
    ffmpeg = _ffmpeg_executable()
    if ffmpeg is None:
        pytest.skip("本机未找到 FFmpeg 可执行文件。")
    from ai_video.compose.ffmpeg import FfmpegComposer
    from ai_video.media.playable import copy_playable_video

    video = tmp_path / "clip.mp4"
    copy_playable_video(video)
    out = tmp_path / "composed.mp4"
    FfmpegComposer(ffmpeg_path=ffmpeg).compose(
        shots=[
            _shot(
                video_uri=str(video),
                audio_uri=None,
                audio_skipped=True,
                duration_seconds=1,
            )
        ],
        output_path=out,
    )
    assert b"ftyp" in out.read_bytes()[:64]
