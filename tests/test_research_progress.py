"""检索进度要能被页面读到；心跳断了的运行必须能重开。"""

import uuid
from datetime import datetime, timedelta, timezone
from types import SimpleNamespace

from fastapi.testclient import TestClient

from ai_video.agents import web_research
from ai_video.api.main import create_app
from ai_video.db import SessionLocal, get_engine
from ai_video.domain.enums import ProjectStatus, WorkflowRunStatus
from ai_video.domain.models import WorkflowRun
from ai_video.domain.services import create_project, delete_project_tree


def test_search_announces_the_keyword_and_how_many_came_back(monkeypatch):
    notes = []
    monkeypatch.setattr(
        web_research,
        "publish_research_note",
        lambda text, preview=None: notes.append(text),
    )
    monkeypatch.setattr(web_research, "_plan_queries", lambda *_args, **_kwargs: ["刘禹锡 贬谪"])
    monkeypatch.setattr(
        web_research,
        "get_settings",
        lambda: SimpleNamespace(
            qwen_api_key="test-key",
            qwen_base_url="https://example.invalid/v1",
            text_model="test-model",
        ),
    )
    monkeypatch.setattr(
        web_research,
        "_post",
        lambda *_args, **_kwargs: {
            "output_text": "- 刘禹锡在朗州 || 被贬之后仍写诗",
            "output": [
                {
                    "type": "web_search_call",
                    "action": {"sources": [{"url": "https://example.com/liuyuxi"}]},
                }
            ],
        },
    )

    web_research.research_topic(source_prompt="做一条刘禹锡的短视频")

    assert notes == [
        "开始联网搜索",
        "开始联网搜索，关键字：刘禹锡 贬谪",
        "搜索结果1条已返回",
    ]


class _QuietThread:
    def __init__(self, target=None, args=(), kwargs=None, daemon=None):
        self.args = args

    def start(self):
        return None


def _drop(project_id: uuid.UUID) -> None:
    with SessionLocal() as session, session.begin():
        delete_project_tree(session, project_id)


def test_stale_research_run_can_be_started_again(monkeypatch):
    monkeypatch.setattr("ai_video.api.routes.threading.Thread", _QuietThread)
    get_engine()
    app = create_app()
    project_id = uuid.uuid4()
    try:
        with TestClient(app) as client:
            with SessionLocal() as session, session.begin():
                project = create_project(session, "检索中断回归", "主题：刘禹锡")
                project.status = ProjectStatus.RUNNING
                project_id = project.id
                session.add(
                    WorkflowRun(
                        id=uuid.uuid4(),
                        project_id=project.id,
                        thread_id=str(uuid.uuid4()),
                        status=WorkflowRunStatus.RUNNING,
                        current_stage="research",
                        started_at=datetime.now(timezone.utc) - timedelta(minutes=5),
                        heartbeat_at=datetime.now(timezone.utc) - timedelta(minutes=5),
                    )
                )
            started = client.post(f"/api/v1/projects/{project_id}/research")
            assert started.status_code == 202
            assert started.json()["status"] == "started"
            progress = client.get(f"/api/v1/projects/{project_id}/progress").json()
            failed = [
                item for item in progress["events"] if item["event_type"] == "run_failed"
            ]
            assert failed[-1]["payload_json"]["error"] == "检索进程已中断"
            assert progress["workflow_run"]["status"] == "running"
    finally:
        _drop(project_id)


def test_live_heartbeat_does_not_open_a_second_run(monkeypatch):
    monkeypatch.setattr("ai_video.api.routes.threading.Thread", _QuietThread)
    get_engine()
    app = create_app()
    project_id = uuid.uuid4()
    try:
        with TestClient(app) as client:
            with SessionLocal() as session, session.begin():
                project = create_project(session, "检索进行中回归", "主题：刘禹锡")
                project.status = ProjectStatus.RUNNING
                project_id = project.id
                session.add(
                    WorkflowRun(
                        id=uuid.uuid4(),
                        project_id=project.id,
                        thread_id=str(uuid.uuid4()),
                        status=WorkflowRunStatus.RUNNING,
                        current_stage="research",
                        heartbeat_at=datetime.now(timezone.utc),
                    )
                )
            started = client.post(f"/api/v1/projects/{project_id}/research")
            assert started.status_code == 202
            assert started.json()["status"] == "running"
            progress = client.get(f"/api/v1/projects/{project_id}/progress").json()
            assert progress["workflow_run"]["current_stage"] == "research"
    finally:
        _drop(project_id)
