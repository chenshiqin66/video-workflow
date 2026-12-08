import shutil
import uuid
from pathlib import Path

import pytest
from langgraph.checkpoint.memory import InMemorySaver
from langgraph.types import Command
from sqlalchemy import select

from ai_video.db import SessionLocal, init_db
from ai_video.domain.enums import (
    ArtifactStatus,
    ArtifactType,
    GenerationJobStatus,
    ProjectStatus,
    WorkflowRunStatus,
)
from ai_video.domain.models import (
    Artifact,
    GenerationJob,
    WorkflowEvent,
    WorkflowRun,
)
from ai_video.domain.services import create_project, get_project, start_run
from ai_video.workflow.graph import build_graph
from ai_video.workflow.nodes import WorkflowNodes


@pytest.fixture()
def storage_root():
    path = Path("tests") / ".tmp-storage" / str(uuid.uuid4())
    try:
        yield path
    finally:
        shutil.rmtree(path, ignore_errors=True)


def _create_run():
    init_db()
    session = SessionLocal()
    try:
        project = create_project(
            session, title="t", source_prompt=f"一只猫的旅行-{uuid.uuid4()}"
        )
        session.flush()
        run = start_run(session, project.id)
        session.commit()
        return project.id, run.id, run.thread_id
    finally:
        session.close()


def test_context_load_rejects_mismatched_config_thread_id(storage_root):
    project_id, run_id, _ = _create_run()
    graph = build_graph(
        InMemorySaver(),
        session_factory=SessionLocal,
        storage_root=storage_root,
    )
    config = {"configurable": {"thread_id": str(uuid.uuid4())}}

    with pytest.raises(
        ValueError,
        match=r"configurable\.thread_id 与 workflow_run_id 不匹配",
    ):
        graph.invoke(
            {"project_id": str(project_id), "workflow_run_id": str(run_id)},
            config=config,
            version="v2",
        )


def test_happy_path_with_interrupt(storage_root):
    project_id, run_id, thread_id = _create_run()
    graph = build_graph(
        InMemorySaver(),
        session_factory=SessionLocal,
        storage_root=storage_root,
    )
    config = {"configurable": {"thread_id": thread_id}}

    result = graph.invoke(
        {"project_id": str(project_id), "workflow_run_id": str(run_id)},
        config=config,
        version="v2",
    )
    assert result.interrupts

    result2 = graph.invoke(
        Command(resume={"decision": "approve", "comment": None}),
        config=config,
        version="v2",
    )
    assert not result2.interrupts

    with SessionLocal() as session:
        assert get_project(session, project_id).status == ProjectStatus.READY_FOR_COMPOSE
        run = session.get(WorkflowRun, run_id)
        assert run.current_stage == "ready_for_compose"
        assert run.finished_at is not None
        approved_bundle = session.scalar(
            select(Artifact).where(
                Artifact.project_id == project_id,
                Artifact.artifact_type == ArtifactType.CONTENT_BUNDLE,
            )
        )
        assert approved_bundle.status == ArtifactStatus.APPROVED
        jobs = list(
            session.scalars(
                select(GenerationJob).where(
                    GenerationJob.workflow_run_id == run_id
                )
            )
        )
        assert len(jobs) == 1
        assert jobs[0].status == GenerationJobStatus.SUCCEEDED
        assert jobs[0].idempotency_key == f"{run_id}:mock_media:v1"
        assert (
            storage_root / str(project_id) / f"{jobs[0].id}.mp4.txt"
        ).exists()


def test_reject_then_approve_creates_revised_bundle(storage_root):
    project_id, run_id, thread_id = _create_run()
    graph = build_graph(
        InMemorySaver(),
        session_factory=SessionLocal,
        storage_root=storage_root,
    )
    config = {"configurable": {"thread_id": thread_id}}
    first = graph.invoke(
        {"project_id": str(project_id), "workflow_run_id": str(run_id)},
        config=config,
        version="v2",
    )
    assert first.interrupts

    rejected = graph.invoke(
        Command(resume={"decision": "reject", "comment": "重写结尾"}),
        config=config,
        version="v2",
    )
    assert rejected.interrupts

    with SessionLocal() as session:
        bundles = list(
            session.scalars(
                select(Artifact)
                .where(
                    Artifact.project_id == project_id,
                    Artifact.artifact_type == ArtifactType.CONTENT_BUNDLE,
                )
                .order_by(Artifact.version_number)
            )
        )
        assert len(bundles) == 2
        assert bundles[0].status == ArtifactStatus.SUPERSEDED
        assert bundles[1].status == ArtifactStatus.PENDING_REVIEW
        assert bundles[1].content_json["revision_note"] == "重写结尾"

    approved = graph.invoke(
        Command(resume={"decision": "approve", "comment": None}),
        config=config,
        version="v2",
    )
    assert not approved.interrupts

    with SessionLocal() as session:
        assert get_project(session, project_id).status == ProjectStatus.READY_FOR_COMPOSE


