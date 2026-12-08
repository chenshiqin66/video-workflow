import shutil
import uuid
from collections.abc import Callable
from pathlib import Path

import pytest
from langgraph.checkpoint.memory import InMemorySaver
from langgraph.types import Command
from sqlalchemy import select

from ai_video.db import SessionLocal, init_db
from ai_video.domain.enums import (
    ArtifactStatus,
    ArtifactType,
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


CONTENT_TYPES = {
    ArtifactType.CREATIVE_BRIEF,
    ArtifactType.RESEARCH,
    ArtifactType.STORY_OUTLINE,
    ArtifactType.SCRIPT,
    ArtifactType.DIALOGUE,
    ArtifactType.STORYBOARD,
}


@pytest.fixture()
def storage_root():
    path = Path("tests") / ".tmp-storage" / str(uuid.uuid4())
    try:
        yield path
    finally:
        shutil.rmtree(path, ignore_errors=True)


def _create_run(**project_kwargs):
    init_db()
    session = SessionLocal()
    try:
        project = create_project(
            session,
            title="t",
            source_prompt=f"一只猫的旅行-{uuid.uuid4()}",
            **project_kwargs,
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


def test_happy_path_content_approved(storage_root):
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
        Command(
            resume={
                "decision": "approve",
                "comment": None,
                "redo_from": None,
            }
        ),
        config=config,
        version="v2",
    )
    assert not result2.interrupts

    with SessionLocal() as session:
        assert (
            get_project(session, project_id).status
            == ProjectStatus.CONTENT_APPROVED
        )
        run = session.get(WorkflowRun, run_id)
        assert run.status == WorkflowRunStatus.CONTENT_APPROVED
        assert run.current_stage == "content_approved"
        assert run.finished_at is not None
        artifacts = list(
            session.scalars(
                select(Artifact).where(Artifact.project_id == project_id)
            )
        )
        jobs = list(
            session.scalars(
                select(GenerationJob).where(
                    GenerationJob.workflow_run_id == run_id
                )
            )
        )
        completed_events = list(
            session.scalars(
                select(WorkflowEvent).where(
                    WorkflowEvent.workflow_run_id == run_id,
                    WorkflowEvent.event_type == "content_approved",
                )
            )
        )

    assert {item.artifact_type for item in artifacts} == CONTENT_TYPES
    assert all(item.status == ArtifactStatus.APPROVED for item in artifacts)
    assert all(item.created_by_task_id.endswith(":gen0") for item in artifacts)
    assert jobs == []
    assert len(completed_events) == 1


def test_reject_redo_from_story_rebuilds_only_story_and_downstream(
    storage_root,
):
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
        Command(
            resume={
                "decision": "reject",
                "comment": "重写结尾",
                "redo_from": "story",
            }
        ),
        config=config,
        version="v2",
    )
    assert rejected.interrupts

    with SessionLocal() as session:
        artifacts = list(
            session.scalars(
                select(Artifact)
                .where(Artifact.project_id == project_id)
                .order_by(Artifact.artifact_type, Artifact.version_number)
            )
        )

    by_type: dict[ArtifactType, list[Artifact]] = {}
    for artifact in artifacts:
        by_type.setdefault(artifact.artifact_type, []).append(artifact)

    for artifact_type in (
        ArtifactType.CREATIVE_BRIEF,
        ArtifactType.RESEARCH,
    ):
        assert len(by_type[artifact_type]) == 1
        assert by_type[artifact_type][0].status == ArtifactStatus.PENDING_REVIEW
        assert by_type[artifact_type][0].created_by_task_id.endswith(":gen0")

    for artifact_type in (
        ArtifactType.STORY_OUTLINE,
        ArtifactType.SCRIPT,
        ArtifactType.DIALOGUE,
        ArtifactType.STORYBOARD,
    ):
        old, new = by_type[artifact_type]
        assert old.status == ArtifactStatus.SUPERSEDED
        assert old.created_by_task_id.endswith(":gen0")
        assert new.status == ArtifactStatus.PENDING_REVIEW
        assert new.created_by_task_id.endswith(":gen1")
        assert new.content_json["revision_note"] == "重写结尾"

    approved = graph.invoke(
        Command(
            resume={
                "decision": "approve",
                "comment": None,
                "redo_from": None,
            }
        ),
        config=config,
        version="v2",
    )
    assert not approved.interrupts

    with SessionLocal() as session:
        assert (
            get_project(session, project_id).status
            == ProjectStatus.CONTENT_APPROVED
        )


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

    node_chain: list[Callable[[dict], dict]] = [
        nodes.understand_brief,
        nodes.research,
        nodes.story,
        nodes.script,
        nodes.dialogue,
        nodes.storyboard,
    ]
    for node in node_chain:
        first = node(state)
        replayed = node(state)
        assert replayed == first
        state.update(first)

    with SessionLocal() as session:
        artifacts = list(
            session.scalars(
                select(Artifact).where(Artifact.project_id == project_id)
            )
        )
        created_events = list(
            session.scalars(
                select(WorkflowEvent).where(
                    WorkflowEvent.workflow_run_id == run_id,
                    WorkflowEvent.event_type.like("%_created"),
                )
            )
        )

    assert len(artifacts) == 6
    assert len(created_events) == 6
    assert {item.artifact_type for item in artifacts} == CONTENT_TYPES
    assert {
        item.created_by_task_id for item in artifacts
    } == {
        f"{run_id}:brief:gen0",
        f"{run_id}:research:gen0",
        f"{run_id}:story:gen0",
        f"{run_id}:script:gen0",
        f"{run_id}:dialogue:gen0",
        f"{run_id}:storyboard:gen0",
    }


def test_content_nodes_pass_project_constraints_to_mock_provider(storage_root):
    project_id, run_id, _ = _create_run(
        target_duration=90,
        aspect_ratio="9:16",
        language="zh-TW",
        resolution="1080x1920",
        frame_rate=24.0,
    )
    nodes = WorkflowNodes(
        session_factory=SessionLocal,
        storage_root=storage_root,
    )

    result = nodes.understand_brief(
        {
            "project_id": str(project_id),
            "workflow_run_id": str(run_id),
        }
    )

    with SessionLocal() as session:
        artifact = session.get(
            Artifact,
            uuid.UUID(result["brief_artifact_id"]),
        )
        assert artifact.content_json["constraints"] == {
            "format": "short_video",
            "target_duration": 90,
            "aspect_ratio": "9:16",
            "language": "zh-TW",
            "resolution": "1080x1920",
            "frame_rate": 24.0,
        }


def test_mark_content_approved_does_not_duplicate_event(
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

    nodes.mark_content_approved(state)
    nodes.mark_content_approved(state)

    with SessionLocal() as session:
        run = session.get(WorkflowRun, run_id)
        completed_events = list(
            session.scalars(
                select(WorkflowEvent).where(
                    WorkflowEvent.workflow_run_id == run_id,
                    WorkflowEvent.event_type == "content_approved",
                )
            )
        )
        assert run.status == WorkflowRunStatus.CONTENT_APPROVED
        assert run.current_stage == "content_approved"
        assert len(completed_events) == 1
