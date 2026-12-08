import uuid
from unittest.mock import patch

from fastapi.testclient import TestClient
from sqlalchemy import func, select

from ai_video.api.main import create_app
from ai_video.db import SessionLocal
from ai_video.domain.models import GenerationJob, ReviewDecision


CONTENT_TYPES = {
    "creative_brief",
    "research",
    "story_outline",
    "script",
    "dialogue",
    "storyboard",
}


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


def _generation_job_count() -> int:
    with SessionLocal() as session:
        return session.scalar(
            select(func.count()).select_from(GenerationJob)
        ) or 0


def _artifact_by_type(artifacts: list[dict], artifact_type: str) -> dict:
    matches = [
        artifact
        for artifact in artifacts
        if artifact["artifact_type"] == artifact_type
        and artifact["status"] != "superseded"
    ]
    assert len(matches) == 1
    return matches[0]


def test_create_project():
    app = create_app()
    with TestClient(app) as client:
        body = _create_project(client)
        assert "id" in body
        get_response = client.get(f"/api/v1/projects/{body['id']}")
        assert get_response.status_code == 200


def test_happy_path_approves_content_chain_without_generation_job():
    app = create_app()
    with TestClient(app) as client:
        project = _create_project(client, "Happy")
        project_id = project["id"]
        jobs_before = _generation_job_count()

        run = client.post(f"/api/v1/projects/{project_id}/runs")
        assert run.status_code == 201

        progress = client.get(f"/api/v1/projects/{project_id}/progress")
        assert progress.status_code == 200
        awaiting = progress.json()
        assert awaiting["status"] == "awaiting_review"
        assert awaiting["current_stage"] == "await_content_review"
        assert {item["artifact_type"] for item in awaiting["artifacts"]} == (
            CONTENT_TYPES
        )
        assert {
            item["status"] for item in awaiting["artifacts"]
        } == {"pending_review"}
        storyboard = _artifact_by_type(
            awaiting["artifacts"],
            "storyboard",
        )

        review = client.post(
            f"/api/v1/projects/{project_id}/reviews",
            json={"decision": "approve", "comment": None},
        )
        assert review.status_code == 200

        completed = client.get(f"/api/v1/projects/{project_id}/progress")
        assert completed.status_code == 200
        completed_body = completed.json()
        # 内容批准后进入媒体并停在镜头审；shot_approved 闭环留给任务 7。
        assert completed_body["status"] == "awaiting_shot_review"
        assert completed_body["current_stage"] == "await_shot_review"
        assert completed_body["workflow_run"]["status"] == "awaiting_shot_review"
        assert {
            job["job_type"] for job in completed_body["generation_jobs"]
        } >= {"image", "video"}
        assert {
            item["status"]
            for item in completed_body["artifacts"]
            if item["artifact_type"] in CONTENT_TYPES
        } == {"approved"}
        assert _generation_job_count() > jobs_before

        artifacts = client.get(f"/api/v1/projects/{project_id}/artifacts")
        assert artifacts.status_code == 200
        assert {
            item["artifact_type"] for item in artifacts.json()
        } >= CONTENT_TYPES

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
        event_types = {event["event_type"] for event in events}
        assert {
            "run_started",
            "content_ready",
            "content_review_approved",
            "content_approved",
        } <= event_types
        assert "completed" not in event_types
        assert "shot_approved" not in event_types

        with SessionLocal() as session:
            decision = session.scalar(
                select(ReviewDecision).where(
                    ReviewDecision.workflow_run_id
                    == uuid.UUID(run.json()["id"])
                )
            )
        assert decision is not None
        assert str(decision.target_id) == storyboard["id"]


def test_reject_requires_redo_from():
    app = create_app()
    with TestClient(app) as client:
        project = _create_project(client, "RejectValidation")
        project_id = project["id"]
        assert client.post(f"/api/v1/projects/{project_id}/runs").status_code == 201

        response = client.post(
            f"/api/v1/projects/{project_id}/reviews",
            json={"decision": "reject", "comment": "请重写"},
        )

        assert response.status_code == 422
        assert (
            client.get(f"/api/v1/projects/{project_id}/progress")
            .json()["status"]
            == "awaiting_review"
        )


