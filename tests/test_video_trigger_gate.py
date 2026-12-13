"""VIDEO_TRIGGER 闸门开关：manual 停在每镜闸门，auto 直接到镜头审。

内容链统一后要先过三个停靠点（research → script → 分镜确认）才到镜头，
这里用一个 helper 走到视频闸门/镜头审。
"""

import uuid

import pytest
from langgraph.checkpoint.memory import InMemorySaver
from langgraph.types import Command
from sqlalchemy import select

from ai_video.config import get_settings
from ai_video.db import SessionLocal, init_db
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

_SELECTED = [
    {"index": 1, "title": "资料一", "snippet": "摘要一", "url": "https://a.example/1"},
]


@pytest.fixture()
def env(monkeypatch, tmp_path):
    monkeypatch.setenv("MEDIA_MODE", "mock")
    monkeypatch.setenv("IMAGE_PROVIDER", "stub")
    monkeypatch.setenv("VIDEO_PROVIDER", "stub")
    monkeypatch.setenv("AUDIO_MODE", "mock")
    monkeypatch.setenv("COMPOSE_MODE", "mock")
    get_settings.cache_clear()
    unit._patch_storyboard(monkeypatch, TWO_SHOTS)
    yield str(tmp_path)
    get_settings.cache_clear()


def _kinds(result):
    return [i.value.get("kind") for i in result.interrupts]


def _run_through_content(graph, config, project_id, run_id):
    """跑到分镜待审（content_review），返回该 interrupt。"""
    first = graph.invoke(
        {"project_id": str(project_id), "workflow_run_id": str(run_id)},
        config=config,
        version="v2",
    )
    assert _kinds(first) == ["research_review"]
    second = graph.invoke(
        Command(resume={first.interrupts[0].id: {"selected_sources": _SELECTED}}),
        config=config,
        version="v2",
    )
    assert _kinds(second) == ["script_review"]
    third = graph.invoke(
        Command(resume={second.interrupts[0].id: {"decision": "approve"}}),
        config=config,
        version="v2",
    )
    assert _kinds(third) == ["content_review"]
    return third


def _approve_content(graph, config, third):
    return graph.invoke(
        Command(
            resume={
                third.interrupts[0].id: {
                    "decision": "approve",
                    "comment": None,
                    "redo_from": None,
                }
            }
        ),
        config=config,
        version="v2",
    )


def _video_trigger_interrupts(result):
    return {
        i.value["shot_id"]: i
        for i in result.interrupts
        if i.value.get("kind") == "video_trigger"
    }


def _run_project(env, monkeypatch):
    project_id = None
    init_db()
    with SessionLocal() as session, session.begin():
        project = create_project(
            session, title="gate", source_prompt=f"闸门-{uuid.uuid4()}"
        )
        session.flush()
        run = start_run(session, project.id)
        project_id, run_id, thread_id = project.id, run.id, run.thread_id
    graph = build_graph(
        InMemorySaver(), session_factory=SessionLocal, storage_root=env
    )
    return graph, project_id, run_id, thread_id


def test_manual_trigger_parks_at_gate(env, monkeypatch):
    monkeypatch.setenv("VIDEO_TRIGGER", "manual")
    get_settings.cache_clear()
    project_id = None
    try:
        graph, project_id, run_id, thread_id = _run_project(env, monkeypatch)
        config = {"configurable": {"thread_id": thread_id}}
        third = _run_through_content(graph, config, project_id, run_id)
        reviewed = _approve_content(graph, config, third)

        kinds = _kinds(reviewed)
        assert set(kinds) == {"video_trigger"}
        triggers = _video_trigger_interrupts(reviewed)
        with SessionLocal() as session:
            shots = list(
                session.scalars(select(Shot).where(Shot.project_id == project_id))
            )
            shot_ids = {str(s.id) for s in shots}
            assert all(s.status.value != "awaiting_review" for s in shots)
        assert set(triggers) == shot_ids

        # 放行一支：进入生成，剩下的仍停在闸门
        one = next(iter(shot_ids))
        after = graph.invoke(
            Command(resume={triggers[one].id: {"decision": "generate"}}),
            config=config,
            version="v2",
        )
        remaining = _video_trigger_interrupts(after)
        assert one not in remaining
        assert len(remaining) == len(shot_ids) - 1
    finally:
        if project_id is not None:
            with SessionLocal() as session, session.begin():
                delete_project_tree(session, project_id)


def test_auto_trigger_skips_gate(env, monkeypatch):
    monkeypatch.setenv("VIDEO_TRIGGER", "auto")
    get_settings.cache_clear()
    assert get_settings().video_trigger == "auto"
    project_id = None
    try:
        graph, project_id, run_id, thread_id = _run_project(env, monkeypatch)
        config = {"configurable": {"thread_id": thread_id}}
        third = _run_through_content(graph, config, project_id, run_id)
        reviewed = _approve_content(graph, config, third)
        # auto 直接跑到镜头审，不停视频闸门
        assert set(_kinds(reviewed)) == {"shot_review"}
    finally:
        if project_id is not None:
            with SessionLocal() as session, session.begin():
                delete_project_tree(session, project_id)