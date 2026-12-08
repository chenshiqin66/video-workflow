import uuid

import pytest

from ai_video.db import SessionLocal, init_db
from ai_video.domain.enums import (
    ArtifactStatus,
    ArtifactType,
    GenerationJobStatus,
    ProjectStatus,
    ReviewDecisionType,
    WorkflowRunStatus,
)
from ai_video.domain.services import (
    ActiveRunExistsError,
    append_event,
    build_progress,
    create_artifact,
    create_project,
    create_review,
    get_active_run,
    get_artifact,
    get_or_create_mock_media_job,
    get_project,
    list_artifacts,
    mark_job_succeeded,
    set_run_stage,
    start_run,
    supersede_pending_content,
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


def test_start_run_conflict(session):
    project = create_project(session, title="t", source_prompt="p")
    session.flush()
    run = start_run(session, project.id)
    session.flush()

    assert run.thread_id == str(run.id)
    assert run.current_stage == "create_or_load_context"
    assert get_active_run(session, project.id) == run
    assert project.status == ProjectStatus.RUNNING
    with pytest.raises(ActiveRunExistsError):
        start_run(session, project.id)


def test_job_idempotent_and_completion(session):
    project = create_project(session, title="t", source_prompt="p")
    session.flush()
    run = start_run(session, project.id)
    session.flush()
    key = f"{run.id}:mock_media:v1"

    job1, created1 = get_or_create_mock_media_job(
        session,
        project_id=project.id,
        workflow_run_id=run.id,
        idempotency_key=key,
    )
    job2, created2 = get_or_create_mock_media_job(
        session,
        project_id=project.id,
        workflow_run_id=run.id,
        idempotency_key=key,
    )

    assert created1 is True
    assert created2 is False
    assert job1.id == job2.id
    assert job1.status == GenerationJobStatus.SUBMITTED
    assert job1.provider == "mock"
    assert job1.provider_task_id.startswith("mock-")

    mark_job_succeeded(session, job1, "storage/result.mp4")
    assert job1.status == GenerationJobStatus.SUCCEEDED
    assert job1.result_uri == "storage/result.mp4"


def test_artifact_review_and_supersede_services(session):
    project = create_project(session, title="t", source_prompt="p")
    session.flush()
    run = start_run(session, project.id)
    session.flush()

    artifact = create_artifact(
        session,
        project_id=project.id,
        artifact_type=ArtifactType.CONTENT_BUNDLE,
        title="内容包",
        status=ArtifactStatus.PENDING_REVIEW,
        content_json={"script": "v1"},
        schema_version="1",
    )
    second = create_artifact(
        session,
        project_id=project.id,
        artifact_type=ArtifactType.CONTENT_BUNDLE,
        title="内容包",
        status=ArtifactStatus.DRAFT,
        content_json={"script": "v2"},
        schema_version="1",
    )

    assert artifact.version_number == 1
    assert second.version_number == 2
    assert get_artifact(session, artifact.id) == artifact
    assert list_artifacts(session, project.id) == [artifact, second]

    review = create_review(
        session,
        project_id=project.id,
        workflow_run_id=run.id,
        target_type="artifact",
        target_id=artifact.id,
        decision=ReviewDecisionType.REJECT,
        comment="重写结尾",
    )
    assert review.decision == ReviewDecisionType.REJECT
    assert supersede_pending_content(session, project.id) == 1
    assert artifact.status == ArtifactStatus.SUPERSEDED
    assert second.status == ArtifactStatus.DRAFT


def test_stage_event_and_progress(session):
    project = create_project(session, title="t", source_prompt="p")
    session.flush()
    assert get_project(session, project.id) == project
    assert get_project(session, uuid.uuid4()) is None

    run = start_run(session, project.id)
    session.flush()
    set_run_stage(
        session,
        run,
        "produce_content_bundle",
        WorkflowRunStatus.AWAITING_REVIEW,
    )
    event = append_event(
        session,
        project_id=project.id,
        workflow_run_id=run.id,
        event_type="content_ready",
        payload_json={"revision": 1},
    )

    progress = build_progress(session, project.id)
    assert run.status == WorkflowRunStatus.AWAITING_REVIEW
    assert project.status == ProjectStatus.AWAITING_REVIEW
    assert progress.current_stage == "produce_content_bundle"
    assert progress.workflow_run is not None
    assert [item.event_type for item in progress.events] == [
        "run_started",
        event.event_type,
    ]
