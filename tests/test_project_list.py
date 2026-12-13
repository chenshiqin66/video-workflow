"""说过话的需求对话要挂在项目上，没答完的提问也要能从列表回到原样。"""

import uuid
from pathlib import Path

from fastapi.testclient import TestClient

from ai_video.api.main import create_app
from ai_video.config import get_settings
from ai_video.db import SessionLocal
from ai_video.domain.enums import (
    ArtifactStatus,
    ArtifactType,
    GenerationJobStatus,
    MediaType,
    ReviewDecisionType,
    WorkflowRunStatus,
)
from ai_video.domain.models import (
    Artifact,
    Asset,
    GenerationJob,
    IntakeSession,
    Project,
    ReferenceSlot,
    ReviewDecision,
    Shot,
    WorkflowEvent,
    WorkflowRun,
)

TOPIC = "列表回归专用题材"
THEME = "您想通过这个视频表达什么主题/思想/观点？"


def _advance(state, text):
    from ai_video.agents.intake import _pack

    messages = list(state["messages"])
    collected = dict(state["collected"])
    messages.append({"role": "user", "content": text})
    if not collected.get("topic"):
        collected["topic"] = TOPIC
        ask = {
            "field": "objective",
            "question": THEME,
            "options": [
                {"id": "a", "label": "韩愈被贬之后仍办学"},
                {"id": "b", "label": "潮州因韩愈而改变"},
            ],
        }
        messages.append({"role": "assistant", "content": THEME})
        return _pack(messages, collected, ask, "awaiting_choice")
    collected["objective"] = text
    ask = {
        "field": "audience",
        "question": "这支片子给谁看？",
        "options": [
            {"id": "a", "label": "想用几分钟了解韩愈的成年人"},
            {"id": "b", "label": "对韩愈几乎没有背景的人"},
        ],
    }
    messages.append({"role": "assistant", "content": ask["question"]})
    return _pack(messages, collected, ask, "awaiting_choice")


def _drop(intake_id: str, project_ids: list[str]) -> None:
    with SessionLocal() as session:
        row = session.get(IntakeSession, uuid.UUID(intake_id))
        if row is not None:
            if row.project_id is not None:
                project_ids.append(str(row.project_id))
            session.delete(row)
            session.flush()
        for project_id in dict.fromkeys(project_ids):
            project = session.get(Project, uuid.UUID(project_id))
            if project is not None:
                session.delete(project)
        session.commit()


def test_spoken_intake_stays_on_the_project_with_the_unanswered_question(monkeypatch):
    monkeypatch.setattr("ai_video.api.intake_routes._advance", _advance)
    app = create_app()
    project_ids: list[str] = []
    intake_id = ""
    try:
        with TestClient(app) as client:
            created = client.post("/api/v1/intakes")
            assert created.status_code == 201
            intake_id = created.json()["id"]
            assert created.json()["project_id"] is None
            before = client.get("/api/v1/projects")
            assert before.status_code == 200
            assert all(item["intake_id"] != intake_id for item in before.json())

            first = client.post(
                f"/api/v1/intakes/{intake_id}/messages",
                json={"text": "我想做一个韩愈的视频"},
            )
            assert first.status_code == 200
            body = first.json()
            assert body["project_id"]
            assert body["ask"]["question"] == THEME
            assert body["ask"]["options"]
            project_ids.append(body["project_id"])

            saved = client.get(f"/api/v1/intakes/{intake_id}")
            assert saved.status_code == 200
            assert saved.json()["messages"] == body["messages"]
            assert saved.json()["ask"] == body["ask"]
            assert saved.json()["project_id"] == body["project_id"]

            cards = client.get("/api/v1/projects").json()
            card = next(item for item in cards if item["intake_id"] == intake_id)
            assert card["id"] == body["project_id"]
            assert card["title"] == TOPIC
            assert card["pending"] is True
            assert card["pending_question"] == THEME
            assert card["duration_seconds"] is None

            second = client.post(
                f"/api/v1/intakes/{intake_id}/messages",
                json={"text": "韩愈被贬之后仍办学"},
            )
            assert second.status_code == 200
            followed = second.json()
            assert followed["project_id"] == body["project_id"]
            assert followed["ask"]["field"] == "audience"
            assert len(followed["messages"]) > len(body["messages"])
            assert followed["messages"][0]["content"] == body["messages"][0]["content"]

            with SessionLocal() as session:
                row = session.get(IntakeSession, uuid.UUID(intake_id))
                assert row is not None
                row.project_id = None
                session.commit()
            repaired = client.get("/api/v1/projects").json()
            again = next(item for item in repaired if item["intake_id"] == intake_id)
            assert again["pending"] is True
            project_ids.append(again["id"])
            restored = client.get(f"/api/v1/intakes/{intake_id}").json()
            assert restored["ask"]["question"] == "这支片子给谁看？"
            assert restored["messages"] == followed["messages"]
    finally:
        if intake_id:
            _drop(intake_id, project_ids)