def test_submit_mock_media_job_is_idempotent(storage_root):
    project_id, run_id, _ = _create_run()
    nodes = WorkflowNodes(
        session_factory=SessionLocal,
        storage_root=storage_root,
    )
    state = {
        "project_id": str(project_id),
        "workflow_run_id": str(run_id),
    }

    first = nodes.submit_mock_media_job(state)
    second = nodes.submit_mock_media_job(state)

    assert first["media_job_id"] == second["media_job_id"]
    with SessionLocal() as session:
        jobs = list(
            session.scalars(
                select(GenerationJob).where(
                    GenerationJob.workflow_run_id == run_id
                )
            )
        )
        assert len(jobs) == 1


def test_content_nodes_reuse_artifacts_on_replay(storage_root):
    project_id, run_id, _ = _create_run()
    nodes = WorkflowNodes(
        session_factory=SessionLocal,
        storage_root=storage_root,
    )
    state = {
        "project_id": str(project_id),
        "workflow_run_id": str(run_id),
    }

    first_brief = nodes.understand_brief(state)
    replayed_brief = nodes.understand_brief(state)
    assert replayed_brief == first_brief

    state.update(first_brief)
    first_content = nodes.produce_content_bundle(state)
    replayed_content = nodes.produce_content_bundle(state)
    assert replayed_content == first_content

    with SessionLocal() as session:
        artifacts = list(
            session.scalars(
                select(Artifact).where(Artifact.project_id == project_id)
            )
        )
        brief_events = list(
            session.scalars(
                select(WorkflowEvent).where(
                    WorkflowEvent.workflow_run_id == run_id,
                    WorkflowEvent.event_type == "brief_created",
                )
            )
        )
        content_events = list(
            session.scalars(
                select(WorkflowEvent).where(
                    WorkflowEvent.workflow_run_id == run_id,
                    WorkflowEvent.event_type == "content_ready",
                )
            )
        )

    briefs = [
        item
        for item in artifacts
        if item.artifact_type == ArtifactType.CREATIVE_BRIEF
    ]
    bundles = [
        item
        for item in artifacts
        if item.artifact_type == ArtifactType.CONTENT_BUNDLE
    ]
    assert len(briefs) == 1
    assert briefs[0].created_by_task_id == f"{run_id}:understand_brief"
    assert len(bundles) == 1
    assert bundles[0].created_by_task_id == (
        f"{run_id}:produce_content_bundle:v1"
    )
    assert len(brief_events) == 1
    assert len(content_events) == 1


def test_mark_ready_for_compose_does_not_duplicate_completed_event(
    storage_root,
):
    project_id, run_id, _ = _create_run()
    nodes = WorkflowNodes(
        session_factory=SessionLocal,
        storage_root=storage_root,
    )
    state = {
        "project_id": str(project_id),
        "workflow_run_id": str(run_id),
    }

    nodes.mark_ready_for_compose(state)
    nodes.mark_ready_for_compose(state)

    with SessionLocal() as session:
        run = session.get(WorkflowRun, run_id)
        completed_events = list(
            session.scalars(
                select(WorkflowEvent).where(
                    WorkflowEvent.workflow_run_id == run_id,
                    WorkflowEvent.event_type == "completed",
                )
            )
        )
        assert run.status == WorkflowRunStatus.READY_FOR_COMPOSE
        assert len(completed_events) == 1


def test_await_media_completion_is_idempotent_on_replay(storage_root):
    project_id, run_id, _ = _create_run()
    nodes = WorkflowNodes(
        session_factory=SessionLocal,
        storage_root=storage_root,
    )
    state = {
        "project_id": str(project_id),
        "workflow_run_id": str(run_id),
    }
    state.update(nodes.submit_mock_media_job(state))

    nodes.await_media_completion(state)
    nodes.await_media_completion(state)

    with SessionLocal() as session:
        job = session.get(GenerationJob, uuid.UUID(state["media_job_id"]))
        completed_events = list(
            session.scalars(
                select(WorkflowEvent).where(
                    WorkflowEvent.workflow_run_id == run_id,
                    WorkflowEvent.event_type == "media_job_completed",
                )
            )
        )
        assert job.status == GenerationJobStatus.SUCCEEDED
        assert len(completed_events) == 1
