import uuid
from datetime import datetime, timedelta, timezone

import pytest

from ai_video.db import SessionLocal, init_db
from ai_video.domain.enums import MediaType, ShotStatus
from ai_video.domain.schemas import ShotRead
from ai_video.domain.services import (
    create_asset,
    create_project,
    create_shot,
    get_or_create_generation_job,
    mark_job_succeeded,
    mark_shot_status,
    media_job_idempotency_key,
    preview_video_asset_id_for_shot,
    serialize_shot,
    start_run,
)


@pytest.fixture()
def session():
    init_db()
    value = SessionLocal()
    try:
        yield value
        value.commit()
    finally:
        value.rollback()
        value.close()


def test_shot_read_preview_defaults_none():
    now = datetime.now(timezone.utc)
    shot = ShotRead(
        id=uuid.uuid4(),
        project_id=uuid.uuid4(),
        shot_number=1,
        duration_seconds=None,
        visual_description=None,
        dialogue_ref=None,
        status=ShotStatus.PENDING,
        approved_video_asset_id=None,
        sort_order=0,
        created_at=now,
        updated_at=now,
    )
    assert shot.preview_video_asset_id is None


def test_preview_uses_latest_succeeded_video_when_unapproved(session):
    project = create_project(session, title="p", source_prompt="s")
    session.flush()
    run = start_run(session, project.id)
    shot = create_shot(
        session,
        project_id=project.id,
        shot_number=1,
        sort_order=0,
        status=ShotStatus.AWAITING_REVIEW,
    )
    key = media_job_idempotency_key(run.id, 1, "video", 0)
    job, _ = get_or_create_generation_job(
        session,
        project_id=project.id,
        workflow_run_id=run.id,
        job_type="video",
        idempotency_key=key,
        provider="mock",
    )
    mark_job_succeeded(session, job, "/tmp/a.mp4")
    asset = create_asset(
        session,
        project_id=project.id,
        media_type=MediaType.VIDEO,
        storage_uri="/tmp/a.mp4",
        created_by_job_id=job.id,
    )
    session.flush()
    assert shot.approved_video_asset_id is None
    assert preview_video_asset_id_for_shot(session, shot) == asset.id
    assert serialize_shot(session, shot).preview_video_asset_id == asset.id


def test_preview_equals_approved_video(session):
    project = create_project(session, title="p", source_prompt="s")
    session.flush()
    shot = create_shot(
        session,
        project_id=project.id,
        shot_number=1,
        sort_order=0,
        status=ShotStatus.APPROVED,
    )
    approved = uuid.uuid4()
    mark_shot_status(
        session, shot, ShotStatus.APPROVED, approved_video_asset_id=approved
    )
    assert preview_video_asset_id_for_shot(session, shot) == approved
    assert serialize_shot(session, shot).preview_video_asset_id == (
        preview_video_asset_id_for_shot(session, shot)
    )


def _succeeded_video_job_and_asset(session, *, project, run, shot_number, generation, uri):
    key = media_job_idempotency_key(run.id, shot_number, "video", generation)
    job, _ = get_or_create_generation_job(
        session,
        project_id=project.id,
        workflow_run_id=run.id,
        job_type="video",
        idempotency_key=key,
        provider="mock",
    )
    mark_job_succeeded(session, job, uri)
    asset = create_asset(
        session,
        project_id=project.id,
        media_type=MediaType.VIDEO,
        storage_uri=uri,
        created_by_job_id=job.id,
    )
    session.flush()
    return job, asset


def test_preview_uses_latest_of_two_succeeded_video_jobs(session):
    project = create_project(session, title="p", source_prompt="s")
    session.flush()
    run = start_run(session, project.id)
    shot = create_shot(
        session,
        project_id=project.id,
        shot_number=1,
        sort_order=0,
        status=ShotStatus.AWAITING_REVIEW,
    )
    older, _older_asset = _succeeded_video_job_and_asset(
        session,
        project=project,
        run=run,
        shot_number=1,
        generation=0,
        uri="/tmp/old.mp4",
    )
    newer, newer_asset = _succeeded_video_job_and_asset(
        session,
        project=project,
        run=run,
        shot_number=1,
        generation=1,
        uri="/tmp/new.mp4",
    )
    now = datetime.now(timezone.utc)
    older.created_at = now - timedelta(minutes=1)
    newer.created_at = now
    session.flush()
    assert shot.approved_video_asset_id is None
    assert preview_video_asset_id_for_shot(session, shot) == newer_asset.id
    assert serialize_shot(session, shot).preview_video_asset_id == newer_asset.id


def test_preview_none_when_no_succeeded_video_job(session):
    project = create_project(session, title="p", source_prompt="s")
    session.flush()
    shot = create_shot(
        session,
        project_id=project.id,
        shot_number=1,
        sort_order=0,
        status=ShotStatus.AWAITING_REVIEW,
    )
    session.flush()
    assert shot.approved_video_asset_id is None
    assert preview_video_asset_id_for_shot(session, shot) is None
    assert serialize_shot(session, shot).preview_video_asset_id is None


def test_preview_uses_latest_video_asset_for_same_job(session):
    project = create_project(session, title="p", source_prompt="s")
    session.flush()
    run = start_run(session, project.id)
    shot = create_shot(
        session,
        project_id=project.id,
        shot_number=1,
        sort_order=0,
        status=ShotStatus.AWAITING_REVIEW,
    )
    job, older_asset = _succeeded_video_job_and_asset(
        session,
        project=project,
        run=run,
        shot_number=1,
        generation=0,
        uri="/tmp/first.mp4",
    )
    newer_asset = create_asset(
        session,
        project_id=project.id,
        media_type=MediaType.VIDEO,
        storage_uri="/tmp/second.mp4",
        created_by_job_id=job.id,
    )
    now = datetime.now(timezone.utc)
    older_asset.created_at = now - timedelta(minutes=1)
    newer_asset.created_at = now
    session.flush()
    assert preview_video_asset_id_for_shot(session, shot) == newer_asset.id
