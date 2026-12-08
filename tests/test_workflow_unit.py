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
    MediaType,
    ProjectStatus,
    ReferenceSlotStatus,
    ShotStatus,
    WorkflowRunStatus,
)
from ai_video.domain.models import (
    Artifact,
    Asset,
    GenerationJob,
    ReferenceSlot,
    Shot,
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


def _graph(storage_root):
    return build_graph(
        InMemorySaver(),
        session_factory=SessionLocal,
        storage_root=storage_root,
    )


def _content_approve():
    return Command(
        resume={"decision": "approve", "comment": None, "redo_from": None}
    )


def _shot_review(decision, *, redo_from=None, comment=None):
    return Command(
        resume={
            "decision": decision,
            "comment": comment,
            "redo_from": redo_from,
        }
    )


def _interrupt_kinds(result) -> list[str]:
    return [item.value["kind"] for item in result.interrupts]


def _invoke_to_shot_review(graph, config, project_id, run_id):
    started = graph.invoke(
        {"project_id": str(project_id), "workflow_run_id": str(run_id)},
        config=config,
        version="v2",
    )
    assert _interrupt_kinds(started) == ["content_review"]
    reviewed = graph.invoke(_content_approve(), config=config, version="v2")
    assert _interrupt_kinds(reviewed) == ["shot_review"]
    return reviewed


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


def test_happy_path_shot_approved(storage_root):
    project_id, run_id, thread_id = _create_run()
    graph = _graph(storage_root)
    assert "mark_content_approved" not in graph.builder.nodes
    assert "mark_shot_approved" in graph.builder.nodes
    config = {"configurable": {"thread_id": thread_id}}

    _invoke_to_shot_review(graph, config, project_id, run_id)

    with SessionLocal() as session:
        assert (
            get_project(session, project_id).status
            == ProjectStatus.AWAITING_SHOT_REVIEW
        )
        run = session.get(WorkflowRun, run_id)
        assert run.status == WorkflowRunStatus.AWAITING_SHOT_REVIEW
        assert run.current_stage == "await_shot_review"
        assert run.finished_at is None
        content_events = list(
            session.scalars(
                select(WorkflowEvent).where(
                    WorkflowEvent.workflow_run_id == run_id,
                    WorkflowEvent.event_type == "content_approved",
                )
            )
        )
        assert len(content_events) == 1

    approved = graph.invoke(
        _shot_review("approve"),
        config=config,
        version="v2",
    )
    assert not approved.interrupts

    with SessionLocal() as session:
        assert (
            get_project(session, project_id).status
            == ProjectStatus.SHOT_APPROVED
        )
        run = session.get(WorkflowRun, run_id)
        assert run.status == WorkflowRunStatus.SHOT_APPROVED
        assert run.current_stage == "shot_approved"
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
        shots = list(
            session.scalars(select(Shot).where(Shot.project_id == project_id))
        )
        slots = list(
            session.scalars(
                select(ReferenceSlot).where(
                    ReferenceSlot.project_id == project_id
                )
            )
        )
        assets = list(
            session.scalars(select(Asset).where(Asset.project_id == project_id))
        )
        shot_events = list(
            session.scalars(
                select(WorkflowEvent).where(
                    WorkflowEvent.workflow_run_id == run_id,
                    WorkflowEvent.event_type == "shot_approved",
                )
            )
        )

    content = [item for item in artifacts if item.artifact_type in CONTENT_TYPES]
    prompts = [
        item
        for item in artifacts
        if item.artifact_type == ArtifactType.VIDEO_PROMPT
    ]
    assert len(content) == 6
    assert all(item.status == ArtifactStatus.APPROVED for item in content)
    assert all(item.created_by_task_id.endswith(":gen0") for item in content)
    assert len(prompts) == 1
    assert prompts[0].created_by_task_id == f"{run_id}:video_prompt:gen0"
    assert {job.job_type for job in jobs} == {"image", "video"}
    assert {job.idempotency_key for job in jobs} == {
        f"{run_id}:shot1:image:gen0",
        f"{run_id}:shot1:video:gen0",
    }
    assert len(shots) == 1
    assert shots[0].shot_number == 1
    assert shots[0].status == ShotStatus.APPROVED
    assert len(slots) == 1
    assert slots[0].slot_type == "first_frame"
    assert slots[0].status == ReferenceSlotStatus.READY
    image_assets = [item for item in assets if item.media_type == MediaType.IMAGE]
    video_assets = [item for item in assets if item.media_type == MediaType.VIDEO]
    assert len(image_assets) == 1
    assert len(video_assets) == 1
    assert slots[0].selected_asset_id == image_assets[0].id
    assert shots[0].approved_video_asset_id == video_assets[0].id
    assert Path(image_assets[0].storage_uri).is_file()
    assert Path(video_assets[0].storage_uri).is_file()
    assert len(shot_events) == 1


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
    assert _interrupt_kinds(approved) == ["shot_review"]

    with SessionLocal() as session:
        assert (
            get_project(session, project_id).status
            == ProjectStatus.AWAITING_SHOT_REVIEW
        )
        run = session.get(WorkflowRun, run_id)
        assert run.status == WorkflowRunStatus.AWAITING_SHOT_REVIEW
        assert run.current_stage == "await_shot_review"
        assert run.finished_at is None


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


def _asset_for_job(session, job_id):
    return session.scalar(
        select(Asset).where(Asset.created_by_job_id == job_id)
    )


def test_reject_video_keeps_first_frame(storage_root):
    project_id, run_id, thread_id = _create_run()
    graph = _graph(storage_root)
    config = {"configurable": {"thread_id": thread_id}}
    _invoke_to_shot_review(graph, config, project_id, run_id)

    with SessionLocal() as session:
        image_job = session.scalar(
            select(GenerationJob).where(
                GenerationJob.idempotency_key == f"{run_id}:shot1:image:gen0"
            )
        )
        video_job = session.scalar(
            select(GenerationJob).where(
                GenerationJob.idempotency_key == f"{run_id}:shot1:video:gen0"
            )
        )
        first_frame_id = _asset_for_job(session, image_job.id).id
        original_video_id = _asset_for_job(session, video_job.id).id

    rejected = graph.invoke(
        _shot_review("reject", redo_from="video", comment="改镜头"),
        config=config,
        version="v2",
    )
    assert _interrupt_kinds(rejected) == ["shot_review"]

    with SessionLocal() as session:
        image_job = session.scalar(
            select(GenerationJob).where(
                GenerationJob.idempotency_key == f"{run_id}:shot1:image:gen0"
            )
        )
        assert (
            session.scalar(
                select(GenerationJob).where(
                    GenerationJob.idempotency_key
                    == f"{run_id}:shot1:image:gen1"
                )
            )
            is None
        )
        video_gen1 = session.scalar(
            select(GenerationJob).where(
                GenerationJob.idempotency_key == f"{run_id}:shot1:video:gen1"
            )
        )
        assert video_gen1 is not None
        assert _asset_for_job(session, image_job.id).id == first_frame_id
        new_video_id = _asset_for_job(session, video_gen1.id).id
        assert new_video_id != original_video_id
        slot = session.scalar(
            select(ReferenceSlot).where(ReferenceSlot.project_id == project_id)
        )
        assert slot.selected_asset_id == first_frame_id
        prompts = list(
            session.scalars(
                select(Artifact).where(
                    Artifact.project_id == project_id,
                    Artifact.artifact_type == ArtifactType.VIDEO_PROMPT,
                )
            )
        )
        assert {item.created_by_task_id for item in prompts} == {
            f"{run_id}:video_prompt:gen0",
            f"{run_id}:video_prompt:gen1",
        }
        revised = next(
            item
            for item in prompts
            if item.created_by_task_id.endswith(":gen1")
        )
        assert revised.content_json["revision_note"] == "改镜头"

    finished = graph.invoke(
        _shot_review("approve"),
        config=config,
        version="v2",
    )
    assert not finished.interrupts
    with SessionLocal() as session:
        shot = session.scalar(
            select(Shot).where(Shot.project_id == project_id)
        )
        assert shot.status == ShotStatus.APPROVED
        assert shot.approved_video_asset_id == new_video_id
        assert (
            get_project(session, project_id).status
            == ProjectStatus.SHOT_APPROVED
        )


def test_reject_first_frame_regenerates_both(storage_root):
    project_id, run_id, thread_id = _create_run()
    graph = _graph(storage_root)
    config = {"configurable": {"thread_id": thread_id}}
    _invoke_to_shot_review(graph, config, project_id, run_id)

    with SessionLocal() as session:
        image_gen0 = session.scalar(
            select(GenerationJob).where(
                GenerationJob.idempotency_key == f"{run_id}:shot1:image:gen0"
            )
        )
        video_gen0 = session.scalar(
            select(GenerationJob).where(
                GenerationJob.idempotency_key == f"{run_id}:shot1:video:gen0"
            )
        )
        original_image_id = _asset_for_job(session, image_gen0.id).id
        original_video_id = _asset_for_job(session, video_gen0.id).id

    rejected = graph.invoke(
        _shot_review("reject", redo_from="first_frame", comment="重画首帧"),
        config=config,
        version="v2",
    )
    assert _interrupt_kinds(rejected) == ["shot_review"]

    with SessionLocal() as session:
        image_gen1 = session.scalar(
            select(GenerationJob).where(
                GenerationJob.idempotency_key == f"{run_id}:shot1:image:gen1"
            )
        )
        video_gen1 = session.scalar(
            select(GenerationJob).where(
                GenerationJob.idempotency_key == f"{run_id}:shot1:video:gen1"
            )
        )
        assert image_gen1 is not None
        assert video_gen1 is not None
        new_image_id = _asset_for_job(session, image_gen1.id).id
        new_video_id = _asset_for_job(session, video_gen1.id).id
        assert new_image_id != original_image_id
        assert new_video_id != original_video_id
        slot = session.scalar(
            select(ReferenceSlot).where(ReferenceSlot.project_id == project_id)
        )
        assert slot.status == ReferenceSlotStatus.READY
        assert slot.selected_asset_id == new_image_id
        assert (
            session.scalar(
                select(Shot).where(Shot.project_id == project_id)
            ).shot_number
            == 1
        )
        shots = list(
            session.scalars(select(Shot).where(Shot.project_id == project_id))
        )
        assert len(shots) == 1

    finished = graph.invoke(
        _shot_review("approve"),
        config=config,
        version="v2",
    )
    assert not finished.interrupts
    with SessionLocal() as session:
        shot = session.scalar(
            select(Shot).where(Shot.project_id == project_id)
        )
        assert shot.approved_video_asset_id == new_video_id
        assert (
            get_project(session, project_id).status
            == ProjectStatus.SHOT_APPROVED
        )


def test_image_job_idempotent_on_replay(storage_root):
    project_id, run_id, _ = _create_run()
    nodes = WorkflowNodes(
        session_factory=SessionLocal,
        storage_root=storage_root,
    )
    state = {
        "project_id": str(project_id),
        "workflow_run_id": str(run_id),
    }
    for node in (
        nodes.understand_brief,
        nodes.research,
        nodes.story,
        nodes.script,
        nodes.dialogue,
        nodes.storyboard,
    ):
        state.update(node(state))

    bare_state = dict(state)
    first_shot = nodes.materialize_shot_1(bare_state)
    second_shot = nodes.materialize_shot_1(bare_state)
    assert first_shot == second_shot
    state.update(first_shot)
    assert nodes.materialize_shot_1(state) == first_shot
    state.update(nodes.ensure_first_frame_slot(state))

    first_job = nodes.submit_image_job(state)
    second_job = nodes.submit_image_job(state)
    assert first_job == second_job
    state.update(first_job)
    first_asset = nodes.await_image_job(state)
    second_asset = nodes.await_image_job(state)
    assert first_asset == second_asset

    with SessionLocal() as session:
        shots = list(
            session.scalars(select(Shot).where(Shot.project_id == project_id))
        )
        jobs = list(
            session.scalars(
                select(GenerationJob).where(
                    GenerationJob.workflow_run_id == run_id,
                    GenerationJob.job_type == "image",
                )
            )
        )
        image_assets = list(
            session.scalars(
                select(Asset).where(
                    Asset.project_id == project_id,
                    Asset.media_type == MediaType.IMAGE,
                )
            )
        )
    assert len(shots) == 1
    assert shots[0].shot_number == 1
    assert len(jobs) == 1
    assert jobs[0].idempotency_key == f"{run_id}:shot1:image:gen0"
    assert jobs[0].status.value == "succeeded"
    assert jobs[0].provider_task_id
    assert len(image_assets) == 1
    assert str(image_assets[0].id) == first_asset["first_frame_asset_id"]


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
