"""统一内容链后：主图三个停靠点 + 自动物化扇出。

research → await_research_review → voiceover → await_script_review
→ storyboard → await_content_review → materialize_all_shots → 扇出。
"""

import uuid

import pytest
from langgraph.checkpoint.memory import InMemorySaver
from langgraph.types import Command
from sqlalchemy import select

from ai_video.config import get_settings
from ai_video.db import SessionLocal, init_db
from ai_video.domain.enums import ArtifactType
from ai_video.domain.models import Artifact, Shot
from ai_video.domain.services import create_project, delete_project_tree, start_run
from ai_video.workflow.graph import build_graph

import tests.test_workflow_unit as unit


TWO_SEGMENTS = [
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
def env(monkeypatch, tmp_path):
    monkeypatch.setenv("MEDIA_MODE", "mock")
    monkeypatch.setenv("IMAGE_PROVIDER", "stub")
    monkeypatch.setenv("VIDEO_PROVIDER", "stub")
    monkeypatch.setenv("AUDIO_MODE", "mock")
    monkeypatch.setenv("COMPOSE_MODE", "mock")
    monkeypatch.setenv("VIDEO_TRIGGER", "manual")
    get_settings.cache_clear()
    unit._patch_storyboard(monkeypatch, TWO_SEGMENTS)
    yield str(tmp_path)
    get_settings.cache_clear()


def _kinds(result):
    return [i.value.get("kind") for i in result.interrupts]


def _selected_sources():
    return [
        {"index": 1, "title": "资料一", "snippet": "摘要一", "url": "https://a.example/1"},
        {"index": 2, "title": "资料二", "snippet": "摘要二", "url": "https://b.example/2"},
    ]


def test_three_gates_then_fanout(env):
    project_id = None
    try:
        init_db()
        with SessionLocal() as session, session.begin():
            project = create_project(
                session, title="chain", source_prompt=f"三段链-{uuid.uuid4()}"
            )
            session.flush()
            run = start_run(session, project.id)
            project_id, run_id, thread_id = project.id, run.id, run.thread_id

        graph = build_graph(
            InMemorySaver(), session_factory=SessionLocal, storage_root=env
        )
        config = {"configurable": {"thread_id": thread_id}}

        # 1) 跑到资料检索停靠点
        first = graph.invoke(
            {"project_id": str(project_id), "workflow_run_id": str(run_id)},
            config=config,
            version="v2",
        )
        assert _kinds(first) == ["research_review"]
        with SessionLocal() as session:
            assert session.scalar(
                select(Artifact).where(
                    Artifact.project_id == project_id,
                    Artifact.artifact_type == ArtifactType.RESEARCH,
                )
            ) is not None

        # 2) 勾选资料 → 口播稿停靠点
        second = graph.invoke(
            Command(
                resume={
                    first.interrupts[0].id: {"selected_sources": _selected_sources()}
                }
            ),
            config=config,
            version="v2",
        )
        assert _kinds(second) == ["script_review"]
        with SessionLocal() as session:
            script = session.scalar(
                select(Artifact).where(
                    Artifact.project_id == project_id,
                    Artifact.artifact_type == ArtifactType.SCRIPT,
                    Artifact.status != "superseded",
                )
            )
            assert script is not None
            assert script.content_json.get("kind") == "voiceover"
            assert len(script.content_json.get("segments") or []) >= 1

        # 3) 确认口播稿 → 分镜待审停靠点
        third = graph.invoke(
            Command(resume={second.interrupts[0].id: {"decision": "approve"}}),
            config=config,
            version="v2",
        )
        assert _kinds(third) == ["content_review"]
        with SessionLocal() as session:
            board = session.scalar(
                select(Artifact).where(
                    Artifact.project_id == project_id,
                    Artifact.artifact_type == ArtifactType.STORYBOARD,
                    Artifact.status != "superseded",
                )
            )
            assert board is not None
            assert len(board.content_json.get("shots") or []) >= 1

        # 4) 确认分镜 → 自动物化 + 扇出，停在视频闸门
        fourth = graph.invoke(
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
        with SessionLocal() as session:
            shots = list(
                session.scalars(select(Shot).where(Shot.project_id == project_id))
            )
            assert len(shots) >= 1
        # 视频闸门 manual：每镜各停一个 video_trigger
        kinds4 = _kinds(fourth)
        assert kinds4 and set(kinds4) == {"video_trigger"}
        assert len(kinds4) == len(shots)
    finally:
        if project_id is not None:
            with SessionLocal() as session, session.begin():
                delete_project_tree(session, project_id)


def test_research_gate_rejects_empty_selection(env):
    project_id = None
    try:
        init_db()
        with SessionLocal() as session, session.begin():
            project = create_project(
                session, title="chain2", source_prompt=f"空勾选-{uuid.uuid4()}"
            )
            session.flush()
            run = start_run(session, project.id)
            project_id, run_id, thread_id = project.id, run.id, run.thread_id

        graph = build_graph(
            InMemorySaver(), session_factory=SessionLocal, storage_root=env
        )
        config = {"configurable": {"thread_id": thread_id}}
        first = graph.invoke(
            {"project_id": str(project_id), "workflow_run_id": str(run_id)},
            config=config,
            version="v2",
        )
        assert _kinds(first) == ["research_review"]
        with pytest.raises(Exception):
            graph.invoke(
                Command(resume={first.interrupts[0].id: {"selected_sources": []}}),
                config=config,
                version="v2",
            )
    finally:
        if project_id is not None:
            with SessionLocal() as session, session.begin():
                delete_project_tree(session, project_id)