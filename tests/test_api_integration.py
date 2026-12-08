import uuid
from unittest.mock import patch

from fastapi.testclient import TestClient
from sqlalchemy import func, select

from ai_video.api.main import create_app
from ai_video.db import SessionLocal
from ai_video.domain.models import ReviewDecision


def _create_project(client: TestClient, label: str = "Demo") -> dict:
    response = client.post(
        "/api/v1/projects",
        json={
            "title": f"{label}-{uuid.uuid4()}",
            "source_prompt": "一只猫的旅行",
        },
    )
    assert response.status_code == 201
    return response.json()


def test_create_project():
    app = create_app()
    with TestClient(app) as client:
        body = _create_project(client)
        assert "id" in body
        get_response = client.get(f"/api/v1/projects/{body['id']}")
        assert get_response.status_code == 200


def test_happy_path_review_and_complete():
    app = create_app()
    with TestClient(app) as client:
        project = _create_project(client, "Happy")
        project_id = project["id"]

        run = client.post(f"/api/v1/projects/{project_id}/runs")
        assert run.status_code == 201

        progress = client.get(f"/api/v1/projects/{project_id}/progress")
        assert progress.status_code == 200
        assert progress.json()["status"] == "awaiting_review"

        review = client.post(
            f"/api/v1/projects/{project_id}/reviews",
            json={"decision": "approve", "comment": None},
        )
        assert review.status_code == 200

        completed = client.get(f"/api/v1/projects/{project_id}/progress")
        assert completed.status_code == 200
        completed_body = completed.json()
        assert completed_body["status"] == "ready_for_compose"
        assert len(completed_body["generation_jobs"]) == 1
        assert completed_body["generation_jobs"][0]["status"] == "succeeded"

        artifacts = client.get(f"/api/v1/projects/{project_id}/artifacts")
        assert artifacts.status_code == 200
        assert len(artifacts.json()) >= 2

        events_response = client.get(f"/api/v1/projects/{project_id}/events")
        assert events_response.status_code == 200
        events = events_response.json()
        assert isinstance(events, list)
        assert events
        assert all(
            set(event) == {
                "id",
                "project_id",
                "workflow_run_id",
                "event_type",
                "payload_json",
                "created_at",
            }
            for event in events
        )
        assert all(event["project_id"] == project_id for event in events)
        assert all(event["workflow_run_id"] == run.json()["id"] for event in events)
        assert {"run_started", "content_approved", "completed"} <= {
            event["event_type"] for event in events
        }


def test_duplicate_run_returns_409():
    app = create_app()
    with TestClient(app) as client:
        project = _create_project(client, "Conflict")

        first = client.post(f"/api/v1/projects/{project['id']}/runs")
        duplicate = client.post(f"/api/v1/projects/{project['id']}/runs")

        assert first.status_code == 201
        assert duplicate.status_code == 409
        assert (
            duplicate.json()["detail"]["workflow_run_id"]
            == first.json()["id"]
        )
        progress = client.get(
            f"/api/v1/projects/{project['id']}/progress"
        )
        assert progress.json()["status"] == "awaiting_review"


def test_run_graph_failure_marks_failed_and_allows_new_run():
    app = create_app()
    with TestClient(app) as client:
        project = _create_project(client, "RunFailure")
        project_id = project["id"]

        with patch.object(
            app.state.graph,
            "invoke",
            side_effect=RuntimeError("模拟启动失败"),
        ):
            failed = client.post(f"/api/v1/projects/{project_id}/runs")

        assert failed.status_code == 500
        assert failed.json()["detail"]["error"] == "模拟启动失败"

        progress = client.get(
            f"/api/v1/projects/{project_id}/progress"
        ).json()
        failed_run_id = progress["workflow_run"]["id"]
        assert progress["status"] == "failed"
        assert progress["workflow_run"]["status"] == "failed"
        assert progress["workflow_run"]["last_error"] == "模拟启动失败"
        assert any(
            event["event_type"] == "run_failed"
            and event["payload_json"]["operation"] == "start"
            for event in progress["events"]
        )

        retry = client.post(f"/api/v1/projects/{project_id}/runs")
        assert retry.status_code == 201
        assert retry.json()["id"] != failed_run_id
        assert retry.json()["status"] == "awaiting_review"


