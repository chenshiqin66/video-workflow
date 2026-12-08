import pytest
from pydantic import ValidationError

from ai_video.config import Settings
from ai_video.domain.enums import (
    ArtifactType,
    ProjectStatus,
    ReferenceSlotStatus,
    ShotStatus,
    WorkflowRunStatus,
)
from ai_video.domain.schemas import ShotReviewCreate


def test_shot_terminal_statuses_exist():
    assert ProjectStatus.SHOT_APPROVED.value == "shot_approved"
    assert WorkflowRunStatus.AWAITING_SHOT_REVIEW.value == "awaiting_shot_review"
    assert ArtifactType.VIDEO_PROMPT.value == "video_prompt"
    assert ShotStatus.AWAITING_REVIEW.value == "awaiting_review"
    assert ReferenceSlotStatus.READY.value == "ready"


def test_shot_review_reject_requires_redo_from():
    with pytest.raises(ValidationError):
        ShotReviewCreate(decision="reject", comment="x", redo_from=None)


def test_shot_review_rejects_content_redo_from():
    with pytest.raises(ValidationError):
        ShotReviewCreate(decision="reject", comment="x", redo_from="storyboard")


def test_settings_default_media_mock():
    s = Settings()
    assert s.media_mode == "mock"
