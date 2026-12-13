"""资料检索勾选后生成口播稿。"""

import uuid
from types import SimpleNamespace

from fastapi.testclient import TestClient

from ai_video.api.main import create_app
from ai_video.db import SessionLocal, get_engine
from ai_video.domain.enums import (
    ArtifactStatus,
    ArtifactType,
    ProjectStatus,
    WorkflowRunStatus,
)
from ai_video.domain.models import WorkflowRun
from ai_video.domain.services import (
    create_artifact,
    create_project,
    delete_project_tree,
    set_run_stage,
)
from ai_video.workflow import script_run


class _QuietThread:
    def __init__(self, target=None, args=(), kwargs=None, daemon=None, name=None):
        self.target = target
        self.args = args
        self.kwargs = kwargs or {}
        self.name = name

    def start(self):
        if self.name in {"script-heartbeat", "research-heartbeat"}:
            return
        if self.target:
            self.target(*self.args, **self.kwargs)


def _drop(project_id: uuid.UUID) -> None:
    with SessionLocal() as session, session.begin():
        delete_project_tree(session, project_id)


def test_submit_rejects_empty_selection(monkeypatch):
    monkeypatch.setattr("ai_video.api.routes.threading.Thread", _QuietThread)
    get_engine()
    app = create_app()
    project_id = uuid.uuid4()
    try:
        with TestClient(app) as client:
            with SessionLocal() as session, session.begin():
                project = create_project(session, "口播提交空选", "主题：测试")
                project_id = project.id
                project.status = ProjectStatus.AWAITING_REVIEW
                run = WorkflowRun(
                    id=uuid.uuid4(),
                    project_id=project.id,
                    thread_id=str(uuid.uuid4()),
                    status=WorkflowRunStatus.AWAITING_REVIEW,
                    current_stage="await_research_review",
                )
                session.add(run)
                create_artifact(
                    session,
                    project_id=project.id,
                    artifact_type=ArtifactType.RESEARCH,
                    title="内容调研",
                    content_json={
                        "schema_version": "1",
                        "source_prompt": "主题：测试",
                        "key_points": [],
                        "sources": [{"title": "A", "url": "https://example.com", "snippet": "s"}],
                        "facts": [],
                        "inferences": [],
                    },
                    schema_version="1",
                    status=ArtifactStatus.DRAFT,
                )
            response = client.post(
                f"/api/v1/projects/{project_id}/script",
                json={"selected_sources": []},
            )
            assert response.status_code == 400
            assert "勾选" in response.json()["detail"]
    finally:
        _drop(project_id)


def test_submit_stores_selection_and_creates_script(monkeypatch):
    monkeypatch.setattr("ai_video.api.routes.threading.Thread", _QuietThread)

    def fake_voiceover(*, source_prompt, selected_sources, revision_note=None):
        assert len(selected_sources) == 2
        assert selected_sources[0]["index"] == 1
        assert selected_sources[1]["index"] == 3
        return {
            "schema_version": "1",
            "source_prompt": source_prompt,
            "revision_note": revision_note,
            "kind": "voiceover",
            "selected_count": 2,
            "segments": [
                {
                    "index": 1,
                    "duration_seconds": 8,
                    "text": "第一段旁白内容足够长。",
                    "cite_index": 1,
                    "cite_title": "资料甲",
                },
                {
                    "index": 2,
                    "duration_seconds": 10,
                    "text": "第二段旁白内容足够长。",
                    "cite_index": 3,
                    "cite_title": "资料丙",
                },
            ],
            "scenes": [],
        }

    monkeypatch.setattr(script_run, "generate_voiceover", fake_voiceover)
    get_engine()
    app = create_app()
    project_id = uuid.uuid4()
    try:
        with TestClient(app) as client:
            with SessionLocal() as session, session.begin():
                project = create_project(session, "口播提交成功", "主题：刘禹锡\n时长：60秒")
                project_id = project.id
                project.status = ProjectStatus.AWAITING_REVIEW
                run = WorkflowRun(
                    id=uuid.uuid4(),
                    project_id=project.id,
                    thread_id=str(uuid.uuid4()),
                    status=WorkflowRunStatus.AWAITING_REVIEW,
                    current_stage="await_research_review",
                )
                session.add(run)
                create_artifact(
                    session,
                    project_id=project.id,
                    artifact_type=ArtifactType.RESEARCH,
                    title="内容调研",
                    content_json={
                        "schema_version": "1",
                        "source_prompt": project.source_prompt,
                        "key_points": [],
                        "sources": [
                            {"title": "甲", "url": "https://a.example", "snippet": "甲文"},
                            {"title": "乙", "url": "https://b.example", "snippet": "乙文"},
                            {"title": "丙", "url": "https://c.example", "snippet": "丙文"},
                        ],
                        "facts": [],
                        "inferences": [],
                    },
                    schema_version="1",
                    status=ArtifactStatus.DRAFT,
                )
            payload = {
                "selected_sources": [
                    {"index": 1, "title": "甲", "snippet": "甲文", "url": "https://a.example"},
                    {"index": 3, "title": "丙", "snippet": "丙文", "url": "https://c.example"},
                ]
            }
            response = client.post(f"/api/v1/projects/{project_id}/script", json=payload)
            assert response.status_code == 202, response.text
            body = response.json()
            assert body["selected_count"] == 2
            assert body["status"] in {"started", "regenerating"}

            progress = client.get(f"/api/v1/projects/{project_id}/progress")
            assert progress.status_code == 200
            data = progress.json()
            assert data["workflow_run"]["current_stage"] == "await_script_review"
            assert data["workflow_run"]["status"] == "awaiting_review"
            scripts = [a for a in data["artifacts"] if a["artifact_type"] == "script" and a["status"] != "superseded"]
            assert len(scripts) == 1
            content = scripts[0]["content_json"]
            assert content["selected_count"] == 2
            assert len(content["segments"]) == 2
            assert content["segments"][0]["cite_index"] == 1
            assert content["segments"][1]["cite_index"] == 3
            research = [a for a in data["artifacts"] if a["artifact_type"] == "research"][-1]
            assert len(research["content_json"]["selected_sources"]) == 2
            notes = [e for e in data["events"] if e["event_type"] == "script_note"]
            assert any("已采用 2 条资料" in (e["payload_json"] or {}).get("text", "") for e in notes)
            segs = [e for e in data["events"] if e["event_type"] == "script_segment"]
            assert len(segs) == 2
    finally:
        _drop(project_id)
