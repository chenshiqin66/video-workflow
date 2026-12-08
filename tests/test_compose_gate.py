import uuid
from types import SimpleNamespace

import pytest

from ai_video.db import SessionLocal, init_db
from ai_video.domain.enums import (
    AudioStatus,
    GenerationJobStatus,
    MediaType,
    ShotStatus,
)
from ai_video.domain.services import (
    append_event,
    build_progress,
    compose_job_idempotency_key,
    create_asset,
    create_project,
    get_or_create_generation_job,
    mark_job_succeeded,
    next_compose_generation,
    shots_ready_for_compose,
    start_run,
    summarize_composition_status,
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


def _shot(**overrides):
    values = {
        "status": ShotStatus.APPROVED,
        "approved_video_asset_id": uuid.uuid4(),
        "audio_status": AudioStatus.READY,
        "audio_asset_id": uuid.uuid4(),
    }
    values.update(overrides)
    return SimpleNamespace(**values)


def test_compose_job_idempotency_key_includes_run_and_generation():
    run_id = uuid.uuid4()
    assert (
        compose_job_idempotency_key(run_id, 0)
        == f"{run_id}:compose:gen0"
    )
    assert (
        compose_job_idempotency_key(run_id, 2)
        == f"{run_id}:compose:gen2"
    )
    assert compose_job_idempotency_key(run_id, 0) != compose_job_idempotency_key(
        uuid.uuid4(), 0
    )


def test_shots_ready_for_compose_rejects_empty_list():
    assert shots_ready_for_compose([]) is False


def test_shots_ready_for_compose_requires_approved_video_and_audio():
    ready = _shot()
    skipped = _shot(audio_status=AudioStatus.SKIPPED, audio_asset_id=None)
    assert shots_ready_for_compose([ready, skipped]) is True

    assert shots_ready_for_compose([_shot(status=ShotStatus.PENDING)]) is False
    assert (
        shots_ready_for_compose([_shot(approved_video_asset_id=None)]) is False
    )
    assert (
        shots_ready_for_compose(
            [_shot(audio_status=AudioStatus.READY, audio_asset_id=None)]
        )
        is False
    )
    assert (
        shots_ready_for_compose([_shot(audio_status=AudioStatus.PENDING)])
        is False
    )
    assert (
        shots_ready_for_compose([_shot(audio_status=AudioStatus.FAILED)])
        is False
    )


def test_next_compose_generation_starts_at_zero_then_increments(session):
    project = create_project(session, title="t", source_prompt="p")
    session.flush()
    run = start_run(session, project.id)
    session.flush()

    assert next_compose_generation(session, run.id) == 0

    get_or_create_generation_job(
        session,
        project_id=project.id,
        workflow_run_id=run.id,
        job_type="compose",
        idempotency_key=compose_job_idempotency_key(run.id, 0),
        provider="mock",
    )
    get_or_create_generation_job(
        session,
        project_id=project.id,
        workflow_run_id=run.id,
        job_type="speech",
        idempotency_key=f"{run.id}:shot1:speech:gen9",
        provider="mock",
    )
    session.flush()
    assert next_compose_generation(session, run.id) == 1

    get_or_create_generation_job(
        session,
        project_id=project.id,
        workflow_run_id=run.id,
        job_type="compose",
        idempotency_key=compose_job_idempotency_key(run.id, 3),
        provider="mock",
    )
    session.flush()
    assert next_compose_generation(session, run.id) == 4


def test_summarize_composition_status_ready_from_successful_compose_job(
    session,
):
    project = create_project(session, title="t", source_prompt="p")
    session.flush()
    run = start_run(session, project.id)
    session.flush()
    job, _created = get_or_create_generation_job(
        session,
        project_id=project.id,
        workflow_run_id=run.id,
        job_type="compose",
        idempotency_key=compose_job_idempotency_key(run.id, 0),
        provider="mock",
    )
    session.flush()
    mark_job_succeeded(session, job, "memory://compose.mp4")
    asset = create_asset(
        session,
        project_id=project.id,
        media_type=MediaType.COMPOSITION,
        storage_uri="memory://compose.mp4",
        mime_type="video/mp4",
        created_by_job_id=job.id,
    )
    session.flush()

    status, asset_id = summarize_composition_status(session, project.id, run)
    assert status == "ready"
    assert asset_id == asset.id

    progress = build_progress(session, project.id)
    assert progress.composition_status == "ready"
    assert progress.composition_asset_id == asset.id


def test_summarize_composition_status_failed_from_job_or_event_not_audio(
    session,
):
    project = create_project(session, title="t", source_prompt="p")
    session.flush()
    run = start_run(session, project.id)
    session.flush()

    assert summarize_composition_status(session, project.id, run) == (
        "idle",
        None,
    )
    progress = build_progress(session, project.id)
    assert progress.composition_status == "idle"
    assert progress.composition_asset_id is None

    job, _created = get_or_create_generation_job(
        session,
        project_id=project.id,
        workflow_run_id=run.id,
        job_type="compose",
        idempotency_key=compose_job_idempotency_key(run.id, 0),
        provider="mock",
    )
    session.flush()
    job.status = GenerationJobStatus.FAILED
    session.flush()
    assert summarize_composition_status(session, project.id, run) == (
        "failed",
        None,
    )

    orphan = create_project(session, title="orphan", source_prompt="p")
    session.flush()
    orphan_run = start_run(session, orphan.id)
    session.flush()
    append_event(
        session,
        project_id=orphan.id,
        workflow_run_id=orphan_run.id,
        event_type="compose_failed",
        payload_json={"reason": "ffmpeg"},
    )
    append_event(
        session,
        project_id=orphan.id,
        workflow_run_id=orphan_run.id,
        event_type="audio_failed",
        payload_json={"reason": "tts"},
    )
    session.flush()
    assert summarize_composition_status(
        session, orphan.id, orphan_run
    ) == ("failed", None)

    idle_project = create_project(session, title="idle", source_prompt="p")
    session.flush()
    idle_run = start_run(session, idle_project.id)
    session.flush()
    append_event(
        session,
        project_id=idle_project.id,
        workflow_run_id=idle_run.id,
        event_type="audio_failed",
        payload_json={"reason": "tts"},
    )
    session.flush()
    assert summarize_composition_status(
        session, idle_project.id, idle_run
    ) == ("idle", None)
    idle_progress = build_progress(session, idle_project.id)
    assert idle_progress.composition_status == "idle"
    assert idle_progress.composition_asset_id is None
