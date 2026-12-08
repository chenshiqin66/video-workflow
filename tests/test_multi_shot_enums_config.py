import uuid

import pytest
from pydantic import ValidationError

from ai_video.config import Settings
from ai_video.domain.enums import ProjectStatus, ShotStatus, WorkflowRunStatus
from ai_video.domain.schemas import ShotReviewCreate
from ai_video.domain.services import ACTIVE_RUN_STATUSES, TERMINAL_RUN_STATUSES


def test_multi_shot_statuses_exist():
    assert ProjectStatus.SHOTS_APPROVED.value == "shots_approved"
    assert ProjectStatus.PARTIAL_FAILED.value == "partial_failed"
    assert WorkflowRunStatus.SHOTS_APPROVED.value == "shots_approved"
    assert WorkflowRunStatus.PARTIAL_FAILED.value == "partial_failed"
    assert ShotStatus.FAILED.value == "failed"


def test_shots_approved_and_partial_failed_are_terminal():
    assert WorkflowRunStatus.SHOTS_APPROVED in TERMINAL_RUN_STATUSES
    assert WorkflowRunStatus.PARTIAL_FAILED in TERMINAL_RUN_STATUSES
    assert WorkflowRunStatus.SHOTS_APPROVED not in ACTIVE_RUN_STATUSES
    assert WorkflowRunStatus.PARTIAL_FAILED not in ACTIVE_RUN_STATUSES
    assert WorkflowRunStatus.AWAITING_SHOT_REVIEW in ACTIVE_RUN_STATUSES
    assert WorkflowRunStatus.AWAITING_SHOT_REVIEW not in TERMINAL_RUN_STATUSES


def test_settings_default_media_concurrency_and_shot_cap():
    settings = Settings(_env_file=None)
    assert settings.media_max_concurrency == 2
    assert settings.max_shots_per_project == 8


def test_shot_review_requires_shot_id_for_approve_and_reject():
    with pytest.raises(ValidationError):
        ShotReviewCreate(decision="approve")
    with pytest.raises(ValidationError):
        ShotReviewCreate(decision="reject", redo_from="video")

    shot_id = uuid.uuid4()
    approved = ShotReviewCreate(decision="approve", shot_id=shot_id)
    rejected = ShotReviewCreate(
        decision="reject",
        redo_from="first_frame",
        shot_id=str(shot_id),
    )
    assert approved.shot_id == shot_id
    assert rejected.shot_id == shot_id
    assert approved.redo_from is None
