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
    ROLE_ORDER,
    ROLE_TO_ARTIFACT_TYPE,
    ActiveRunExistsError,
    approve_content_artifacts,
    append_event,
    build_progress,
    create_artifact,
    create_project,
    create_review,
    get_active_run,
    get_artifact,
    get_artifact_by_task_id,
    get_or_create_mock_media_job,
    get_project,
    list_artifacts,
    mark_content_chain_pending_review,
    mark_job_succeeded,
    set_run_stage,
    start_run,
    supersede_artifacts_from_role,
    supersede_pending_content,
    task_id_for,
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


def test_supersede_artifacts_from_role_only_marks_explicit_current_run_ids(
    session,
):
    project = create_project(session, title="t", source_prompt="p")
    other_project = create_project(session, title="other", source_prompt="p")
    session.flush()
    older_run_id = uuid.uuid4()
    current_run_id = uuid.uuid4()
    older_approved = create_artifact(
        session,
        project_id=project.id,
        artifact_type=ArtifactType.STORY_OUTLINE,
        title="旧运行已批准故事",
        status=ArtifactStatus.APPROVED,
        content_json={"run": "older"},
        schema_version="1",
        created_by_task_id=f"{older_run_id}:story:gen0",
    )
    artifacts = {}
    for role in ROLE_ORDER:
        artifacts[role] = create_artifact(
            session,
            project_id=project.id,
            artifact_type=ROLE_TO_ARTIFACT_TYPE[role],
            title=role,
            content_json={"role": role},
            schema_version="1",
            created_by_task_id=f"{current_run_id}:{role}:gen0",
        )
    already_superseded = create_artifact(
        session,
        project_id=project.id,
        artifact_type=ArtifactType.SCRIPT,
        title="旧剧本",
        status=ArtifactStatus.SUPERSEDED,
        content_json={},
        schema_version="1",
    )
    other_script = create_artifact(
        session,
        project_id=other_project.id,
        artifact_type=ArtifactType.SCRIPT,
        title="其他项目剧本",
        content_json={},
        schema_version="1",
    )

    current_run_ids = [
        artifacts[role].id for role in ROLE_ORDER[ROLE_ORDER.index("story") :]
    ]
    supersede_artifacts_from_role(
        session,
        project.id,
        "story",
        current_run_ids,
    )

    assert older_approved.status == ArtifactStatus.APPROVED
    assert artifacts["brief"].status == ArtifactStatus.DRAFT
    assert artifacts["research"].status == ArtifactStatus.DRAFT
    for role in ROLE_ORDER[2:]:
        assert artifacts[role].status == ArtifactStatus.SUPERSEDED
    assert already_superseded.status == ArtifactStatus.SUPERSEDED
    assert other_script.status == ArtifactStatus.DRAFT


def test_supersede_artifacts_from_role_rejects_unknown_role(session):
    project = create_project(session, title="t", source_prompt="p")
    session.flush()

    with pytest.raises(ValueError, match="未知内容角色"):
        supersede_artifacts_from_role(
            session,
            project.id,
            "unsupported",
            [],
        )


def test_content_chain_review_status_updates_are_project_scoped(session):
    project = create_project(session, title="t", source_prompt="p")
    other_project = create_project(session, title="other", source_prompt="p")
    session.flush()
    draft = create_artifact(
        session,
        project_id=project.id,
        artifact_type=ArtifactType.SCRIPT,
        title="剧本",
        content_json={},
        schema_version="1",
    )
    approved = create_artifact(
        session,
        project_id=project.id,
        artifact_type=ArtifactType.STORYBOARD,
        title="分镜",
        status=ArtifactStatus.APPROVED,
        content_json={},
        schema_version="1",
    )
    foreign = create_artifact(
        session,
        project_id=other_project.id,
        artifact_type=ArtifactType.DIALOGUE,
        title="其他项目对白",
        content_json={},
        schema_version="1",
    )

    mark_content_chain_pending_review(
        session, project.id, [draft.id, approved.id, foreign.id]
    )

    assert draft.status == ArtifactStatus.PENDING_REVIEW
    assert approved.status == ArtifactStatus.PENDING_REVIEW
    assert foreign.status == ArtifactStatus.DRAFT

    approve_content_artifacts(
        session, project.id, [draft.id, approved.id, foreign.id]
    )

    assert draft.status == ArtifactStatus.APPROVED
    assert approved.status == ArtifactStatus.APPROVED
    assert foreign.status == ArtifactStatus.DRAFT


def test_task_id_and_artifact_lookup_by_task_id(session):
    project = create_project(session, title="t", source_prompt="p")
    session.flush()
    run_id = uuid.uuid4()
    task_id = task_id_for("dialogue", run_id, 3)
    artifact = create_artifact(
        session,
        project_id=project.id,
        artifact_type=ArtifactType.DIALOGUE,
        title="对白",
        content_json={},
        schema_version="1",
        created_by_task_id=task_id,
    )

    assert task_id == f"{run_id}:dialogue:gen3"
    assert get_artifact_by_task_id(session, project.id, task_id) == artifact
    assert (
        get_artifact_by_task_id(session, uuid.uuid4(), task_id)
        is None
    )


def test_create_artifact_reuses_winner_after_duplicate_task_id(session):
    project = create_project(session, title="t", source_prompt="p")
    session.flush()
    task_id = task_id_for("dialogue", uuid.uuid4(), 0)

    winner = create_artifact(
        session,
        project_id=project.id,
        artifact_type=ArtifactType.DIALOGUE,
        title="首次写入",
        content_json={"version": 1},
        schema_version="1",
        created_by_task_id=task_id,
    )
    reused = create_artifact(
        session,
        project_id=project.id,
        artifact_type=ArtifactType.DIALOGUE,
        title="竞争写入",
        content_json={"version": 2},
        schema_version="1",
        created_by_task_id=task_id,
    )

    matching = [
        item
        for item in list_artifacts(session, project.id)
        if item.created_by_task_id == task_id
    ]
    assert reused == winner
    assert matching == [winner]
    assert winner.content_json == {"version": 1}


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
