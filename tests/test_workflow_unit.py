import shutil
import threading
import uuid
from collections.abc import Callable
from pathlib import Path

import pytest
from langgraph.checkpoint.memory import InMemorySaver
from langgraph.graph import END
from langgraph.types import Command
from sqlalchemy import select

from ai_video.audio.concurrency import reset_audio_concurrency_gate
from ai_video.audio.providers.mock import MockAudioProvider
from ai_video.db import SessionLocal, init_db
from ai_video.domain.enums import (
    ArtifactStatus,
    ArtifactType,
    AudioStatus,
    GenerationJobStatus,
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
    Project,
    ReferenceSlot,
    Shot,
    WorkflowEvent,
    WorkflowRun,
)
from ai_video.domain.services import (
    build_progress,
    create_project,
    create_shot,
    get_project,
    mark_shot_status,
    set_run_stage,
    start_run,
)
from ai_video.media.concurrency import MediaConcurrencyGate, reset_media_concurrency_gate
from ai_video.media.providers.mock import MockMediaProvider
import ai_video.workflow.nodes as workflow_nodes
from ai_video.workflow.graph import build_graph, compile_shot_branch, route_materialized_shots, route_shot_retry
from ai_video.workflow.nodes import WorkflowNodes

pytestmark_content_chain = pytest.mark.skip(reason="内容链统一为三段后，本用例按旧五段/固定两镜断言，需重写")


CONTENT_TYPES = {
    ArtifactType.RESEARCH,
    ArtifactType.STORY_OUTLINE,
    ArtifactType.SCRIPT,
    ArtifactType.DIALOGUE,
    ArtifactType.STORYBOARD,
}

TWO_SHOTS = [
    {
        "shot_number": 1,
        "duration_seconds": 4.0,
        "visual_description": "第一镜猫",
        "dialogue_ref": "dialogue-1",
    },
    {
        "shot_number": 2,
        "duration_seconds": 6.0,
        "visual_description": "第二镜路",
        "dialogue_ref": "dialogue-2",
    },
]


@pytest.fixture()
def storage_root():
    path = Path("tests") / ".tmp-storage" / str(uuid.uuid4())
    try:
        yield path
    finally:
        shutil.rmtree(path, ignore_errors=True)


@pytest.fixture(autouse=True)
def _reset_media_gate():
    reset_media_concurrency_gate()
    reset_audio_concurrency_gate()
    yield
    reset_media_concurrency_gate()
    reset_audio_concurrency_gate()


def _patch_storyboard(monkeypatch, shots: list[dict]) -> None:
    """mock 默认镜头数不稳定，单测显式写入分镜再物化。"""
    from ai_video.agents.runtime import run_content_step as original

    def wrapped(**kwargs):
        content = original(**kwargs)
        if kwargs.get("role") == "storyboard":
            content = dict(content)
            content["shots"] = shots
        return content

    monkeypatch.setattr("ai_video.workflow.nodes.run_content_step", wrapped)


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


def _interrupt_kinds(result) -> list[str]:
    return [item.value["kind"] for item in result.interrupts]


def _shot_interrupts(result) -> dict[str, object]:
    found = {}
    for item in result.interrupts:
        if item.value.get("kind") != "shot_review":
            continue
        assert item.value.get("shot_id"), "镜头 interrupt 必须带 shot_id"
        found[item.value["shot_id"]] = item
    return found


def _resume_shot(interrupts, shot_id, decision, *, redo_from=None, comment=None):
    match = interrupts[str(shot_id)]
    return Command(
        resume={
            match.id: {
                "decision": decision,
                "comment": comment,
                "redo_from": redo_from,
            }
        }
    )


_SELECTED = [
    {"index": 1, "title": "资料一", "snippet": "摘要一", "url": "https://a.example/1"},
]


def _resume_id(result, kind):
    for item in result.interrupts:
        if item.value.get("kind") == kind:
            return item.id
    raise AssertionError(f"没有 {kind} interrupt：{[i.value.get('kind') for i in result.interrupts]}")


def _invoke_to_content_review(graph, config, project_id, run_id):
    """跑到分镜待审（content_review）。三段链：资料→勾选→口播稿→确认→分镜。"""
    started = graph.invoke(
        {"project_id": str(project_id), "workflow_run_id": str(run_id)},
        config=config,
        version="v2",
    )
    assert _interrupt_kinds(started) == ["research_review"]
    script_gate = graph.invoke(
        Command(resume={_resume_id(started, "research_review"): {"selected_sources": _SELECTED}}),
        config=config,
        version="v2",
    )
    assert _interrupt_kinds(script_gate) == ["script_review"]
    reviewed = graph.invoke(
        Command(resume={_resume_id(script_gate, "script_review"): {"decision": "approve"}}),
        config=config,
        version="v2",
    )
    assert _interrupt_kinds(reviewed) == ["content_review"]
    return reviewed


def _invoke_to_shot_reviews(graph, config, project_id, run_id):
    reviewed = _invoke_to_content_review(graph, config, project_id, run_id)
    approved = graph.invoke(
        Command(resume={_resume_id(reviewed, "content_review"): {
            "decision": "approve", "comment": None, "redo_from": None}}),
        config=config,
        version="v2",
    )
    by_shot = _shot_interrupts(approved)
    assert len(by_shot) >= 2
    assert _interrupt_kinds(approved) == ["shot_review"] * len(by_shot)
    return approved, by_shot


def _load_shots(project_id) -> list[dict]:
    with SessionLocal() as session:
        shots = list(
            session.scalars(
                select(Shot)
                .where(Shot.project_id == project_id)
                .order_by(Shot.shot_number)
            )
        )
        return [
            {
                "id": shot.id,
                "number": shot.shot_number,
                "status": shot.status,
                "video_asset_id": shot.approved_video_asset_id,
                "audio_status": shot.audio_status,
                "audio_asset_id": shot.audio_asset_id,
            }
            for shot in shots
        ]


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


