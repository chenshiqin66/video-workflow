from ai_video.config import Settings, get_settings
from ai_video.domain.enums import AudioStatus, MediaType
from ai_video.domain.schemas import ProgressRead, ShotRead


def test_audio_status_values():
    assert AudioStatus.PENDING.value == "pending"
    assert {item.value for item in AudioStatus} == {
        "pending", "generating", "ready", "skipped", "failed",
    }


def test_media_type_audio():
    assert MediaType.AUDIO.value == "audio"


def test_audio_settings_defaults(monkeypatch):
    monkeypatch.delenv("AUDIO_MODE", raising=False)
    monkeypatch.delenv("AUDIO_MAX_CONCURRENCY", raising=False)
    monkeypatch.delenv("AUDIO_MODEL", raising=False)
    monkeypatch.delenv("AUDIO_API_MODEL", raising=False)
    s = Settings(_env_file=None)
    assert s.audio_mode == "mock"
    assert s.audio_max_concurrency == 2
    assert s.audio_api_key == ""
    assert s.audio_model == "qwen-audio-3.0-tts-plus"
    assert s.audio_api_model == ""


def test_audio_model_binds_audio_model_env(monkeypatch):
    monkeypatch.setenv("AUDIO_MODEL", "custom-tts-model")
    get_settings.cache_clear()
    try:
        assert get_settings().audio_model == "custom-tts-model"
    finally:
        get_settings.cache_clear()


def test_shot_and_progress_expose_audio_fields():
    assert "audio_status" in ShotRead.model_fields
    assert "audio_asset_id" in ShotRead.model_fields
    assert "audio_status" in ProgressRead.model_fields
