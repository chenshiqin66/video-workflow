import uuid

import pytest
from pydantic import ValidationError

from ai_video.config import Settings
from ai_video.domain.enums import MediaType, ProjectStatus, WorkflowRunStatus
from ai_video.domain.schemas import ProgressRead
from ai_video.domain.services import TERMINAL_RUN_STATUSES


def test_composed_status_values():
    assert ProjectStatus.COMPOSED.value == "composed"
    assert WorkflowRunStatus.COMPOSED.value == "composed"


def test_media_type_composition():
    assert MediaType.COMPOSITION.value == "composition"


def test_composed_is_terminal_run_status():
    assert WorkflowRunStatus.COMPOSED in TERMINAL_RUN_STATUSES


def test_compose_settings_defaults(monkeypatch):
    monkeypatch.delenv("COMPOSE_MODE", raising=False)
    monkeypatch.delenv("FFMPEG_PATH", raising=False)
    settings = Settings(_env_file=None)
    assert settings.compose_mode == "mock"
    assert settings.ffmpeg_path == "ffmpeg"


def test_settings_rejects_unknown_compose_mode():
    with pytest.raises(ValidationError):
        Settings(_env_file=None, compose_mode="unsupported")


def test_progress_exposes_composition_fields():
    progress = ProgressRead(project_id=uuid.uuid4(), status=ProjectStatus.CREATED)
    assert progress.composition_status == "idle"
    assert progress.composition_asset_id is None
    asset_id = uuid.uuid4()
    with_asset = ProgressRead(
        project_id=uuid.uuid4(),
        status=ProjectStatus.COMPOSED,
        composition_status="ready",
        composition_asset_id=asset_id,
    )
    assert with_asset.composition_status == "ready"
    assert with_asset.composition_asset_id == asset_id