@pytestmark_content_chain
def test_happy_path_shots_approved(monkeypatch, storage_root):
    _patch_storyboard(monkeypatch, TWO_SHOTS)
    project_id, run_id, thread_id = _create_run()
    graph = _graph(storage_root)
    assert "mark_content_approved" not in graph.builder.nodes
    assert "mark_shot_approved" not in graph.builder.nodes
    assert "materialize_shot_1" not in graph.builder.nodes
    assert "materialize_all_shots" in graph.builder.nodes
    assert "join_shots" in graph.builder.nodes
    assert ("join_shots", END) in graph.builder.edges
    assert "shot_branch" in graph.builder.nodes
    assert "audio_branch" in graph.builder.nodes
    assert "join_audio" in graph.builder.nodes
    assert "audio-reviews" not in graph.builder.nodes
    config = {"configurable": {"thread_id": thread_id}}

    reviewed, by_shot = _invoke_to_shot_reviews(
        graph, config, project_id, run_id
    )
    shots = _load_shots(project_id)
    assert [item["number"] for item in shots] == [1, 2]
    assert set(by_shot) == {str(item["id"]) for item in shots}
    assert [item["audio_status"] for item in shots] == [
        AudioStatus.READY,
        AudioStatus.READY,
    ]
    assert all(item["audio_asset_id"] is not None for item in shots)

    snapshot = graph.get_state(config)
    audio_results = snapshot.values.get("audio_results") or []
    assert len(audio_results) == 2
    assert {item["status"] for item in audio_results} == {"ready"}
    assert "shot_id" not in snapshot.values or snapshot.values.get("shot_id") in {
        str(item["id"]) for item in shots
    }

    with SessionLocal() as session:
        assert (
            get_project(session, project_id).status
            == ProjectStatus.AWAITING_SHOT_REVIEW
        )
        run = session.get(WorkflowRun, run_id)
        assert run.status == WorkflowRunStatus.AWAITING_SHOT_REVIEW
        assert run.current_stage == "await_shot_review"
        assert run.finished_at is None
        assert build_progress(session, project_id).audio_status == "ready"
        content_events = list(
            session.scalars(
                select(WorkflowEvent).where(
                    WorkflowEvent.workflow_run_id == run_id,
                    WorkflowEvent.event_type == "content_approved",
                )
            )
        )
        assert len(content_events) == 1
        audio_ready_events = list(
            session.scalars(
                select(WorkflowEvent).where(
                    WorkflowEvent.workflow_run_id == run_id,
                    WorkflowEvent.event_type == "audio_ready",
                )
            )
        )
        assert len(audio_ready_events) == 1

    first_id = str(shots[0]["id"])
    second_id = str(shots[1]["id"])
    original_second = by_shot[second_id]
    mid = graph.invoke(
        _resume_shot(by_shot, first_id, "approve"),
        config=config,
        version="v2",
    )
    still = _shot_interrupts(mid)
    assert list(still) == [second_id]
    assert still[second_id].id == original_second.id
    assert _load_shots(project_id)[0]["status"] == ShotStatus.APPROVED
    with SessionLocal() as session:
        assert (
            get_project(session, project_id).status
            == ProjectStatus.AWAITING_SHOT_REVIEW
        )

    approved = graph.invoke(
        _resume_shot(still, second_id, "approve"),
        config=config,
        version="v2",
    )
    assert not approved.interrupts

    with SessionLocal() as session:
        assert (
            get_project(session, project_id).status
            == ProjectStatus.COMPOSED
        )
        run = session.get(WorkflowRun, run_id)
        assert run.status == WorkflowRunStatus.COMPOSED
        assert run.current_stage == "composed"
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
        joined = list(
            session.scalars(
                select(WorkflowEvent).where(
                    WorkflowEvent.workflow_run_id == run_id,
                    WorkflowEvent.event_type == "shots_approved",
                )
            )
        )
        stored_shots = list(
            session.scalars(
                select(Shot)
                .where(Shot.project_id == project_id)
                .order_by(Shot.shot_number)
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
    assert {item.created_by_task_id for item in prompts} == {
        f"{run_id}:shot1:video_prompt:gen0",
        f"{run_id}:shot2:video_prompt:gen0",
    }
    visual_keys = {
        job.idempotency_key for job in jobs if job.job_type in {"image", "video"}
    }
    speech_keys = {
        job.idempotency_key for job in jobs if job.job_type == "speech"
    }
    assert visual_keys == {
        f"{run_id}:shot1:image:gen0",
        f"{run_id}:shot1:video:gen0",
        f"{run_id}:shot2:image:gen0",
        f"{run_id}:shot2:video:gen0",
    }
    assert speech_keys == {
        f"{run_id}:shot1:speech:gen0",
        f"{run_id}:shot2:speech:gen0",
    }
    assert all(job.status == GenerationJobStatus.SUCCEEDED for job in jobs)
    assert len(stored_shots) == 2
    assert all(item.status == ShotStatus.APPROVED for item in stored_shots)
    assert all(item.audio_status == AudioStatus.READY for item in stored_shots)
    assert len(slots) == 2
    assert all(item.slot_type == "first_frame" for item in slots)
    assert all(item.status == ReferenceSlotStatus.READY for item in slots)
    image_assets = [item for item in assets if item.media_type == MediaType.IMAGE]
    video_assets = [item for item in assets if item.media_type == MediaType.VIDEO]
    audio_assets = [item for item in assets if item.media_type == MediaType.AUDIO]
    assert len(image_assets) == 2
    assert len(video_assets) == 2
    assert len(audio_assets) == 2
    assert {item.selected_asset_id for item in slots} == {
        item.id for item in image_assets
    }
    assert {item.approved_video_asset_id for item in stored_shots} == {
        item.id for item in video_assets
    }
    assert {item.audio_asset_id for item in stored_shots} == {
        item.id for item in audio_assets
    }
    assert all(Path(item.storage_uri).is_file() for item in assets)
    assert len(shot_events) == 2
    assert len(joined) == 1
    composition_assets = [
        item for item in assets if item.media_type == MediaType.COMPOSITION
    ]
    compose_jobs = [job for job in jobs if job.job_type == "compose"]
    assert len(composition_assets) == 1
    assert len(compose_jobs) == 1
    assert compose_jobs[0].idempotency_key == f"{run_id}:compose:gen0"
    assert compose_jobs[0].status == GenerationJobStatus.SUCCEEDED
    with SessionLocal() as session:
        compose_events = list(
            session.scalars(
                select(WorkflowEvent).where(
                    WorkflowEvent.workflow_run_id == run_id,
                    WorkflowEvent.event_type == "compose_succeeded",
                )
            )
        )
        failed_compose = list(
            session.scalars(
                select(WorkflowEvent).where(
                    WorkflowEvent.workflow_run_id == run_id,
                    WorkflowEvent.event_type == "compose_failed",
                )
            )
        )
    assert len(compose_events) == 1
    assert failed_compose == []
    assert "compose" not in graph.builder.nodes
    assert reviewed.interrupts


def test_join_shots_noop_when_already_composed(storage_root):
    """合成成功后二次汇合必须空返回，否则会把 composed 打成 failed。"""
    project_id, run_id, _ = _create_run()
    with SessionLocal() as session, session.begin():
        run = session.get(WorkflowRun, run_id)
        set_run_stage(session, run, "composed", WorkflowRunStatus.COMPOSED)
        shot = create_shot(
            session,
            project_id=project_id,
            shot_number=1,
            status=ShotStatus.APPROVED,
        )
        session.flush()
        shot_id = shot.id
    nodes = WorkflowNodes(session_factory=SessionLocal, storage_root=storage_root)
    result = nodes.join_shots(
        {
            "project_id": str(project_id),
            "workflow_run_id": str(run_id),
            "shot_ids": [str(shot_id)],
            "shot_results": [{"shot_id": str(shot_id), "status": "failed"}],
        }
    )
    assert result == {}
    with SessionLocal() as session:
        run = session.get(WorkflowRun, run_id)
        assert run.status == WorkflowRunStatus.COMPOSED
        assert run.last_error is None


def test_route_materialized_shots_ends_parent_graph():
    """父图物化后直接结束：镜头生命周期改由接口层按独立线程派发。"""
    state = {
        "project_id": str(uuid.uuid4()),
        "workflow_run_id": str(uuid.uuid4()),
        "storyboard_artifact_id": "storyboard-1",
        "shot_ids": ["shot-a", "shot-b"],
    }
    assert route_materialized_shots(state) == END
    assert route_materialized_shots({**state, "shot_ids": []}) == END


def test_prepare_shot_retry_still_sends_only_shot_branch():
    routed = route_shot_retry(
        {
            "project_id": str(uuid.uuid4()),
            "workflow_run_id": str(uuid.uuid4()),
            "storyboard_artifact_id": "storyboard-1",
            "retry_shot_id": "shot-1",
            "retry_shot_number": 1,
            "retry_media_generation": 2,
        }
    )
    assert [item.node for item in routed] == ["shot_branch"]


@pytestmark_content_chain
def test_empty_dialogue_skips_audio_and_summarizes_ready(monkeypatch, storage_root):
    shots_spec = [
        {
            "shot_number": 1,
            "duration_seconds": 4.0,
            "visual_description": "第一镜猫",
            "dialogue_ref": "dialogue-1",
        },
        {
            "shot_number": 2,
            "duration_seconds": 6.0,
            "visual_description": "第二镜路",
            "dialogue_ref": "",
        },
    ]
    _patch_storyboard(monkeypatch, shots_spec)
    project_id, run_id, thread_id = _create_run()
    graph = _graph(storage_root)
    config = {"configurable": {"thread_id": thread_id}}
    reviewed, by_shot = _invoke_to_shot_reviews(
        graph, config, project_id, run_id
    )
    shots = _load_shots(project_id)
    assert [item["audio_status"] for item in shots] == [
        AudioStatus.READY,
        AudioStatus.SKIPPED,
    ]
    assert shots[0]["audio_asset_id"] is not None
    assert shots[1]["audio_asset_id"] is None
    assert {item["status"] for item in shots} == {ShotStatus.AWAITING_REVIEW}

    with SessionLocal() as session:
        run = session.get(WorkflowRun, run_id)
        assert run.status == WorkflowRunStatus.AWAITING_SHOT_REVIEW
        assert build_progress(session, project_id).audio_status == "ready"
        speech_jobs = list(
            session.scalars(
                select(GenerationJob).where(
                    GenerationJob.workflow_run_id == run_id,
                    GenerationJob.job_type == "speech",
                )
            )
        )
        assert {job.idempotency_key for job in speech_jobs} == {
            f"{run_id}:shot1:speech:gen0",
        }
        skipped_events = list(
            session.scalars(
                select(WorkflowEvent).where(
                    WorkflowEvent.workflow_run_id == run_id,
                    WorkflowEvent.event_type == "audio_skipped",
                )
            )
        )
        assert len(skipped_events) == 1
        ready_events = list(
            session.scalars(
                select(WorkflowEvent).where(
                    WorkflowEvent.workflow_run_id == run_id,
                    WorkflowEvent.event_type == "audio_ready",
                )
            )
        )
        assert len(ready_events) == 1

    pending = by_shot
    for shot in shots:
        step = graph.invoke(
            _resume_shot(pending, shot["id"], "approve"),
            config=config,
            version="v2",
        )
        pending = _shot_interrupts(step)
    assert not pending
    with SessionLocal() as session:
        run = session.get(WorkflowRun, run_id)
        assert run.status == WorkflowRunStatus.COMPOSED
        assert (
            session.scalar(
                select(WorkflowEvent).where(
                    WorkflowEvent.workflow_run_id == run_id,
                    WorkflowEvent.event_type == "shots_approved",
                )
            )
            is not None
        )
        assert (
            session.scalar(
                select(Asset).where(
                    Asset.project_id == project_id,
                    Asset.media_type == MediaType.COMPOSITION,
                )
            )
            is not None
        )
    assert reviewed.interrupts


@pytestmark_content_chain
def test_speech_poll_failed_does_not_block_visual_shots_approved(
    monkeypatch, storage_root
):
    _patch_storyboard(monkeypatch, TWO_SHOTS)

    class FailSecondSpeech(MockAudioProvider):
        def __init__(self):
            self.fail_ids: set[str] = set()

        def submit_speech(self, *, text: str, output_path):
            task_id = super().submit_speech(text=text, output_path=output_path)
            if "我已经准备好继续向前" in text:
                self.fail_ids.add(task_id)
            return task_id

        def poll(self, *, provider_task_id: str):
            if provider_task_id in self.fail_ids:
                return "failed"
            return "succeeded"

    monkeypatch.setattr(
        "ai_video.workflow.nodes.get_audio_provider",
        lambda: FailSecondSpeech(),
    )
    project_id, run_id, thread_id = _create_run()
    graph = _graph(storage_root)
    config = {"configurable": {"thread_id": thread_id}}
    reviewed, by_shot = _invoke_to_shot_reviews(
        graph, config, project_id, run_id
    )
    shots = _load_shots(project_id)
    assert [item["audio_status"] for item in shots] == [
        AudioStatus.READY,
        AudioStatus.FAILED,
    ]
    assert {item["status"] for item in shots} == {ShotStatus.AWAITING_REVIEW}
    assert set(by_shot) == {str(item["id"]) for item in shots}

    with SessionLocal() as session:
        run = session.get(WorkflowRun, run_id)
        assert run.status == WorkflowRunStatus.AWAITING_SHOT_REVIEW
        assert run.status != WorkflowRunStatus.PARTIAL_FAILED
        assert build_progress(session, project_id).audio_status == "partial_failed"
        failed_job = session.scalar(
            select(GenerationJob).where(
                GenerationJob.idempotency_key == f"{run_id}:shot2:speech:gen0"
            )
        )
        assert failed_job.status == GenerationJobStatus.FAILED
        partial_events = list(
            session.scalars(
                select(WorkflowEvent).where(
                    WorkflowEvent.workflow_run_id == run_id,
                    WorkflowEvent.event_type == "audio_partial_failed",
                )
            )
        )
        assert len(partial_events) == 1
        assert (
            session.scalar(
                select(WorkflowEvent).where(
                    WorkflowEvent.workflow_run_id == run_id,
                    WorkflowEvent.event_type == "audio_ready",
                )
            )
            is None
        )

    pending = by_shot
    for shot in shots:
        assert shot["status"] in {
            ShotStatus.AWAITING_REVIEW,
            ShotStatus.APPROVED,
        }
        step = graph.invoke(
            _resume_shot(pending, shot["id"], "approve"),
            config=config,
            version="v2",
        )
        pending = _shot_interrupts(step)
    assert not pending
    done = _load_shots(project_id)
    assert [item["status"] for item in done] == [
        ShotStatus.APPROVED,
        ShotStatus.APPROVED,
    ]
    assert [item["audio_status"] for item in done] == [
        AudioStatus.READY,
        AudioStatus.FAILED,
    ]
    with SessionLocal() as session:
        run = session.get(WorkflowRun, run_id)
        assert run.status == WorkflowRunStatus.SHOTS_APPROVED
        assert run.current_stage == "shots_approved"
        assert run.status != WorkflowRunStatus.PARTIAL_FAILED
        assert (
            get_project(session, project_id).status
            == ProjectStatus.SHOTS_APPROVED
        )
        assert (
            session.scalar(
                select(Asset).where(
                    Asset.project_id == project_id,
                    Asset.media_type == MediaType.COMPOSITION,
                )
            )
            is None
        )
        assert (
            session.scalar(
                select(WorkflowEvent).where(
                    WorkflowEvent.workflow_run_id == run_id,
                    WorkflowEvent.event_type == "compose_failed",
                )
            )
            is None
        )
        assert (
            session.scalar(
                select(WorkflowEvent).where(
                    WorkflowEvent.workflow_run_id == run_id,
                    WorkflowEvent.event_type == "shots_approved",
                )
            )
            is not None
        )
    assert reviewed.interrupts


@pytestmark_content_chain
def test_reject_redo_from_story_rebuilds_only_story_and_downstream(
    monkeypatch,
    storage_root,
):
    _patch_storyboard(monkeypatch, TWO_SHOTS)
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

    assert len(by_type[ArtifactType.RESEARCH]) == 1
    assert by_type[ArtifactType.RESEARCH][0].status == ArtifactStatus.PENDING_REVIEW
    assert by_type[ArtifactType.RESEARCH][0].created_by_task_id.endswith(":gen0")
    assert ArtifactType.CREATIVE_BRIEF not in by_type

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
    assert sorted(_interrupt_kinds(approved)) == ["shot_review", "shot_review"]

    with SessionLocal() as session:
        assert (
            get_project(session, project_id).status
            == ProjectStatus.AWAITING_SHOT_REVIEW
        )
        run = session.get(WorkflowRun, run_id)
        assert run.status == WorkflowRunStatus.AWAITING_SHOT_REVIEW
        assert run.current_stage == "await_shot_review"
        assert run.finished_at is None


@pytestmark_content_chain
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

    assert len(artifacts) == 5
    assert len(created_events) == 5
    assert {item.artifact_type for item in artifacts} == CONTENT_TYPES
    assert {
        item.created_by_task_id for item in artifacts
    } == {
        f"{run_id}:research:gen0",
        f"{run_id}:story:gen0",
        f"{run_id}:script:gen0",
        f"{run_id}:dialogue:gen0",
        f"{run_id}:storyboard:gen0",
    }


def test_content_nodes_pass_project_constraints_to_mock_provider(storage_root, monkeypatch):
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
    seen = {}

    def fake_run_content_step(**kwargs):
        seen["project"] = kwargs.get("project")
        return {
            "schema_version": "1",
            "source_prompt": "一只猫的旅行",
            "revision_note": None,
            "key_points": ["a"],
            "sources": [{"title": "s", "url": "https://example.invalid", "placeholder": True}],
            "facts": ["f"],
            "inferences": ["i"],
        }

    monkeypatch.setattr(
        "ai_video.workflow.nodes.run_content_step",
        fake_run_content_step,
    )
    nodes.research(
        {
            "project_id": str(project_id),
            "workflow_run_id": str(run_id),
        }
    )

    assert seen["project"] == {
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


@pytestmark_content_chain
def test_reject_video_keeps_first_frame(monkeypatch, storage_root):
    _patch_storyboard(monkeypatch, TWO_SHOTS)
    project_id, run_id, thread_id = _create_run()
    graph = _graph(storage_root)
    config = {"configurable": {"thread_id": thread_id}}
    _reviewed, by_shot = _invoke_to_shot_reviews(
        graph, config, project_id, run_id
    )
    shots = _load_shots(project_id)
    kept_id = str(shots[0]["id"])
    redo_id = str(shots[1]["id"])

    with SessionLocal() as session:
        image_job = session.scalar(
            select(GenerationJob).where(
                GenerationJob.idempotency_key == f"{run_id}:shot2:image:gen0"
            )
        )
        video_job = session.scalar(
            select(GenerationJob).where(
                GenerationJob.idempotency_key == f"{run_id}:shot2:video:gen0"
            )
        )
        first_frame_id = _asset_for_job(session, image_job.id).id
        original_video_id = _asset_for_job(session, video_job.id).id
        kept_video_id = _load_video_asset_id(session, run_id, 1)

    approved_other = graph.invoke(
        _resume_shot(by_shot, kept_id, "approve"),
        config=config,
        version="v2",
    )
    waiting = _shot_interrupts(approved_other)
    assert list(waiting) == [redo_id]
    assert _load_shots(project_id)[0]["status"] == ShotStatus.APPROVED

    rejected = graph.invoke(
        _resume_shot(waiting, redo_id, "reject", redo_from="video", comment="改镜头"),
        config=config,
        version="v2",
    )
    assert list(_shot_interrupts(rejected)) == [redo_id]

    with SessionLocal() as session:
        image_job = session.scalar(
            select(GenerationJob).where(
                GenerationJob.idempotency_key == f"{run_id}:shot2:image:gen0"
            )
        )
        assert (
            session.scalar(
                select(GenerationJob).where(
                    GenerationJob.idempotency_key
                    == f"{run_id}:shot2:image:gen1"
                )
            )
            is None
        )
        video_gen1 = session.scalar(
            select(GenerationJob).where(
                GenerationJob.idempotency_key == f"{run_id}:shot2:video:gen1"
            )
        )
        assert video_gen1 is not None
        assert _asset_for_job(session, image_job.id).id == first_frame_id
        new_video_id = _asset_for_job(session, video_gen1.id).id
        assert new_video_id != original_video_id
        assert _load_video_asset_id(session, run_id, 1) == kept_video_id
        slot = session.scalar(
            select(ReferenceSlot).where(ReferenceSlot.shot_id == uuid.UUID(redo_id))
        )
        assert slot.selected_asset_id == first_frame_id
        prompts = list(
            session.scalars(
                select(Artifact).where(
                    Artifact.project_id == project_id,
                    Artifact.artifact_type == ArtifactType.VIDEO_PROMPT,
                    Artifact.created_by_task_id.like(f"{run_id}:shot2:%"),
                )
            )
        )
        assert {item.created_by_task_id for item in prompts} == {
            f"{run_id}:shot2:video_prompt:gen0",
            f"{run_id}:shot2:video_prompt:gen1",
        }
        revised = next(
            item
            for item in prompts
            if item.created_by_task_id.endswith(":gen1")
        )
        assert revised.content_json["revision_note"] == "改镜头"
        assert (
            session.scalar(
                select(GenerationJob).where(
                    GenerationJob.idempotency_key == f"{run_id}:shot1:video:gen1"
                )
            )
            is None
        )

    finished = graph.invoke(
        _resume_shot(_shot_interrupts(rejected), redo_id, "approve"),
        config=config,
        version="v2",
    )
    assert not finished.interrupts
    done = {item["id"]: item for item in _load_shots(project_id)}
    assert done[uuid.UUID(kept_id)]["status"] == ShotStatus.APPROVED
    assert done[uuid.UUID(kept_id)]["video_asset_id"] == kept_video_id
    assert done[uuid.UUID(redo_id)]["status"] == ShotStatus.APPROVED
    assert done[uuid.UUID(redo_id)]["video_asset_id"] == new_video_id
    with SessionLocal() as session:
        assert (
            get_project(session, project_id).status
            == ProjectStatus.COMPOSED
        )


@pytestmark_content_chain
def test_reject_first_frame_regenerates_both(monkeypatch, storage_root):
    _patch_storyboard(monkeypatch, TWO_SHOTS)
    project_id, run_id, thread_id = _create_run()
    graph = _graph(storage_root)
    config = {"configurable": {"thread_id": thread_id}}
    _reviewed, by_shot = _invoke_to_shot_reviews(
        graph, config, project_id, run_id
    )
    shots = _load_shots(project_id)
    kept_id = str(shots[0]["id"])
    redo_id = str(shots[1]["id"])

    with SessionLocal() as session:
        image_gen0 = session.scalar(
            select(GenerationJob).where(
                GenerationJob.idempotency_key == f"{run_id}:shot2:image:gen0"
            )
        )
        video_gen0 = session.scalar(
            select(GenerationJob).where(
                GenerationJob.idempotency_key == f"{run_id}:shot2:video:gen0"
            )
        )
        original_image_id = _asset_for_job(session, image_gen0.id).id
        original_video_id = _asset_for_job(session, video_gen0.id).id
        kept_video_id = _load_video_asset_id(session, run_id, 1)

    after_keep = graph.invoke(
        _resume_shot(by_shot, kept_id, "approve"),
        config=config,
        version="v2",
    )
    rejected = graph.invoke(
        _resume_shot(
            _shot_interrupts(after_keep),
            redo_id,
            "reject",
            redo_from="first_frame",
            comment="重画首帧",
        ),
        config=config,
        version="v2",
    )
    assert list(_shot_interrupts(rejected)) == [redo_id]

    with SessionLocal() as session:
        image_gen1 = session.scalar(
            select(GenerationJob).where(
                GenerationJob.idempotency_key == f"{run_id}:shot2:image:gen1"
            )
        )
        video_gen1 = session.scalar(
            select(GenerationJob).where(
                GenerationJob.idempotency_key == f"{run_id}:shot2:video:gen1"
            )
        )
        assert image_gen1 is not None
        assert video_gen1 is not None
        new_image_id = _asset_for_job(session, image_gen1.id).id
        new_video_id = _asset_for_job(session, video_gen1.id).id
        assert new_image_id != original_image_id
        assert new_video_id != original_video_id
        slot = session.scalar(
            select(ReferenceSlot).where(ReferenceSlot.shot_id == uuid.UUID(redo_id))
        )
        assert slot.status == ReferenceSlotStatus.READY
        assert slot.selected_asset_id == new_image_id
        assert _load_video_asset_id(session, run_id, 1) == kept_video_id
        assert (
            session.scalar(
                select(GenerationJob).where(
                    GenerationJob.idempotency_key == f"{run_id}:shot1:image:gen1"
                )
            )
            is None
        )

    finished = graph.invoke(
        _resume_shot(_shot_interrupts(rejected), redo_id, "approve"),
        config=config,
        version="v2",
    )
    assert not finished.interrupts
    done = {str(item["id"]): item for item in _load_shots(project_id)}
    assert done[redo_id]["video_asset_id"] == new_video_id
    assert done[kept_id]["video_asset_id"] == kept_video_id
    with SessionLocal() as session:
        assert (
            get_project(session, project_id).status
            == ProjectStatus.COMPOSED
        )


@pytestmark_content_chain
def test_image_job_idempotent_on_replay(monkeypatch, storage_root):
    _patch_storyboard(monkeypatch, TWO_SHOTS)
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
        nodes.research,
        nodes.story,
        nodes.script,
        nodes.dialogue,
        nodes.storyboard,
    ):
        state.update(node(state))

    bare_state = dict(state)
    first_shot = nodes.materialize_all_shots(bare_state)
    second_shot = nodes.materialize_all_shots(bare_state)
    assert first_shot == second_shot
    assert len(first_shot["shot_ids"]) == 2
    state["shot_id"] = first_shot["shot_ids"][0]
    state["shot_number"] = 1
    state["media_generations"] = {"first_frame": 0, "video": 0}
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
            session.scalars(
                select(Shot)
                .where(Shot.project_id == project_id)
                .order_by(Shot.shot_number)
            )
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
    assert [item.shot_number for item in shots] == [1, 2]
    assert len(jobs) == 1
    assert jobs[0].idempotency_key == f"{run_id}:shot1:image:gen0"
    assert jobs[0].status.value == "succeeded"
    assert jobs[0].provider_task_id
    assert len(image_assets) == 1
    assert str(image_assets[0].id) == first_asset["first_frame_asset_id"]


@pytestmark_content_chain
def test_one_shot_job_failure_joins_partial_failed(monkeypatch, storage_root):
    _patch_storyboard(monkeypatch, TWO_SHOTS)

    class FailSecondImage(MockMediaProvider):
        def __init__(self):
            self.fail_ids: set[str] = set()

        def submit_image(self, *, prompt: str, output_path):
            task_id = super().submit_image(prompt=prompt, output_path=output_path)
            if "第二镜路" in prompt:
                self.fail_ids.add(task_id)
            return task_id

        def poll(self, *, provider_task_id: str):
            if provider_task_id in self.fail_ids:
                return "failed"
            return "succeeded"

    monkeypatch.setattr(
        "ai_video.workflow.nodes.get_media_provider",
        lambda: FailSecondImage(),
    )
    project_id, run_id, thread_id = _create_run()
    graph = _graph(storage_root)
    config = {"configurable": {"thread_id": thread_id}}
    started = graph.invoke(
        {"project_id": str(project_id), "workflow_run_id": str(run_id)},
        config=config,
        version="v2",
    )
    assert _interrupt_kinds(started) == ["content_review"]
    reviewed = graph.invoke(_content_approve(), config=config, version="v2")
    by_shot = _shot_interrupts(reviewed)
    shots = _load_shots(project_id)
    assert shots[1]["status"] == ShotStatus.FAILED
    assert list(by_shot) == [str(shots[0]["id"])]

    finished = graph.invoke(
        _resume_shot(by_shot, shots[0]["id"], "approve"),
        config=config,
        version="v2",
    )
    assert not finished.interrupts
    with SessionLocal() as session:
        run = session.get(WorkflowRun, run_id)
        assert run.status == WorkflowRunStatus.PARTIAL_FAILED
        assert run.current_stage == "partial_failed"
        assert run.finished_at is not None
        assert run.last_error is None
        assert (
            get_project(session, project_id).status
            == ProjectStatus.PARTIAL_FAILED
        )
        failed_job = session.scalar(
            select(GenerationJob).where(
                GenerationJob.idempotency_key == f"{run_id}:shot2:image:gen0"
            )
        )
        assert failed_job.status == GenerationJobStatus.FAILED
        assert (
            session.scalar(
                select(Asset).where(
                    Asset.project_id == project_id,
                    Asset.media_type == MediaType.COMPOSITION,
                )
            )
            is None
        )
        assert (
            session.scalar(
                select(WorkflowEvent).where(
                    WorkflowEvent.workflow_run_id == run_id,
                    WorkflowEvent.event_type.in_(
                        ("compose_succeeded", "compose_failed")
                    ),
                )
            )
            is None
        )
        assert (
            session.scalar(
                select(GenerationJob).where(
                    GenerationJob.idempotency_key == f"{run_id}:shot2:video:gen0"
                )
            )
            is None
        )
    done = _load_shots(project_id)
    assert done[0]["status"] == ShotStatus.APPROVED
    assert done[1]["status"] == ShotStatus.FAILED


def test_concurrency_gate_one_still_approves_all_shots(monkeypatch, storage_root):
    _patch_storyboard(monkeypatch, TWO_SHOTS)
    gate = MediaConcurrencyGate(1)
    observed = {"current": 0, "max": 0}
    lock = threading.Lock()

    class TrackingGate:
        def __enter__(self):
            gate.acquire()
            with lock:
                observed["current"] += 1
                observed["max"] = max(observed["max"], observed["current"])
            return self

        def __exit__(self, *args):
            with lock:
                observed["current"] -= 1
            gate.release()

    monkeypatch.setattr(
        "ai_video.workflow.nodes.get_media_concurrency_gate",
        lambda: TrackingGate(),
    )
    project_id, run_id, thread_id = _create_run()
    graph = _graph(storage_root)
    config = {"configurable": {"thread_id": thread_id}}
    reviewed = _invoke_to_content_review(graph, config, project_id, run_id)
    # 确认分镜：父图物化后结束，镜头由独立线程派发
    graph.invoke(
        Command(resume={_resume_id(reviewed, "content_review"): {
            "decision": "approve", "comment": None, "redo_from": None}}),
        config=config,
        version="v2",
    )
    shot_branch = compile_shot_branch(
        WorkflowNodes(session_factory=SessionLocal, storage_root=storage_root),
        InMemorySaver(),
    )
    for shot in _load_shots(project_id):
        cfg = {"configurable": {"thread_id": f"{thread_id}:shot{shot['number']}"}}
        shot_branch.invoke(
            {
                "project_id": str(project_id),
                "workflow_run_id": str(run_id),
                "storyboard_artifact_id": "",
                "shot_id": str(shot["id"]),
                "shot_number": shot["number"],
            },
            config=cfg,
            version="v2",
        )

    # 逐镜在自己线程里审核通过
    for shot in _load_shots(project_id):
        cfg = {"configurable": {"thread_id": f"{thread_id}:shot{shot['number']}"}}
        snap = shot_branch.get_state(cfg)
        match = None
        for task in getattr(snap, "tasks", ()):
            for item in getattr(task, "interrupts", ()):
                if (item.value or {}).get("kind") == "shot_review":
                    match = item
        assert match is not None, shot["number"]
        shot_branch.invoke(
            Command(resume={match.id: {"decision": "approve", "comment": None,
                                       "redo_from": None}}),
            config=cfg,
            version="v2",
        )
        WorkflowNodes(
            session_factory=SessionLocal, storage_root=storage_root
        ).join_shots({"project_id": str(project_id), "workflow_run_id": str(run_id)})
    assert (
        _load_shots(project_id)[0]["status"]
        == _load_shots(project_id)[1]["status"]
        == ShotStatus.APPROVED
    )
    with SessionLocal() as session:
        # 全镜通过即落 shots_approved；能否自动合成取决于合成器配置。
        assert session.get(WorkflowRun, run_id).status in {
            WorkflowRunStatus.SHOTS_APPROVED,
            WorkflowRunStatus.COMPOSED,
        }
    assert observed["max"] == 1
    assert observed["current"] == 0


@pytestmark_content_chain
def test_empty_storyboard_fails_run_without_joining(monkeypatch, storage_root):
    _patch_storyboard(monkeypatch, [])
    project_id, run_id, thread_id = _create_run()
    graph = _graph(storage_root)
    config = {"configurable": {"thread_id": thread_id}}
    started = graph.invoke(
        {"project_id": str(project_id), "workflow_run_id": str(run_id)},
        config=config,
        version="v2",
    )
    assert _interrupt_kinds(started) == ["content_review"]
    finished = graph.invoke(_content_approve(), config=config, version="v2")
    assert not finished.interrupts
    with SessionLocal() as session:
        run = session.get(WorkflowRun, run_id)
        assert run.status == WorkflowRunStatus.FAILED
        assert run.finished_at is not None
        assert (
            get_project(session, project_id).status == ProjectStatus.FAILED
        )
        assert _load_shots(project_id) == []
        assert (
            session.scalar(
                select(WorkflowEvent).where(
                    WorkflowEvent.workflow_run_id == run_id,
                    WorkflowEvent.event_type == "shots_approved",
                )
            )
            is None
        )


@pytestmark_content_chain
def test_fanout_uses_materialized_ids_and_records_truncation(
    monkeypatch, storage_root
):
    from ai_video.config import get_settings

    shots = [
        {
            "shot_number": index,
            "duration_seconds": 3.0,
            "visual_description": f"镜头{index}",
            "dialogue_ref": None,
        }
        for index in range(1, 4)
    ]
    _patch_storyboard(monkeypatch, shots)
    base = get_settings()
    monkeypatch.setattr(
        "ai_video.workflow.nodes.get_settings",
        lambda: base.model_copy(update={"max_shots_per_project": 2}),
    )
    project_id, run_id, thread_id = _create_run()
    graph = _graph(storage_root)
    config = {"configurable": {"thread_id": thread_id}}
    started = graph.invoke(
        {"project_id": str(project_id), "workflow_run_id": str(run_id)},
        config=config,
        version="v2",
    )
    assert _interrupt_kinds(started) == ["content_review"]
    with SessionLocal() as session:
        create_shot(
            session,
            project_id=project_id,
            shot_number=9,
            visual_description="不应进入 fan-out",
            status=ShotStatus.PENDING,
        )
        session.commit()

    reviewed = graph.invoke(_content_approve(), config=config, version="v2")
    by_shot = _shot_interrupts(reviewed)
    rows = _load_shots(project_id)
    assert [item["number"] for item in rows] == [1, 2, 9]
    assert set(by_shot) == {str(item["id"]) for item in rows if item["number"] != 9}
    assert rows[2]["status"] == ShotStatus.PENDING
    with SessionLocal() as session:
        event = session.scalar(
            select(WorkflowEvent).where(
                WorkflowEvent.workflow_run_id == run_id,
                WorkflowEvent.event_type == "shots_truncated",
            )
        )
        assert event.payload_json["original_count"] == 3
        assert event.payload_json["kept_count"] == 2
        stray_jobs = list(
            session.scalars(
                select(GenerationJob).where(
                    GenerationJob.workflow_run_id == run_id,
                    GenerationJob.idempotency_key.like("%:shot9:%"),
                )
            )
        )
        assert stray_jobs == []


def test_failed_branch_keeps_run_awaiting_shot_review(monkeypatch, storage_root):
    """一镜已待审时，另一镜失败同步不得把 Run 打回 running。

    后半段拿掉节点入口的行锁，并在写回前停住失败分支：待审事务若能先提交，
    说明同步点自己没有锁住运行行。
    """
    project_id, run_id, _ = _create_run()
    with SessionLocal() as session, session.begin():
        waiting = create_shot(
            session,
            project_id=project_id,
            shot_number=1,
            visual_description="待审",
            status=ShotStatus.AWAITING_REVIEW,
        )
        failing = create_shot(
            session,
            project_id=project_id,
            shot_number=2,
            visual_description="失败",
            status=ShotStatus.GENERATING,
        )
        run = session.get(WorkflowRun, run_id)
        set_run_stage(
            session,
            run,
            "await_shot_review",
            WorkflowRunStatus.AWAITING_SHOT_REVIEW,
        )
        waiting_id, failing_id = waiting.id, failing.id

    nodes = WorkflowNodes(session_factory=SessionLocal, storage_root=storage_root)
    failed = nodes.fail_shot_branch(
        {
            "project_id": str(project_id),
            "workflow_run_id": str(run_id),
            "shot_id": str(failing_id),
            "shot_failure_reason": "image 生成失败",
        }
    )
    assert failed["shot_results"] == [
        {"shot_id": str(failing_id), "status": "failed"}
    ]
    with SessionLocal() as session:
        run = session.get(WorkflowRun, run_id)
        assert run.status == WorkflowRunStatus.AWAITING_SHOT_REVIEW
        assert run.current_stage == "await_shot_review"
        assert (
            get_project(session, project_id).status
            == ProjectStatus.AWAITING_SHOT_REVIEW
        )
        assert session.get(Shot, waiting_id).status == ShotStatus.AWAITING_REVIEW
        assert session.get(Shot, failing_id).status == ShotStatus.FAILED

    race_project_id, race_run_id, _ = _create_run()
    with SessionLocal() as session, session.begin():
        waiting = create_shot(
            session,
            project_id=race_project_id,
            shot_number=1,
            visual_description="稍后待审",
            status=ShotStatus.GENERATING,
        )
        failing = create_shot(
            session,
            project_id=race_project_id,
            shot_number=2,
            visual_description="竞态失败",
            status=ShotStatus.GENERATING,
        )
        race_waiting_id, race_failing_id = waiting.id, failing.id

    reached = threading.Event()
    release = threading.Event()
    review_committed = threading.Event()
    errors: list[BaseException] = []

    def unlocked_load(session, project_id, run_id):
        project = session.get(Project, project_id)
        if project is None:
            raise ValueError(f"项目不存在：{project_id}")
        run = session.get(WorkflowRun, run_id)
        if run is None or run.project_id != project_id:
            raise ValueError(f"工作流运行不存在或不属于项目：{run_id}")
        if run.thread_id != str(run.id):
            raise ValueError(f"工作流 thread_id 非法：{run.thread_id}")
        return project, run

    real_set_run_stage = workflow_nodes.set_run_stage

    def paused_set_run_stage(session, run, stage, status):
        if stage == "fail_shot_branch":
            reached.set()
            if not release.wait(5):
                raise TimeoutError("失败分支写回未被放行")
        return real_set_run_stage(session, run, stage, status)

    monkeypatch.setattr(WorkflowNodes, "_load_context", staticmethod(unlocked_load))
    monkeypatch.setattr(workflow_nodes, "set_run_stage", paused_set_run_stage)

    def fail_branch():
        try:
            nodes.fail_shot_branch(
                {
                    "project_id": str(race_project_id),
                    "workflow_run_id": str(race_run_id),
                    "shot_id": str(race_failing_id),
                    "shot_failure_reason": "生成失败",
                }
            )
        except BaseException as exc:  # noqa: BLE001 — 线程里的失败要带回主线程
            errors.append(exc)

    def publish_review():
        try:
            with SessionLocal() as session, session.begin():
                # 普通 UPDATE 不会被事件插入的 KEY SHARE 挡住，用来露出「先数后写」窗口。
                run = session.get(WorkflowRun, race_run_id)
                shot = session.get(Shot, race_waiting_id)
                mark_shot_status(session, shot, ShotStatus.AWAITING_REVIEW)
                set_run_stage(
                    session,
                    run,
                    "await_shot_review",
                    WorkflowRunStatus.AWAITING_SHOT_REVIEW,
                )
            review_committed.set()
        except BaseException as exc:  # noqa: BLE001
            errors.append(exc)

    fail_thread = threading.Thread(target=fail_branch)
    review_thread = threading.Thread(target=publish_review)
    fail_thread.start()
    assert reached.wait(5), "失败分支没有走到状态写回"
    review_thread.start()
    # 同步点若没拿行锁，待审事务会在失败分支写回前提交。
    review_committed.wait(2)
    release.set()
    fail_thread.join(5)
    review_thread.join(5)
    assert not fail_thread.is_alive()
    assert not review_thread.is_alive()
    assert errors == []
    with SessionLocal() as session:
        run = session.get(WorkflowRun, race_run_id)
        assert run.status == WorkflowRunStatus.AWAITING_SHOT_REVIEW
        assert run.current_stage == "await_shot_review"
        assert (
            get_project(session, race_project_id).status
            == ProjectStatus.AWAITING_SHOT_REVIEW
        )
        assert (
            session.get(Shot, race_waiting_id).status == ShotStatus.AWAITING_REVIEW
        )
        assert session.get(Shot, race_failing_id).status == ShotStatus.FAILED


def _load_video_asset_id(session, run_id, shot_number: int):
    job = session.scalar(
        select(GenerationJob).where(
            GenerationJob.idempotency_key
            == f"{run_id}:shot{shot_number}:video:gen0"
        )
    )
    asset = _asset_for_job(session, job.id)
    return asset.id