def test_deleting_a_project_removes_the_conversation_and_does_not_come_back(monkeypatch):
    monkeypatch.setattr("ai_video.api.intake_routes._advance", _advance)
    app = create_app()
    project_ids: list[str] = []
    intake_id = ""
    folder: Path | None = None
    try:
        with TestClient(app) as client:
            created = client.post("/api/v1/intakes")
            intake_id = created.json()["id"]
            first = client.post(
                f"/api/v1/intakes/{intake_id}/messages",
                json={"text": "我想做一个韩愈的视频"},
            )
            assert first.status_code == 200
            project_id = first.json()["project_id"]
            project_ids.append(project_id)
            folder = Path(get_settings().storage_root) / project_id
            folder.mkdir(parents=True, exist_ok=True)
            note = folder / "note.txt"
            note.write_text("x", encoding="utf-8")
            _attach_children(uuid.UUID(project_id), str(note))

            missing = client.delete(f"/api/v1/projects/{uuid.uuid4()}")
            assert missing.status_code == 404

            removed = client.delete(f"/api/v1/projects/{project_id}")
            assert removed.status_code == 204
            assert client.get(f"/api/v1/intakes/{intake_id}").status_code == 404
            assert client.get(f"/api/v1/projects/{project_id}").status_code == 404
            listed = client.get("/api/v1/projects").json()
            assert all(item["id"] != project_id for item in listed)
            again = client.get("/api/v1/projects").json()
            assert all(item["intake_id"] != intake_id for item in again)
            assert not folder.exists()
            assert _child_count(uuid.UUID(project_id)) == 0
            intake_id = ""
    finally:
        if intake_id:
            _drop(intake_id, project_ids)
        if folder is not None and folder.exists():
            for path in folder.glob("*"):
                path.unlink(missing_ok=True)
            folder.rmdir()


