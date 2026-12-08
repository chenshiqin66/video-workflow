import uuid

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

_SHOT_ID = uuid.uuid4()


def test_shot_terminal_statuses_exist():
    assert ProjectStatus.SHOT_APPROVED.value == "shot_approved"
    assert ProjectStatus.AWAITING_SHOT_REVIEW.value == "awaiting_shot_review"
    assert WorkflowRunStatus.AWAITING_SHOT_REVIEW.value == "awaiting_shot_review"
    assert WorkflowRunStatus.SHOT_APPROVED.value == "shot_approved"
    assert ArtifactType.VIDEO_PROMPT.value == "video_prompt"
    assert ShotStatus.AWAITING_REVIEW.value == "awaiting_review"
    assert ReferenceSlotStatus.READY.value == "ready"


def test_shot_review_reject_requires_redo_from():
    with pytest.raises(ValidationError):
        ShotReviewCreate(
            shot_id=_SHOT_ID, decision="reject", comment="x", redo_from=None
        )


def test_shot_review_approve_allows_empty_redo_from():
    review = ShotReviewCreate(
        shot_id=_SHOT_ID, decision="approve", comment="ok", redo_from=None
    )
    assert review.decision == "approve"
    assert review.redo_from is None


@pytest.mark.parametrize("stage", ["first_frame", "video"])
def test_shot_review_reject_accepts_media_redo_from(stage):
    review = ShotReviewCreate(
        shot_id=_SHOT_ID, decision="reject", comment="x", redo_from=stage
    )
    assert review.redo_from == stage


def test_shot_review_rejects_content_redo_from():
    with pytest.raises(ValidationError):
        ShotReviewCreate(
            shot_id=_SHOT_ID,
            decision="reject",
            comment="x",
            redo_from="storyboard",
        )


def test_settings_default_media_mock():
    s = Settings(_env_file=None)
    assert s.media_mode == "mock"
    assert s.image_api_key == ""
    assert s.image_api_base_url == ""
    assert s.image_api_model == ""
    assert s.video_api_key == ""
    assert s.video_api_base_url == ""
    assert s.video_api_model == ""