def test_reject_redoes_story_and_downstream_then_approves():
    app = create_app()
    with TestClient(app) as client:
        project = _create_project(client, "Reject")
        project_id = project["id"]
        jobs_before = _generation_job_count()
        assert client.post(f"/api/v1/projects/{project_id}/runs").status_code == 201

        initial = client.get(
            f"/api/v1/projects/{project_id}/artifacts"
        ).json()
        initial_by_type = {
            artifact_type: _artifact_by_type(initial, artifact_type)
            for artifact_type in CONTENT_TYPES
        }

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
        assert after_reject["current_stage"] == "await_content_review"
        assert after_reject["generation_jobs"] == []

        current_by_type = {
            artifact_type: _artifact_by_type(
                after_reject["artifacts"],
                artifact_type,
            )
            for artifact_type in CONTENT_TYPES
        }
        assert current_by_type["creative_brief"]["id"] == (
            initial_by_type["creative_brief"]["id"]
        )
        assert current_by_type["research"]["id"] == (
            initial_by_type["research"]["id"]
        )
        for artifact_type in {
            "story_outline",
            "script",
            "dialogue",
            "storyboard",
        }:
            assert current_by_type[artifact_type]["id"] != (
                initial_by_type[artifact_type]["id"]
            )
            old_artifact = next(
                item
                for item in after_reject["artifacts"]
                if item["id"] == initial_by_type[artifact_type]["id"]
            )
            assert old_artifact["status"] == "superseded"
            assert current_by_type[artifact_type]["status"] == "pending_review"
            assert current_by_type[artifact_type]["content_json"][
                "revision_note"
            ] == "重写结尾"

        approved = client.post(
            f"/api/v1/projects/{project_id}/reviews",
            json={"decision": "approve", "comment": None},
        )
        assert approved.status_code == 200

        completed = client.get(
            f"/api/v1/projects/{project_id}/progress"
        ).json()
        assert completed["status"] == "awaiting_shot_review"
        assert completed["current_stage"] == "await_shot_review"
        assert {
            job["job_type"] for job in completed["generation_jobs"]
        } >= {"image", "video"}
        assert _generation_job_count() > jobs_before
        assert {
            item["status"]
            for item in completed["artifacts"]
            if item["artifact_type"] in CONTENT_TYPES
            and item["status"] != "superseded"
        } == {"approved"}
        events = completed["events"]
        assert "content_rejected" in {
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
        assert completed["status"] == "awaiting_shot_review"
        assert completed["current_stage"] == "await_shot_review"
        assert {
            job["job_type"] for job in completed["generation_jobs"]
        } >= {"image", "video"}


def _run_to_content_review(client: TestClient, label: str) -> str:
    project = _create_project(client, label)
    project_id = project["id"]
    started = client.post(f"/api/v1/projects/{project_id}/runs")
    assert started.status_code == 201
    progress = client.get(f"/api/v1/projects/{project_id}/progress").json()
    assert progress["status"] == "awaiting_review"
    assert progress["current_stage"] == "await_content_review"
    return project_id


def _approve_content(client: TestClient, project_id: str) -> None:
    review = client.post(
        f"/api/v1/projects/{project_id}/reviews",
        json={"decision": "approve", "comment": None},
    )
    assert review.status_code == 200


def test_shot_review_on_content_gate_conflicts():
    app = create_app()
    with TestClient(app) as client:
        project_id = _run_to_content_review(client, "ShotOnContent")
        response = client.post(
            f"/api/v1/projects/{project_id}/shot-reviews",
            json={"decision": "approve", "comment": None},
        )
        assert response.status_code == 409
        progress = client.get(f"/api/v1/projects/{project_id}/progress").json()
        assert progress["status"] == "awaiting_review"
        assert progress["current_stage"] == "await_content_review"

        with SessionLocal() as session:
            shot_reviews = session.scalar(
                select(func.count())
                .select_from(ReviewDecision)
                .where(
                    ReviewDecision.workflow_run_id
                    == uuid.UUID(progress["workflow_run"]["id"]),
                    ReviewDecision.target_type == "shot",
                )
            )
        assert shot_reviews == 0


def test_shot_review_validation_returns_422():
    app = create_app()
    with TestClient(app) as client:
        project_id = _run_to_content_review(client, "ShotReview422")
        missing = client.post(
            f"/api/v1/projects/{project_id}/shot-reviews",
            json={"decision": "reject", "comment": "重做"},
        )
        invalid = client.post(
            f"/api/v1/projects/{project_id}/shot-reviews",
            json={
                "decision": "reject",
                "comment": "重做",
                "redo_from": "storyboard",
            },
        )
        assert missing.status_code == 422
        assert invalid.status_code == 422
        progress = client.get(f"/api/v1/projects/{project_id}/progress").json()
        assert progress["status"] == "awaiting_review"


def test_content_review_on_shot_gate_conflicts():
    app = create_app()
    with TestClient(app) as client:
        project_id = _run_to_content_review(client, "ContentOnShot")
        _approve_content(client, project_id)
        progress = client.get(f"/api/v1/projects/{project_id}/progress").json()
        assert progress["status"] == "awaiting_shot_review"
        assert progress["current_stage"] == "await_shot_review"
        job_types = {job["job_type"] for job in progress["generation_jobs"]}
        assert {"image", "video"} <= job_types

        conflict = client.post(
            f"/api/v1/projects/{project_id}/reviews",
            json={"decision": "approve", "comment": None},
        )
        assert conflict.status_code == 409
        assert "shot-reviews" in conflict.json()["detail"]
        still = client.get(f"/api/v1/projects/{project_id}/progress").json()
        assert still["status"] == "awaiting_shot_review"
        assert still["current_stage"] == "await_shot_review"


def test_shot_asset_reads_and_shot_review_approve():
    app = create_app()
    with TestClient(app) as client:
        empty_project = _create_project(client, "EmptyShots")
        empty_shots = client.get(
            f"/api/v1/projects/{empty_project['id']}/shots"
        )
        assert empty_shots.status_code == 200
        assert empty_shots.json() == []

        missing_shot = client.get(f"/api/v1/shots/{uuid.uuid4()}")
        assert missing_shot.status_code == 404
        assert missing_shot.json()["detail"] == "镜头不存在"
        missing_slots = client.get(
            f"/api/v1/shots/{uuid.uuid4()}/reference-slots"
        )
        assert missing_slots.status_code == 404
        missing_asset = client.get(f"/api/v1/assets/{uuid.uuid4()}")
        assert missing_asset.status_code == 404
        assert missing_asset.json()["detail"] == "素材不存在"

        project_id = _run_to_content_review(client, "ShotReads")
        _approve_content(client, project_id)
        waiting = client.get(f"/api/v1/projects/{project_id}/progress").json()
        assert waiting["status"] == "awaiting_shot_review"
        assert len(waiting["shots"]) == 1
        shot_id = waiting["shots"][0]["id"]
        assert waiting["shots"][0]["status"] == "awaiting_review"

        shots = client.get(f"/api/v1/projects/{project_id}/shots")
        assert shots.status_code == 200
        assert [item["id"] for item in shots.json()] == [shot_id]

        shot = client.get(f"/api/v1/shots/{shot_id}")
        assert shot.status_code == 200
        assert shot.json()["id"] == shot_id
        assert shot.json()["project_id"] == project_id

        slots = client.get(f"/api/v1/shots/{shot_id}/reference-slots")
        assert slots.status_code == 200
        slot_body = slots.json()
        assert len(slot_body) == 1
        assert slot_body[0]["slot_type"] == "first_frame"
        assert slot_body[0]["status"] == "ready"
        image_asset_id = slot_body[0]["selected_asset_id"]
        assert image_asset_id

        image_asset = client.get(f"/api/v1/assets/{image_asset_id}")
        assert image_asset.status_code == 200
        assert image_asset.json()["media_type"] == "image"
        assert image_asset.json()["project_id"] == project_id

        approved = client.post(
            f"/api/v1/projects/{project_id}/shot-reviews",
            json={"decision": "approve", "comment": "镜头通过"},
        )
        assert approved.status_code == 200
        assert approved.json()["decision"] == "approve"
        assert approved.json()["comment"] == "镜头通过"

        completed = client.get(f"/api/v1/projects/{project_id}/progress").json()
        assert completed["status"] == "shot_approved"
        assert completed["current_stage"] == "shot_approved"
        assert completed["workflow_run"]["status"] == "shot_approved"
        job_types = {job["job_type"] for job in completed["generation_jobs"]}
        assert {"image", "video"} <= job_types
        assert completed["shots"][0]["status"] == "approved"
        video_asset_id = completed["shots"][0]["approved_video_asset_id"]
        assert video_asset_id
        video_asset = client.get(f"/api/v1/assets/{video_asset_id}")
        assert video_asset.status_code == 200
        assert video_asset.json()["media_type"] == "video"

        with SessionLocal() as session:
            decision = session.scalar(
                select(ReviewDecision).where(
                    ReviewDecision.workflow_run_id
                    == uuid.UUID(approved.json()["workflow_run_id"]),
                    ReviewDecision.target_type == "shot",
                )
            )
        assert decision is not None
        assert str(decision.target_id) == shot_id
        assert decision.decision.value == "approve"