def test_review_resume_failure_marks_failed_without_recording_decision():
    app = create_app()
    with TestClient(app) as client:
        project = _create_project(client, "ReviewFailure")
        project_id = project["id"]
        started = client.post(f"/api/v1/projects/{project_id}/runs")
        assert started.status_code == 201
        run_id = started.json()["id"]

        with patch.object(
            app.state.graph,
            "invoke",
            side_effect=RuntimeError("模拟恢复失败"),
        ):
            failed = client.post(
                f"/api/v1/projects/{project_id}/reviews",
                json={"decision": "approve", "comment": None},
            )

        assert failed.status_code == 500
        progress = client.get(
            f"/api/v1/projects/{project_id}/progress"
        ).json()
        assert progress["status"] == "failed"
        assert progress["workflow_run"]["last_error"] == "模拟恢复失败"

        with SessionLocal() as session:
            review_count = session.scalar(
                select(func.count())
                .select_from(ReviewDecision)
                .where(ReviewDecision.workflow_run_id == uuid.UUID(run_id))
            )
        assert review_count == 0

        retry = client.post(f"/api/v1/projects/{project_id}/runs")
        assert retry.status_code == 201
        assert retry.json()["id"] != run_id


def test_reject_then_approve_via_api():
    app = create_app()
    with TestClient(app) as client:
        project = _create_project(client, "Reject")
        project_id = project["id"]
        assert client.post(f"/api/v1/projects/{project_id}/runs").status_code == 201

        rejected = client.post(
            f"/api/v1/projects/{project_id}/reviews",
            json={
                "decision": "reject",
                "comment": "重写结尾",
                "redo_from": "story",
            },
        )
        assert rejected.status_code == 200

        after_reject = client.get(
            f"/api/v1/projects/{project_id}/progress"
        ).json()
        assert after_reject["status"] == "awaiting_review"
        content_bundles = [
            artifact
            for artifact in after_reject["artifacts"]
            if artifact["artifact_type"] == "content_bundle"
        ]
        assert len(content_bundles) == 2
        assert content_bundles[0]["status"] == "superseded"
        assert content_bundles[1]["status"] == "pending_review"
        assert content_bundles[1]["content_json"]["revision_note"] == "重写结尾"

        approved = client.post(
            f"/api/v1/projects/{project_id}/reviews",
            json={"decision": "approve", "comment": None},
        )
        assert approved.status_code == 200

        completed = client.get(
            f"/api/v1/projects/{project_id}/progress"
        ).json()
        assert completed["status"] == "ready_for_compose"
        assert len(completed["generation_jobs"]) == 1


def test_restart_resume_with_new_app_instance():
    first_app = create_app()
    with TestClient(first_app) as first_client:
        project = _create_project(first_client, "Restart")
        project_id = project["id"]
        run = first_client.post(f"/api/v1/projects/{project_id}/runs")
        assert run.status_code == 201
        assert (
            first_client.get(f"/api/v1/projects/{project_id}/progress")
            .json()["status"]
            == "awaiting_review"
        )

    second_app = create_app()
    with TestClient(second_app) as second_client:
        review = second_client.post(
            f"/api/v1/projects/{project_id}/reviews",
            json={"decision": "approve", "comment": None},
        )
        assert review.status_code == 200

        completed = second_client.get(
            f"/api/v1/projects/{project_id}/progress"
        ).json()
        assert completed["status"] == "ready_for_compose"
        assert len(completed["generation_jobs"]) == 1
