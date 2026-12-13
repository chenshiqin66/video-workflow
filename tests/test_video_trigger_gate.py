"""VIDEO_TRIGGER=manual：内容审通过后停在视频闸门，点触发才提交生视频。"""

import uuid

import pytest
from langgraph.checkpoint.memory import InMemorySaver
from langgraph.types import Command
from sqlalchemy import select

from ai_video.config import get_settings
from ai_video.db import SessionLocal, init_db
from ai_video.domain.enums import ShotStatus
from ai_video.domain.models import Shot
from ai_video.domain.services import create_project, delete_project_tree, start_run
from ai_video.workflow.graph import build_graph

import tests.test_workflow_unit as unit


TWO_SHOTS = [
    {
        "shot_number": 1,
        "duration_seconds": 4,
        "visual_description": "窗台晒太阳",
        "camera_movement": "中景固定",
        "motion": "猫打盹",
        "narration": "第一段",
        "dialogue_ref": "D1",
        "voiceover_index": 1,
    },
    {
        "shot_number": 2,
        "duration_seconds": 4,
        "visual_description": "猫起身",
        "camera_movement": "缓慢推进",
        "motion": "伸懒腰",
        "narration": "第二段",
        "dialogue_ref": "D2",
        "voiceover_index": 2,
    },
]


@pytest.fixture()
def manual_trigger(monkeypatch, tmp_path):
    monkeypatch.setenv("MEDIA_MODE", "mock")
    monkeypatch.setenv("IMAGE_PROVIDER", "stub")
    monkeypatch.setenv("VIDEO_PROVIDER", "stub")
    monkeypatch.setenv("AUDIO_MODE", "mock")
    monkeypatch.setenv("COMPOSE_MODE", "mock")
    monkeypatch.setenv("VIDEO_TRIGGER", "manual")
    get_settings.cache_clear()
    unit._patch_storyboard(monkeypatch, TWO_SHOTS)
    yield str(tmp_path)
    get_settings.cache_clear()


def _video_trigger_interrupts(result):
    found = {}
    for item in result.interrupts:
        if item.value.get("kind") != "video_trigger":
            continue
        found[item.value["shot_id"]] = item
    return found


def test_manual_trigger_parks_at_gate(manual_trigger):
    assert get_settings().video_trigger == "manual"
    project_id = None
    try:
        init_db()
        with SessionLocal() as session, session.begin():
            project = create_project(
                session,
                title="gate",
                source_prompt=f"闸门-{uuid.uuid4()}",
            )
            session.flush()
            run = start_run(session, project.id)
            project_id, run_id, thread_id = project.id, run.id, run.thread_id

        graph = build_graph(
            InMemorySaver(), session_factory=SessionLocal, storage_root=manual_trigger
        )
        config = {"configurable": {"thread_id": thread_id}}

        started = graph.invoke(
            {"project_id": str(project_id), "workflow_run_id": str(run_id)},
            config=config,
            version="v2",
        )
        assert [i.value["kind"] for i in started.interrupts] == ["content_review"]

        reviewed = graph.invoke(
            Command(resume={"decision": "approve", "comment": None, "redo_from": None}),
            config=config,
            version="v2",
        )
        # 停在视频闸门，而不是镜头审（没有真视频）
        kinds = [i.value["kind"] for i in reviewed.interrupts]
        assert set(kinds) == {"video_trigger"}
        triggers = _video_trigger_interrupts(reviewed)
        assert len(triggers) == 2

        with SessionLocal() as session:
            shots = list(
                session.scalars(
                    select(Shot).where(Shot.project_id == project_id)
                )
            )
            # 闸门阶段还没生成视频，镜头不应是 awaiting_review
            assert all(s.status != ShotStatus.AWAITING_REVIEW for s in shots)
            shot_ids = {str(s.id) for s in shots}
        assert set(triggers) == shot_ids

        # 触发一支镜：放行后进入生成，另一支仍停在闸门
        one_shot = next(iter(shot_ids))
        match = triggers[one_shot]
        after = graph.invoke(
            Command(resume={match.id: {"decision": "generate"}}),
            config=config,
            version="v2",
        )
        remaining = _video_trigger_interrupts(after)
        assert one_shot not in remaining
        assert len(remaining) == 1
    finally:
        if project_id is not None:
            with SessionLocal() as session, session.begin():
                delete_project_tree(session, project_id)


def test_auto_trigger_skips_gate(manual_trigger, monkeypatch):
    monkeypatch.setenv("VIDEO_TRIGGER", "auto")
    get_settings.cache_clear()
    assert get_settings().video_trigger == "auto"
    project_id = None
    try:
        init_db()
        with SessionLocal() as session, session.begin():
            project = create_project(
                session,
                title="auto",
                source_prompt=f"自动-{uuid.uuid4()}",
            )
            session.flush()
            run = start_run(session, project.id)
            project_id, run_id, thread_id = project.id, run.id, run.thread_id

        graph = build_graph(
            InMemorySaver(), session_factory=SessionLocal, storage_root=manual_trigger
        )
        config = {"configurable": {"thread_id": thread_id}}
        graph.invoke(
            {"project_id": str(project_id), "workflow_run_id": str(run_id)},
            config=config,
            version="v2",
        )
        reviewed = graph.invoke(
            Command(resume={"decision": "approve", "comment": None, "redo_from": None}),
            config=config,
            version="v2",
        )
        kinds = [i.value["kind"] for i in reviewed.interrupts]
        # auto 直接跑到镜头审，不停视频闸门
        assert set(kinds) == {"shot_review"}
    finally:
        if project_id is not None:
            with SessionLocal() as session, session.begin():
                delete_project_tree(session, project_id)