def test_trash_hides_a_project_until_restore_and_permanent_delete_removes_it(monkeypatch):
    monkeypatch.setattr("ai_video.api.intake_routes._advance", _advance)
    app = create_app()
    project_ids: list[str] = []
    intake_id = ""
    try:
        with TestClient(app) as client:
            created = client.post("/api/v1/intakes")
            intake_id = created.json()["id"]
            first = client.post(
                f"/api/v1/intakes/{intake_id}/messages",
                json={"text": "我想做一个韩愈的视频"},
            )
            project_id = first.json()["project_id"]
            project_ids.append(project_id)

            assert client.post(f"/api/v1/projects/{uuid.uuid4()}/trash").status_code == 404
            assert client.post(f"/api/v1/projects/{project_id}/trash").status_code == 204
            listed = client.get("/api/v1/projects").json()
            assert all(item["id"] != project_id for item in listed)
            bin_items = client.get("/api/v1/projects?trashed=true").json()
            assert any(item["id"] == project_id for item in bin_items)

            again = client.post(
                f"/api/v1/intakes/{intake_id}/messages",
                json={"text": "韩愈被贬之后仍办学"},
            )
            assert again.status_code == 200
            assert all(
                item["id"] != project_id for item in client.get("/api/v1/projects").json()
            )
            assert any(
                item["id"] == project_id
                for item in client.get("/api/v1/projects?trashed=true").json()
            )

            assert client.post(f"/api/v1/projects/{project_id}/restore").status_code == 204
            assert any(item["id"] == project_id for item in client.get("/api/v1/projects").json())
            assert all(
                item["id"] != project_id
                for item in client.get("/api/v1/projects?trashed=true").json()
            )

            assert client.post(f"/api/v1/projects/{project_id}/trash").status_code == 204
            assert client.delete(f"/api/v1/projects/{project_id}").status_code == 204
            assert client.get(f"/api/v1/intakes/{intake_id}").status_code == 404
            assert all(item["id"] != project_id for item in client.get("/api/v1/projects").json())
            assert all(
                item["id"] != project_id
                for item in client.get("/api/v1/projects?trashed=true").json()
            )
            intake_id = ""
    finally:
        if intake_id:
            _drop(intake_id, project_ids)


def _attach_children(project_id: uuid.UUID, storage_uri: str) -> None:
    with SessionLocal() as session:
        run = WorkflowRun(
            id=uuid.uuid4(),
            project_id=project_id,
            thread_id=str(uuid.uuid4()),
            status=WorkflowRunStatus.AWAITING_REVIEW,
            current_stage="await_research_review",
        )
        session.add(run)
        session.flush()
        job = GenerationJob(
            id=uuid.uuid4(),
            project_id=project_id,
            workflow_run_id=run.id,
            job_type="research",
            status=GenerationJobStatus.SUCCEEDED,
            idempotency_key=str(uuid.uuid4()),
        )
        shot = Shot(id=uuid.uuid4(), project_id=project_id, shot_number=1, sort_order=1)
        session.add_all(
            [
                job,
                shot,
                Artifact(
                    id=uuid.uuid4(),
                    project_id=project_id,
                    artifact_type=ArtifactType.RESEARCH,
                    title="资料",
                    version_number=1,
                    status=ArtifactStatus.DRAFT,
                    content_json={"sources": []},
                    schema_version="1",
                ),
                WorkflowEvent(
                    id=uuid.uuid4(),
                    project_id=project_id,
                    workflow_run_id=run.id,
                    event_type="research_ready",
                    payload_json={},
                ),
                ReviewDecision(
                    id=uuid.uuid4(),
                    project_id=project_id,
                    workflow_run_id=run.id,
                    target_type="research",
                    target_id=uuid.uuid4(),
                    decision=ReviewDecisionType.APPROVE,
                ),
            ]
        )
        session.flush()
        session.add(Asset(
            id=uuid.uuid4(),
            project_id=project_id,
            media_type=MediaType.IMAGE,
            storage_uri=storage_uri,
            created_by_job_id=job.id,
        ))
        session.add(
            ReferenceSlot(
                id=uuid.uuid4(),
                project_id=project_id,
                shot_id=shot.id,
                slot_type="first_frame",
            )
        )
        session.commit()


def _child_count(project_id: uuid.UUID) -> int:
    with SessionLocal() as session:
        total = 0
        for model in (
            IntakeSession,
            WorkflowRun,
            WorkflowEvent,
            Artifact,
            GenerationJob,
            Asset,
            Shot,
            ReferenceSlot,
            ReviewDecision,
            Project,
        ):
            column = model.id if model is Project else model.project_id
            total += len(session.scalars(select_ids(model, column, project_id)).all())
        return total


def select_ids(model, column, project_id: uuid.UUID):
    from sqlalchemy import select

    return select(model.id).where(column == project_id)
