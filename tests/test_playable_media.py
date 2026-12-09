from ai_video.media.playable import (
    copy_playable_audio,
    copy_playable_image,
    copy_playable_video,
)


def test_copy_playable_image_is_png(tmp_path):
    dest = tmp_path / "nested" / "a.png"
    copy_playable_image(dest)
    data = dest.read_bytes()
    assert data[:8] == b"\x89PNG\r\n\x1a\n"


def test_copy_playable_video_has_ftyp(tmp_path):
    dest = tmp_path / "a.mp4"
    copy_playable_video(dest)
    assert b"ftyp" in dest.read_bytes()[:64]


def test_copy_playable_audio_is_wav(tmp_path):
    dest = tmp_path / "a.wav"
    copy_playable_audio(dest)
    data = dest.read_bytes()
    assert data[:4] == b"RIFF"
    assert data[8:12] == b"WAVE"
