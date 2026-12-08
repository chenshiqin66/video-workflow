import uuid
from pathlib import Path
from types import SimpleNamespace

import pytest
from sqlalchemy import select

from ai_video.db import SessionLocal, init_db
from ai_video.domain.enums import (
    AudioStatus,
    GenerationJobStatus,
    MediaType,
    ProjectStatus,
    ShotStatus,
    WorkflowRunStatus,
)
from ai_video.domain.models import Asset, GenerationJob, Project, WorkflowEvent, WorkflowRun
from ai_video.domain.services import (
    ComposeNotReadyError,
    append_event,
    build_progress,
    compose_if_ready,
    compose_job_idempotency_key,
    create_asset,
    create_project,
    create_shot,
    get_or_create_generation_job,
    mark_job_succeeded,
    mark_shot_audio,
    mark_shot_status,
    next_compose_generation,
    set_run_stage,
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


def _seed_approved_shots(
    session,
    tmp_path: Path,
    *,
    audio_status: AudioStatus = AudioStatus.READY,
):
    project = create_project(session, title="compose-gate", source_prompt="p")
    session.flush()
    run = start_run(session, project.id)
    session.flush()
    shot_ids: list[uuid.UUID] = []
    for number in (1, 2):
        shot = create_shot(
            session,
            project_id=project.id,
            shot_number=number,
            duration_seconds=2.0,
            status=ShotStatus.APPROVED,
        )
        session.flush()
        video_path = tmp_path / f"shot{number}.mp4"
        video_path.write_bytes(b"video")
        video = create_asset(
            session,
            project_id=project.id,
            media_type=MediaType.VIDEO,
            storage_uri=str(video_path),
            mime_type="video/mp4",
        )
        session.flush()
        mark_shot_status(
            session, shot, ShotStatus.APPROVED, approved_video_asset_id=video.id
        )
        if audio_status == AudioStatus.READY:
            audio_path = tmp_path / f"shot{number}.wav"
            audio_path.write_bytes(b"audio")
            audio = create_asset(
                session,
                project_id=project.id,
                media_type=MediaType.AUDIO,
                storage_uri=str(audio_path),
                mime_type="audio/wav",
            )
            session.flush()
            mark_shot_audio(
                session, shot, AudioStatus.READY, audio_asset_id=audio.id
            )
        else:
            mark_shot_audio(session, shot, audio_status)
        shot_ids.append(shot.id)
    set_run_stage(session, run, "shots_approved", WorkflowRunStatus.SHOTS_APPROVED)
    session.flush()
    return project, run, shot_ids


def _compose_events(session, run_id: uuid.UUID) -> list[str]:
    return [
        event.event_type
        for event in session.scalars(
            select(WorkflowEvent)
            .where(WorkflowEvent.workflow_run_id == run_id)
            .order_by(WorkflowEvent.created_at, WorkflowEvent.id)
        )
    ]


def test_compose_if_ready_skips_silently_when_audio_not_ready(session, tmp_path):
    project, run, shot_ids = _seed_approved_shots(
        session, tmp_path, audio_status=AudioStatus.FAILED
    )

    attempt = compose_if_ready(
        session,
        project_id=project.id,
        workflow_run_id=run.id,
        shot_ids=shot_ids,
        storage_root=tmp_path,
        require_ready=False,
    )

    assert attempt.performed is False
    assert attempt.succeeded is False
    assert attempt.skipped_unready is True
    assert attempt.asset_id is None
    assert attempt.error is None
    session.flush()
    run = session.get(WorkflowRun, run.id)
    assert run.status == WorkflowRunStatus.SHOTS_APPROVED
    project_row = session.get(Project, project.id)
    assert project_row.status == ProjectStatus.SHOTS_APPROVED
    assert "compose_failed" not in _compose_events(session, run.id)
    assert "compose_succeeded" not in _compose_events(session, run.id)
    jobs = list(
        session.scalars(
            select(GenerationJob).where(
                GenerationJob.workflow_run_id == run.id,
                GenerationJob.job_type == "compose",
            )
        )
    )
    assert jobs == []
    assets = list(
        session.scalars(
            select(Asset).where(
                Asset.project_id == project.id,
                Asset.media_type == MediaType.COMPOSITION,
            )
        )
    )
    assert assets == []
    progress = build_progress(session, project.id)
    assert progress.composition_status == "idle"


def test_compose_if_ready_raises_when_require_ready_and_unready(session, tmp_path):
    project, run, shot_ids = _seed_approved_shots(
        session, tmp_path, audio_status=AudioStatus.PENDING
    )

    with pytest.raises(ComposeNotReadyError):
        compose_if_ready(
            session,
            project_id=project.id,
            workflow_run_id=run.id,
            shot_ids=shot_ids,
            storage_root=tmp_path,
            require_ready=True,
        )

    session.flush()
    run = session.get(WorkflowRun, run.id)
    assert run.status == WorkflowRunStatus.SHOTS_APPROVED
    assert "compose_failed" not in _compose_events(session, run.id)


def test_compose_if_ready_succeeds_and_marks_composed(session, tmp_path):
    project, run, shot_ids = _seed_approved_shots(session, tmp_path)

    attempt = compose_if_ready(
        session,
        project_id=project.id,
        workflow_run_id=run.id,
        shot_ids=shot_ids,
        storage_root=tmp_path,
        require_ready=False,
    )

    assert attempt.performed is True
    assert attempt.succeeded is True
    assert attempt.skipped_unready is False
    assert attempt.asset_id is not None
    assert attempt.error is None
    session.flush()
    run = session.get(WorkflowRun, run.id)
    assert run.status == WorkflowRunStatus.COMPOSED
    assert run.current_stage == "composed"
    project_row = session.get(Project, project.id)
    assert project_row.status == ProjectStatus.COMPOSED
    events = _compose_events(session, run.id)
    assert "compose_succeeded" in events
    assert "compose_failed" not in events
    job = session.scalar(
        select(GenerationJob).where(
            GenerationJob.workflow_run_id == run.id,
            GenerationJob.job_type == "compose",
        )
    )
    assert job is not None
    assert job.idempotency_key == compose_job_idempotency_key(run.id, 0)
    assert job.status == GenerationJobStatus.SUCCEEDED
    asset = session.get(Asset, attempt.asset_id)
    assert asset.media_type == MediaType.COMPOSITION
    assert asset.created_by_job_id == job.id
    assert Path(asset.storage_uri).is_file()
    assert Path(asset.storage_uri).name == f"{job.id}.mp4"
    progress = build_progress(session, project.id)
    assert progress.composition_status == "ready"
    assert progress.composition_asset_id == asset.id


def test_compose_if_ready_composer_error_keeps_shots_approved(
    session, tmp_path, monkeypatch
):
    project, run, shot_ids = _seed_approved_shots(session, tmp_path)

    class BoomComposer:
        def compose(self, *, shots, output_path):
            del shots, output_path
            raise RuntimeError("合成器炸掉了")

    monkeypatch.setattr(
        "ai_video.compose.runtime.get_composer", lambda: BoomComposer()
    )

    attempt = compose_if_ready(
        session,
        project_id=project.id,
        workflow_run_id=run.id,
        shot_ids=shot_ids,
        storage_root=tmp_path,
        require_ready=True,
    )

    assert attempt.performed is True
    assert attempt.succeeded is False
    assert attempt.skipped_unready is False
    assert attempt.asset_id is None
    assert "合成器炸掉了" in (attempt.error or "")
    session.flush()
    run = session.get(WorkflowRun, run.id)
    assert run.status == WorkflowRunStatus.SHOTS_APPROVED
    project_row = session.get(Project, project.id)
    assert project_row.status == ProjectStatus.SHOTS_APPROVED
    events = _compose_events(session, run.id)
    assert "compose_failed" in events
    assert "compose_succeeded" not in events
    job = session.scalar(
        select(GenerationJob).where(
            GenerationJob.workflow_run_id == run.id,
            GenerationJob.job_type == "compose",
        )
    )
    assert job.status == GenerationJobStatus.FAILED
    assert "合成器炸掉了" in (job.error_message or "")
    assets = list(
        session.scalars(
            select(Asset).where(
                Asset.project_id == project.id,
                Asset.media_type == MediaType.COMPOSITION,
            )
        )
    )
    assert assets == []
    progress = build_progress(session, project.id)
    assert progress.composition_status == "failed"
    assert progress.composition_asset_id is None
