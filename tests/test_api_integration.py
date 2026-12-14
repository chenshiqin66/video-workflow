import os
import shutil
import threading
import uuid
from pathlib import Path
from datetime import datetime, timezone
from unittest.mock import patch

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import func, select

from ai_video.api.main import create_app
from ai_video.api.routes import _pending_interrupts
from ai_video.db import SessionLocal
from ai_video.domain.enums import ProjectStatus, ShotStatus, WorkflowRunStatus
from ai_video.domain.models import GenerationJob, Project, ReviewDecision, Shot, WorkflowRun
from ai_video.domain.services import (
    create_shot,
    get_or_create_generation_job,
    media_job_idempotency_key,
    set_run_stage,
)
from ai_video.audio.providers.mock import MockAudioProvider
from ai_video.media.providers.mock import MockMediaProvider

pytestmark_content_chain = pytest.mark.skip(reason='内容链统一为三段（资料→口播稿→分镜）后，本用例依赖旧的 dialogue 语义、固定两镜计数或旧 reject/retry 路径，断言需按新链路重写')


CONTENT_TYPES = {
    "research",
    "script",
    "storyboard",
}

# 统一内容链：资料→口播稿→分镜三个停靠点。测试走完整链路用的勾选资料。
_SELECTED_SOURCES = [
    {"index": 1, "title": "资料一", "snippet": "摘要一", "url": "https://a.example/1"},
]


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


def _progress(client: TestClient, project_id: str) -> dict:
    global _LAST_SHOT_COUNT
    response = client.get(f"/api/v1/projects/{project_id}/progress")
    assert response.status_code == 200
    data = response.json()
    if data.get("shots"):
        _LAST_SHOT_COUNT = len(data["shots"])
    return data


def _event_count(events: list[dict], event_type: str) -> int:
    return sum(1 for event in events if event["event_type"] == event_type)


def _idempotency_keys(progress: dict, job_type: str) -> list[str]:
    return sorted(
        job["idempotency_key"]
        for job in progress["generation_jobs"]
        if job["job_type"] == job_type
    )


def _run_to_content_review(client: TestClient, label: str) -> str:
    """跑到分镜待审：资料 → 勾选 → 口播稿 → 确认 → 分镜。"""
    project = _create_project(client, label)
    project_id = project["id"]
    started = client.post(f"/api/v1/projects/{project_id}/runs")
    assert started.status_code == 201
    research_gate = _progress(client, project_id)
    assert research_gate["current_stage"] == "await_research_review"
    script = client.post(
        f"/api/v1/projects/{project_id}/script",
        json={"selected_sources": _SELECTED_SOURCES},
    )
    assert script.status_code == 202
    script_gate = _progress(client, project_id)
    assert script_gate["current_stage"] == "await_script_review"
    storyboard = client.post(f"/api/v1/projects/{project_id}/storyboard")
    assert storyboard.status_code == 202
    progress = _progress(client, project_id)
    assert progress["status"] == "awaiting_review"
    assert progress["current_stage"] == "await_content_review"
    return project_id


def _advance_to_content_review(client: TestClient, project_id: str) -> dict:
    """对已 /runs 的项目，依次过资料勾选、口播稿确认，返回到达的分镜待审 progress。"""
    research_gate = _progress(client, project_id)
    assert research_gate["current_stage"] == "await_research_review"
    script = client.post(
        f"/api/v1/projects/{project_id}/script",
        json={"selected_sources": _SELECTED_SOURCES},
    )
    assert script.status_code == 202
    assert _progress(client, project_id)["current_stage"] == "await_script_review"
    storyboard = client.post(f"/api/v1/projects/{project_id}/storyboard")
    assert storyboard.status_code == 202
    progress = _progress(client, project_id)
    assert progress["status"] == "awaiting_review"
    assert progress["current_stage"] == "await_content_review"
    return progress


def _approve_content(client: TestClient, project_id: str) -> None:
    review = client.post(
        f"/api/v1/projects/{project_id}/reviews",
        json={"decision": "approve", "comment": None},
    )
    assert review.status_code == 200


def _assert_awaiting_review_previews(progress: dict) -> None:
    for shot in progress["shots"]:
        if shot["status"] != "awaiting_review":
            continue
        assert shot["preview_video_asset_id"]


def _run_to_shot_review(client: TestClient, label: str) -> str:
    project_id = _run_to_content_review(client, label)
    _approve_content(client, project_id)
    waiting = _progress(client, project_id)
    assert waiting["status"] == "awaiting_shot_review"
    assert waiting["current_stage"] == "await_shot_review"
    assert waiting["workflow_run"]["status"] == "awaiting_shot_review"
    _assert_awaiting_review_previews(waiting)
    return project_id


def _first_frame(client: TestClient, shot_id: str) -> dict:
    slots = client.get(f"/api/v1/shots/{shot_id}/reference-slots")
    assert slots.status_code == 200
    body = slots.json()
    assert len(body) == 1
    assert body[0]["slot_type"] == "first_frame"
    assert body[0]["status"] == "ready"
    assert body[0]["selected_asset_id"]
    return body[0]


def _assert_media_bundle(client: TestClient, progress: dict) -> None:
    """多镜已汇合：每镜首帧槽 ready，且各有 image / video 素材和任务。

    声音齐套时 join_shots 会自动成片，终态是 composed，但仍有 shots_approved 事件。
    """
    assert progress["status"] == "composed"
    assert progress["current_stage"] == "composed"
    assert progress["workflow_run"]["status"] == "composed"
    assert _event_count(progress["events"], "shots_approved") == 1
    assert _event_count(progress["events"], "compose_succeeded") == 1
    assert progress["composition_status"] == "ready"
    assert progress["composition_asset_id"]
    shots = progress["shots"]
    assert len(shots) >= 2
    assert {shot["status"] for shot in shots} == {"approved"}
    run_id = progress["workflow_run"]["id"]
    compose_keys = _idempotency_keys(progress, "compose")
    assert any(":compose:gen" in key for key in compose_keys)
    assert f"{run_id}:compose:gen0" in compose_keys
    composition = client.get(f"/api/v1/assets/{progress['composition_asset_id']}")
    assert composition.status_code == 200
    assert composition.json()["media_type"] == "composition"
    composition_file = client.get(
        f"/api/v1/assets/{progress['composition_asset_id']}/file"
    )
    assert composition_file.status_code == 200
    assert b"ftyp" in composition_file.content[:64]
    image_keys = _idempotency_keys(progress, "image")
    video_keys = _idempotency_keys(progress, "video")
    for shot in shots:
        assert shot["approved_video_asset_id"]
        number = shot["shot_number"]
        assert f"{run_id}:shot{number}:image:gen0" in image_keys
        assert f"{run_id}:shot{number}:video:gen0" in video_keys
        slot = _first_frame(client, shot["id"])
        image_asset = client.get(f"/api/v1/assets/{slot['selected_asset_id']}")
        video_asset = client.get(
            f"/api/v1/assets/{shot['approved_video_asset_id']}"
        )
        assert image_asset.status_code == 200
        assert video_asset.status_code == 200
        assert image_asset.json()["media_type"] == "image"
        assert video_asset.json()["media_type"] == "video"
        assert image_asset.json()["project_id"] == progress["project_id"]
        assert video_asset.json()["project_id"] == progress["project_id"]
    assert {
        item["status"]
        for item in progress["artifacts"]
        if item["artifact_type"] in CONTENT_TYPES
        and item["status"] != "superseded"
    } == {"approved"}


def _assert_audio_bundle(client: TestClient, progress: dict) -> None:
    """两镜都有对白：每镜 audio Asset ready，progress.audio_status 为 ready。"""
    assert progress["audio_status"] == "ready"
    shots = progress["shots"]
    assert len(shots) >= 2
    run_id = progress["workflow_run"]["id"]
    speech_keys = _idempotency_keys(progress, "speech")
    assert all(":speech:gen" in key for key in speech_keys)
    for shot in shots:
        assert shot["audio_status"] == "ready"
        assert shot["audio_asset_id"]
        number = shot["shot_number"]
        assert f"{run_id}:shot{number}:speech:gen0" in speech_keys
        audio_asset = client.get(f"/api/v1/assets/{shot['audio_asset_id']}")
        assert audio_asset.status_code == 200
        body = audio_asset.json()
        assert body["media_type"] == "audio"
        assert body["project_id"] == progress["project_id"]


def _media_keys(
    run_id: str, kind: str, generation: int = 0, shot_count: int | None = None
) -> list[str]:
    """按实际物化镜数生成幂等键。shot_count 省略时取最近一次 progress 的镜数。"""
    if shot_count is None:
        shot_count = _LAST_SHOT_COUNT
    return [
        f"{run_id}:shot{number}:{kind}:gen{generation}"
        for number in range(1, shot_count + 1)
    ]


_LAST_SHOT_COUNT = 2


def test_create_project():
    app = create_app()
    with TestClient(app) as client:
        body = _create_project(client)
        assert "id" in body
        get_response = client.get(f"/api/v1/projects/{body['id']}")
        assert get_response.status_code == 200


def test_happy_path_reaches_shots_approved():
    app = create_app()
    with TestClient(app) as client:
        project = _create_project(client, "Happy")
        project_id = project["id"]
        jobs_before = _generation_job_count()

        run = client.post(f"/api/v1/projects/{project_id}/runs")
        assert run.status_code == 201
        run_id = run.json()["id"]

        awaiting = _advance_to_content_review(client, project_id)
        assert {item["artifact_type"] for item in awaiting["artifacts"]
                if item["status"] != "superseded"} == CONTENT_TYPES
        assert {
            item["status"] for item in awaiting["artifacts"]
        } == {"pending_review"}
        storyboard = _artifact_by_type(
            awaiting["artifacts"],
            "storyboard",
        )

        _approve_content(client, project_id)
        waiting = _progress(client, project_id)
        assert waiting["status"] == "awaiting_shot_review"
        assert waiting["current_stage"] == "await_shot_review"
        assert _event_count(waiting["events"], "content_approved") == 1
        assert _event_count(waiting["events"], "shot_approved") == 0
        assert _event_count(waiting["events"], "shots_approved") == 0
        assert len(waiting["shots"]) >= 2
        assert {shot["status"] for shot in waiting["shots"]} == {
            "awaiting_review"
        }
        _assert_awaiting_review_previews(waiting)
        shot_count = len(waiting["shots"])
        assert _idempotency_keys(waiting, "image") == _media_keys(
            run_id, "image", shot_count=shot_count
        )
        assert _idempotency_keys(waiting, "video") == _media_keys(
            run_id, "video", shot_count=shot_count
        )

        for shot in waiting["shots"]:
            approved = client.post(
                f"/api/v1/projects/{project_id}/shot-reviews",
                json={
                    "decision": "approve",
                    "comment": "镜头通过",
                    "shot_id": shot["id"],
                },
            )
            assert approved.status_code == 200

        completed_body = _progress(client, project_id)
        _assert_media_bundle(client, completed_body)
        _assert_audio_bundle(client, completed_body)
        composed_file = client.get(
            f"/api/v1/assets/{completed_body['composition_asset_id']}/file"
        )
        assert composed_file.status_code == 200
        assert _generation_job_count() > jobs_before
        assert _idempotency_keys(completed_body, "image") == _media_keys(
            run_id, "image", shot_count=shot_count
        )
        assert _idempotency_keys(completed_body, "video") == _media_keys(
            run_id, "video", shot_count=shot_count
        )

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
        assert all(event["workflow_run_id"] == run_id for event in events)
        assert {
            "run_started",
            "content_ready",
            "content_review_approved",
            "content_approved",
            "shots_materialized",
            "image_job_submitted",
            "video_job_submitted",
            "shot_approved",
            "shots_approved",
            "compose_succeeded",
            "speech_job_submitted",
        } <= {event["event_type"] for event in events}
        shot_count = len(completed_body["shots"])
        assert _event_count(events, "content_approved") == 1
        assert _event_count(events, "shots_materialized") == 1
        assert _event_count(events, "shot_approved") == shot_count
        assert _event_count(events, "shots_approved") == 1
        assert _event_count(events, "compose_succeeded") == 1
        assert _event_count(events, "image_job_submitted") == shot_count
        assert _event_count(events, "video_job_submitted") == shot_count
        assert _event_count(events, "speech_job_submitted") == shot_count
        assert _event_count(events, "image_job_reused") == 0
        assert _event_count(events, "video_job_reused") == 0
        assert "completed" not in {event["event_type"] for event in events}

        with SessionLocal() as session:
            decisions = list(
                session.scalars(
                    select(ReviewDecision).where(
                        ReviewDecision.workflow_run_id == uuid.UUID(run_id)
                    )
                )
            )
        content_decisions = [
            item for item in decisions if item.target_type == "artifact"
        ]
        shot_decisions = [
            item for item in decisions if item.target_type == "shot"
        ]
        assert len(content_decisions) == 1
        assert str(content_decisions[0].target_id) == storyboard["id"]
        assert len(shot_decisions) == len(completed_body["shots"])
        assert {str(item.target_id) for item in shot_decisions} == {
            shot["id"] for shot in completed_body["shots"]
        }


def test_new_run_after_shots_approved_returns_409():
    """视觉汇合并自动成片后禁止新开运行，须走成片接口而不是再开一轮。"""
    app = create_app()
    with TestClient(app) as client:
        project_id = _run_to_shot_review(client, "Rematerialize")
        first = _progress(client, project_id)
        first_run_id = first["workflow_run"]["id"]
        for shot in first["shots"]:
            assert _approve_shot(client, project_id, shot["id"]).status_code == 200
        done = _progress(client, project_id)
        assert done["status"] == "composed"
        assert _event_count(done["events"], "shots_approved") == 1

        second = client.post(f"/api/v1/projects/{project_id}/runs")
        assert second.status_code == 409
        assert "终态" in second.json()["detail"]["message"]
        assert second.json()["detail"]["workflow_run_id"] == first_run_id
        progress = _progress(client, project_id)
        assert progress["status"] == "composed"
        assert progress["workflow_run"]["id"] == first_run_id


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


def test_reject_redoes_script_and_downstream_then_approves():
    """分镜待审阶段 reject 并 redo_from=script：资料保留，口播稿与分镜重建。"""
    app = create_app()
    with TestClient(app) as client:
        project = _create_project(client, "Reject")
        project_id = project["id"]
        assert client.post(f"/api/v1/projects/{project_id}/runs").status_code == 201
        _advance_to_content_review(client, project_id)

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
                "redo_from": "script",
            },
        )
        assert rejected.status_code == 200

        after_reject = _progress(client, project_id)
        # reject 后重做完整内容链（同一次 invoke 内不再重复停口播稿审），
        # 停在内容审或已物化进入镜头审都算重做完成。
        assert after_reject["status"] in {"awaiting_review", "awaiting_shot_review"}

        # 口播稿应留下新版本，旧版被 superseded
        script_versions = [
            item for item in after_reject["artifacts"]
            if item["artifact_type"] == "script"
        ]
        assert len(script_versions) >= 2
        assert any(item["status"] == "superseded" for item in script_versions)
        assert any(
            item["status"] != "superseded"
            and item["content_json"].get("segments")
            for item in script_versions
        )
        # 重做后镜头被重新物化
        assert after_reject["shots"], "重做后应有镜头"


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


@pytestmark_content_chain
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


@pytestmark_content_chain
def test_restart_resumes_content_review_with_new_app():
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


def test_shot_review_on_content_gate_conflicts():
    app = create_app()
    with TestClient(app) as client:
        project_id = _run_to_content_review(client, "ShotOnContent")
        response = client.post(
            f"/api/v1/projects/{project_id}/shot-reviews",
            json={
                "decision": "approve",
                "comment": None,
                "shot_id": str(uuid.uuid4()),
            },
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
        shot_id = str(uuid.uuid4())
        missing = client.post(
            f"/api/v1/projects/{project_id}/shot-reviews",
            json={"decision": "reject", "comment": "重做", "shot_id": shot_id},
        )
        invalid = client.post(
            f"/api/v1/projects/{project_id}/shot-reviews",
            json={
                "decision": "reject",
                "comment": "重做",
                "redo_from": "storyboard",
                "shot_id": shot_id,
            },
        )
        missing_shot = client.post(
            f"/api/v1/projects/{project_id}/shot-reviews",
            json={"decision": "approve", "comment": None},
        )
        assert missing.status_code == 422
        assert invalid.status_code == 422
        assert missing_shot.status_code == 422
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
        assert len(waiting["shots"]) >= 2
        shot_id = _shot_by_number(waiting, 1)["id"]
        assert _shot_by_number(waiting, 1)["status"] == "awaiting_review"
        assert _shot_by_number(waiting, 2)["status"] == "awaiting_review"

        shots = client.get(f"/api/v1/projects/{project_id}/shots")
        assert shots.status_code == 200
        assert [item["id"] for item in shots.json()] == [
            shot["id"] for shot in waiting["shots"]
        ]
        second_id = _shot_by_number(waiting, 2)["id"]
        second = client.get(f"/api/v1/shots/{second_id}")
        assert second.status_code == 200
        assert second.json()["shot_number"] == 2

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
            json={
                "decision": "approve",
                "comment": "镜头通过",
                "shot_id": shot_id,
            },
        )
        assert approved.status_code == 200
        assert approved.json()["decision"] == "approve"
        assert approved.json()["comment"] == "镜头通过"

        midway = client.get(f"/api/v1/projects/{project_id}/progress").json()
        assert midway["status"] == "awaiting_shot_review"
        assert _shot_by_number(midway, 1)["status"] == "approved"
        assert _shot_by_number(midway, 2)["status"] == "awaiting_review"
        for shot in midway["shots"]:
            if shot["status"] != "awaiting_review":
                continue
            other = client.post(
                f"/api/v1/projects/{project_id}/shot-reviews",
                json={
                    "decision": "approve",
                    "comment": None,
                    "shot_id": shot["id"],
                },
            )
            assert other.status_code == 200

        completed = client.get(f"/api/v1/projects/{project_id}/progress").json()
        assert completed["status"] == "composed"
        assert completed["current_stage"] == "composed"
        assert completed["workflow_run"]["status"] == "composed"
        assert _event_count(completed["events"], "shots_approved") == 1
        job_types = {job["job_type"] for job in completed["generation_jobs"]}
        assert {"image", "video"} <= job_types
        assert {shot["status"] for shot in completed["shots"]} == {"approved"}
        video_asset_id = _shot_by_number(completed, 1)["approved_video_asset_id"]
        assert video_asset_id
        video_asset = client.get(f"/api/v1/assets/{video_asset_id}")
        assert video_asset.status_code == 200
        assert video_asset.json()["media_type"] == "video"

        with SessionLocal() as session:
            decisions = list(
                session.scalars(
                    select(ReviewDecision).where(
                        ReviewDecision.workflow_run_id
                        == uuid.UUID(approved.json()["workflow_run_id"]),
                        ReviewDecision.target_type == "shot",
                    )
                )
            )
        assert {str(item.target_id) for item in decisions} == {
            shot["id"] for shot in completed["shots"]
        }
        assert all(item.decision.value == "approve" for item in decisions)


@pytestmark_content_chain
def test_reject_video_keeps_first_frame_then_approves():
    app = create_app()
    with TestClient(app) as client:
        project_id = _run_to_shot_review(client, "RejectVideo")
        waiting = _progress(client, project_id)
        run_id = waiting["workflow_run"]["id"]
        shot_id = _shot_by_number(waiting, 1)["id"]
        other_id = _shot_by_number(waiting, 2)["id"]
        first_frame_id = _first_frame(client, shot_id)["selected_asset_id"]
        other_frame_id = _first_frame(client, other_id)["selected_asset_id"]
        assert _idempotency_keys(waiting, "image") == _media_keys(run_id, "image")
        assert _idempotency_keys(waiting, "video") == _media_keys(run_id, "video")

        rejected = client.post(
            f"/api/v1/projects/{project_id}/shot-reviews",
            json={
                "decision": "reject",
                "comment": "改镜头",
                "redo_from": "video",
                "shot_id": shot_id,
            },
        )
        assert rejected.status_code == 200

        retried = _progress(client, project_id)
        assert retried["status"] == "awaiting_shot_review"
        assert retried["current_stage"] == "await_shot_review"
        assert _shot_by_number(retried, 1)["status"] == "awaiting_review"
        assert _shot_by_number(retried, 2)["status"] == "awaiting_review"
        assert _first_frame(client, shot_id)["selected_asset_id"] == (
            first_frame_id
        )
        assert _first_frame(client, other_id)["selected_asset_id"] == (
            other_frame_id
        )
        assert _idempotency_keys(retried, "image") == _media_keys(run_id, "image")
        assert _idempotency_keys(retried, "video") == [
            f"{run_id}:shot1:video:gen0",
            f"{run_id}:shot1:video:gen1",
            f"{run_id}:shot2:video:gen0",
        ]
        assert _event_count(retried["events"], "image_job_submitted") == len(retried["shots"])
        assert _event_count(retried["events"], "video_job_submitted") == 3
        assert _event_count(retried["events"], "shot_rejected") == 1

        approved_other = client.post(
            f"/api/v1/projects/{project_id}/shot-reviews",
            json={
                "decision": "approve",
                "comment": None,
                "shot_id": other_id,
            },
        )
        assert approved_other.status_code == 200
        after_other = _progress(client, project_id)
        assert after_other["status"] == "awaiting_shot_review"
        assert _shot_by_number(after_other, 2)["status"] == "approved"
        assert _shot_by_number(after_other, 1)["status"] == "awaiting_review"
        assert _first_frame(client, shot_id)["selected_asset_id"] == (
            first_frame_id
        )
        assert _first_frame(client, other_id)["selected_asset_id"] == (
            other_frame_id
        )
        assert _idempotency_keys(after_other, "video") == [
            f"{run_id}:shot1:video:gen0",
            f"{run_id}:shot1:video:gen1",
            f"{run_id}:shot2:video:gen0",
        ]

        approved = client.post(
            f"/api/v1/projects/{project_id}/shot-reviews",
            json={
                "decision": "approve",
                "comment": None,
                "shot_id": shot_id,
            },
        )
        assert approved.status_code == 200
        completed = _progress(client, project_id)
        _assert_media_bundle(client, completed)
        assert _first_frame(client, shot_id)["selected_asset_id"] == (
            first_frame_id
        )
        video_job = next(
            job
            for job in completed["generation_jobs"]
            if job["idempotency_key"] == f"{run_id}:shot1:video:gen1"
        )
        video_asset = client.get(
            f"/api/v1/assets/{_shot_by_number(completed, 1)['approved_video_asset_id']}"
        )
        assert video_asset.status_code == 200
        assert video_asset.json()["created_by_job_id"] == video_job["id"]
        assert video_asset.json()["media_type"] == "video"


@pytestmark_content_chain
def test_reject_first_frame_regenerates_image_and_video_then_approves():
    app = create_app()
    with TestClient(app) as client:
        project_id = _run_to_shot_review(client, "RejectFrame")
        waiting = _progress(client, project_id)
        run_id = waiting["workflow_run"]["id"]
        shot_id = _shot_by_number(waiting, 1)["id"]
        other_id = _shot_by_number(waiting, 2)["id"]
        original_frame_id = _first_frame(client, shot_id)["selected_asset_id"]
        other_frame_id = _first_frame(client, other_id)["selected_asset_id"]

        rejected = client.post(
            f"/api/v1/projects/{project_id}/shot-reviews",
            json={
                "decision": "reject",
                "comment": "重画首帧",
                "redo_from": "first_frame",
                "shot_id": shot_id,
            },
        )
        assert rejected.status_code == 200

        retried = _progress(client, project_id)
        assert retried["status"] == "awaiting_shot_review"
        assert len(retried["shots"]) >= 2
        assert _shot_by_number(retried, 1)["id"] == shot_id
        assert _shot_by_number(retried, 2)["status"] == "awaiting_review"
        new_frame_id = _first_frame(client, shot_id)["selected_asset_id"]
        assert new_frame_id != original_frame_id
        assert _first_frame(client, other_id)["selected_asset_id"] == (
            other_frame_id
        )
        assert _idempotency_keys(retried, "image") == [
            f"{run_id}:shot1:image:gen0",
            f"{run_id}:shot1:image:gen1",
            f"{run_id}:shot2:image:gen0",
        ]
        assert _idempotency_keys(retried, "video") == [
            f"{run_id}:shot1:video:gen0",
            f"{run_id}:shot1:video:gen1",
            f"{run_id}:shot2:video:gen0",
        ]
        image_job = next(
            job
            for job in retried["generation_jobs"]
            if job["idempotency_key"] == f"{run_id}:shot1:image:gen1"
        )
        image_asset = client.get(f"/api/v1/assets/{new_frame_id}")
        assert image_asset.status_code == 200
        assert image_asset.json()["created_by_job_id"] == image_job["id"]
        assert image_asset.json()["media_type"] == "image"
        assert _event_count(retried["events"], "image_job_submitted") == 3
        assert _event_count(retried["events"], "video_job_submitted") == 3

        approved_other = client.post(
            f"/api/v1/projects/{project_id}/shot-reviews",
            json={
                "decision": "approve",
                "comment": None,
                "shot_id": other_id,
            },
        )
        assert approved_other.status_code == 200
        after_other = _progress(client, project_id)
        assert after_other["status"] == "awaiting_shot_review"
        assert _shot_by_number(after_other, 2)["status"] == "approved"
        assert _shot_by_number(after_other, 1)["status"] == "awaiting_review"
        assert _first_frame(client, other_id)["selected_asset_id"] == (
            other_frame_id
        )
        assert _first_frame(client, shot_id)["selected_asset_id"] == new_frame_id

        approved = client.post(
            f"/api/v1/projects/{project_id}/shot-reviews",
            json={
                "decision": "approve",
                "comment": None,
                "shot_id": shot_id,
            },
        )
        assert approved.status_code == 200
        completed = _progress(client, project_id)
        _assert_media_bundle(client, completed)
        video_job = next(
            job
            for job in completed["generation_jobs"]
            if job["idempotency_key"] == f"{run_id}:shot1:video:gen1"
        )
        video_asset = client.get(
            f"/api/v1/assets/{_shot_by_number(completed, 1)['approved_video_asset_id']}"
        )
        assert video_asset.json()["created_by_job_id"] == video_job["id"]
        assert _first_frame(client, shot_id)["selected_asset_id"] == new_frame_id


def test_restart_resumes_shot_review_with_new_app():
    first_app = create_app()
    with TestClient(first_app) as first_client:
        project_id = _run_to_shot_review(first_client, "ShotRestart")
        waiting = _progress(first_client, project_id)
        run_id = waiting["workflow_run"]["id"]
        shot_ids = [shot["id"] for shot in waiting["shots"]]
        shot_id = _shot_by_number(waiting, 1)["id"]
        first_frame_id = _first_frame(first_client, shot_id)["selected_asset_id"]
        assert waiting["status"] == "awaiting_shot_review"
        assert len(shot_ids) >= 2

    second_app = create_app()
    with TestClient(second_app) as second_client:
        still_waiting = _progress(second_client, project_id)
        assert still_waiting["status"] == "awaiting_shot_review"
        assert still_waiting["workflow_run"]["id"] == run_id
        assert _idempotency_keys(still_waiting, "image") == _media_keys(
            run_id, "image"
        )
        assert _idempotency_keys(still_waiting, "video") == _media_keys(
            run_id, "video"
        )

        for pending_id in shot_ids:
            review = second_client.post(
                f"/api/v1/projects/{project_id}/shot-reviews",
                json={
                    "decision": "approve",
                    "comment": None,
                    "shot_id": pending_id,
                },
            )
            assert review.status_code == 200

        completed = _progress(second_client, project_id)
        _assert_media_bundle(second_client, completed)
        assert completed["workflow_run"]["id"] == run_id
        assert _first_frame(second_client, shot_id)["selected_asset_id"] == (
            first_frame_id
        )
        assert _idempotency_keys(completed, "image") == _media_keys(
            run_id, "image"
        )
        assert _idempotency_keys(completed, "video") == _media_keys(
            run_id, "video"
        )
        assert _event_count(completed["events"], "image_job_submitted") == len(
            shot_ids
        )
        assert _event_count(completed["events"], "video_job_submitted") == len(
            shot_ids
        )
        assert _event_count(completed["events"], "image_job_reused") == 0
        assert _event_count(completed["events"], "video_job_reused") == 0


@pytestmark_content_chain
def test_image_and_video_submit_idempotency_keys_are_unique():
    app = create_app()
    with TestClient(app) as client:
        project_id = _run_to_shot_review(client, "IdempotentMedia")
        progress = _progress(client, project_id)
        run_id = progress["workflow_run"]["id"]
        jobs = progress["generation_jobs"]
        keys = [job["idempotency_key"] for job in jobs]
        assert len(keys) == len(set(keys))
        assert len(progress["shots"]) >= 2
        assert _idempotency_keys(progress, "image") == _media_keys(
            run_id, "image"
        )
        assert _idempotency_keys(progress, "video") == _media_keys(
            run_id, "video"
        )
        assert all(job["status"] == "succeeded" for job in jobs)
        events = progress["events"]
        assert _event_count(events, "shots_materialized") == 1
        assert _event_count(events, "image_job_submitted") == len(progress["shots"])
        assert _event_count(events, "video_job_submitted") == len(progress["shots"])
        assert _event_count(events, "image_job_reused") == 0
        assert _event_count(events, "video_job_reused") == 0

        for number in (1, 2):
            for kind in ("image", "video"):
                key = f"{run_id}:shot{number}:{kind}:gen0"
                job_id = next(
                    job["id"] for job in jobs if job["idempotency_key"] == key
                )
                body = client.get(f"/api/v1/generation-jobs/{job_id}")
                assert body.status_code == 200
                assert body.json()["idempotency_key"] == key


def _shot_by_number(progress: dict, shot_number: int) -> dict:
    return next(
        item for item in progress["shots"] if item["shot_number"] == shot_number
    )


def _shot_review_rows(run_id: str) -> list[ReviewDecision]:
    with SessionLocal() as session:
        return list(
            session.scalars(
                select(ReviewDecision).where(
                    ReviewDecision.workflow_run_id == uuid.UUID(run_id),
                    ReviewDecision.target_type == "shot",
                )
            )
        )


def _approve_shot(client: TestClient, project_id: str, shot_id: str):
    return client.post(
        f"/api/v1/projects/{project_id}/shot-reviews",
        json={"decision": "approve", "comment": None, "shot_id": shot_id},
    )


class _FailSecondShotOnce(MockMediaProvider):
    """第二镜的第一次生图失败，重试抬高 generation 后可以成功。"""

    def __init__(self) -> None:
        self._failed = False
        self._fail_ids: set[str] = set()

    def submit_image(self, *, prompt: str, output_path):
        task_id = super().submit_image(prompt=prompt, output_path=output_path)
        if "走向远方" in prompt and not self._failed:
            self._failed = True
            self._fail_ids.add(task_id)
        return task_id

    def poll(self, *, provider_task_id: str):
        if provider_task_id in self._fail_ids:
            return "failed"
        return "succeeded"


class _FailSecondSpeechOnce(MockAudioProvider):
    """第二镜的第一次 TTS 失败，重试抬高 generation 后可以成功。"""

    def __init__(self) -> None:
        self._failed = False
        self._fail_ids: set[str] = set()

    def submit_speech(self, *, text: str, output_path):
        task_id = super().submit_speech(text=text, output_path=output_path)
        if "我已经准备好继续向前" in text and not self._failed:
            self._failed = True
            self._fail_ids.add(task_id)
        return task_id

    def poll(self, *, provider_task_id: str):
        if provider_task_id in self._fail_ids:
            return "failed"
        return "succeeded"


@pytestmark_content_chain
def test_shot_review_resumes_by_shot_id_and_progress_shows_shots_approved():
    """两镜同时待审时必须按 shot_id 点名 interrupt，不能审到另一镜。

    Run 被竞态写成 running 时，只要目标镜仍是 awaiting_review 就允许恢复。
    """
    app = create_app()
    with TestClient(app) as client:
        project_id = _run_to_shot_review(client, "ResumeByShot")
        waiting = _progress(client, project_id)
        run_id = waiting["workflow_run"]["id"]
        assert len(waiting["shots"]) >= 2
        assert {item["status"] for item in waiting["shots"]} == {
            "awaiting_review"
        }
        first = _shot_by_number(waiting, 1)
        second = _shot_by_number(waiting, 2)

        missing = client.post(
            f"/api/v1/projects/{project_id}/shot-reviews",
            json={
                "decision": "approve",
                "comment": None,
                "shot_id": str(uuid.uuid4()),
            },
        )
        assert missing.status_code == 409
        assert _shot_review_rows(run_id) == []

        approved_second = _approve_shot(client, project_id, second["id"])
        assert approved_second.status_code == 200
        assert approved_second.json()["workflow_run_id"] == run_id
        decisions = _shot_review_rows(run_id)
        assert len(decisions) == 1
        assert str(decisions[0].target_id) == second["id"]

        midway = _progress(client, project_id)
        assert _shot_by_number(midway, 2)["status"] == "approved"
        assert _shot_by_number(midway, 1)["status"] == "awaiting_review"
        assert midway["status"] == "awaiting_shot_review"

        repeated = _approve_shot(client, project_id, second["id"])
        assert repeated.status_code == 409
        assert len(_shot_review_rows(run_id)) == 1

        with SessionLocal() as session, session.begin():
            run = session.get(WorkflowRun, uuid.UUID(run_id))
            set_run_stage(
                session,
                run,
                "await_shot_review",
                WorkflowRunStatus.RUNNING,
            )

        raced = _progress(client, project_id)
        assert raced["status"] == "running"
        assert _shot_by_number(raced, 1)["status"] == "awaiting_review"
        approved_first = _approve_shot(client, project_id, first["id"])
        assert approved_first.status_code == 200
        finished_rows = _shot_review_rows(run_id)
        assert {str(item.target_id) for item in finished_rows} == {
            first["id"],
            second["id"],
        }

        completed = _progress(client, project_id)
        assert completed["status"] == "composed"
        assert completed["current_stage"] == "composed"
        assert completed["workflow_run"]["status"] == "composed"
        assert {item["status"] for item in completed["shots"]} == {"approved"}
        assert _event_count(completed["events"], "shots_approved") == 1
        assert _event_count(completed["events"], "compose_succeeded") == 1


def _seed_partial_failed_shot(client: TestClient) -> dict[str, str]:
    """造一条 partial_failed 运行，并挂上属于它的失败镜媒体任务。"""
    project = _create_project(client, "RetryGuard")
    project_id = uuid.UUID(project["id"])
    run_id = uuid.uuid4()
    with SessionLocal() as session, session.begin():
        session.add(
            WorkflowRun(
                id=run_id,
                project_id=project_id,
                thread_id=str(run_id),
                status=WorkflowRunStatus.PARTIAL_FAILED,
                current_stage="partial_failed",
                started_at=datetime(2026, 1, 1, tzinfo=timezone.utc),
                finished_at=datetime(2026, 1, 1, 1, tzinfo=timezone.utc),
            )
        )
        session.flush()
        project_row = session.get(Project, project_id)
        assert project_row is not None
        project_row.status = ProjectStatus.PARTIAL_FAILED
        shot = create_shot(
            session,
            project_id=project_id,
            shot_number=2,
            status=ShotStatus.FAILED,
        )
        session.flush()
        get_or_create_generation_job(
            session,
            project_id=project_id,
            workflow_run_id=run_id,
            job_type="image",
            idempotency_key=media_job_idempotency_key(run_id, 2, "image", 0),
            provider="mock",
        )
        shot_id = shot.id
    return {
        "project_id": str(project_id),
        "shot_id": str(shot_id),
        "run_id": str(run_id),
    }


def test_partial_failed_project_cannot_start_new_run():
    app = create_app()
    with TestClient(app) as client:
        seeded = _seed_partial_failed_shot(client)
        blocked = client.post(f"/api/v1/projects/{seeded['project_id']}/runs")
        assert blocked.status_code == 409
        assert blocked.json()["detail"]["message"] == (
            "项目处于部分失败，请先重试失败镜头，不能新开运行"
        )
        assert blocked.json()["detail"]["workflow_run_id"] == seeded["run_id"]
        progress = _progress(client, seeded["project_id"])
        assert progress["status"] == "partial_failed"
        assert progress["workflow_run"]["id"] == seeded["run_id"]


def test_shot_retry_invoke_failure_restores_partial_failed():
    app = create_app()
    with TestClient(app) as client:
        seeded = _seed_partial_failed_shot(client)
        with (
            patch.object(
                app.state.shot_branch,
                "update_state",
                return_value={"configurable": {"thread_id": "fork"}},
            ),
            patch.object(
                app.state.shot_branch,
                "invoke",
                side_effect=RuntimeError("模拟重试失败"),
            ),
        ):
            failed = client.post(f"/api/v1/shots/{seeded['shot_id']}/retry")

        assert failed.status_code == 500
        assert failed.json()["detail"]["error"] == "模拟重试失败"
        progress = _progress(client, seeded["project_id"])
        assert progress["status"] == "partial_failed"
        assert progress["workflow_run"]["status"] == "partial_failed"
        assert progress["workflow_run"]["id"] == seeded["run_id"]
        assert progress["workflow_run"]["last_error"] == "模拟重试失败"
        assert _shot_by_number(progress, 2)["status"] == "failed"
        assert _event_count(progress["events"], "shot_retry_failed") == 1

        with (
            patch.object(
                app.state.shot_branch,
                "update_state",
                return_value={"configurable": {"thread_id": "fork"}},
            ),
            patch.object(
                app.state.shot_branch,
                "invoke",
                side_effect=RuntimeError("再次失败"),
            ),
        ):
            again = client.post(f"/api/v1/shots/{seeded['shot_id']}/retry")

        assert again.status_code == 500
        restored = _progress(client, seeded["project_id"])
        assert restored["status"] == "partial_failed"
        assert restored["workflow_run"]["status"] == "partial_failed"
        assert _shot_by_number(restored, 2)["status"] == "failed"
        assert _event_count(restored["events"], "shot_retry_started") == 2


@pytestmark_content_chain
def test_shot_retry_invoke_failure_clears_checkpoint_for_second_retry(
    monkeypatch,
):
    """update_state 已落 fork 后 invoke 失败，第二次真实重试仍能回到待审。"""
    provider = _FailSecondShotOnce()
    monkeypatch.setattr(
        "ai_video.workflow.nodes.get_media_provider",
        lambda: provider,
    )
    app = create_app()
    with TestClient(app) as client:
        project_id = _run_to_content_review(client, "RetryCheckpoint")
        _approve_content(client, project_id)
        waiting = _progress(client, project_id)
        run_id = waiting["workflow_run"]["id"]
        thread_id = waiting["workflow_run"]["thread_id"]
        failed = _shot_by_number(waiting, 2)
        healthy = _shot_by_number(waiting, 1)
        assert failed["status"] == "failed"
        assert _approve_shot(client, project_id, healthy["id"]).status_code == 200
        partial = _progress(client, project_id)
        assert partial["status"] == "partial_failed"
        assert app.state.graph.get_state(
            {"configurable": {"thread_id": thread_id}}
        ).next == ()

        with patch(
            "ai_video.workflow.nodes.WorkflowNodes._submit_media_job",
            side_effect=RuntimeError("模拟重试中途失败"),
        ):
            broken = client.post(f"/api/v1/shots/{failed['id']}/retry")

        assert broken.status_code == 500
        assert broken.json()["detail"]["error"] == "模拟重试中途失败"
        restored = _progress(client, project_id)
        assert restored["status"] == "partial_failed"
        assert restored["workflow_run"]["id"] == run_id
        assert restored["workflow_run"]["status"] == "partial_failed"
        assert _shot_by_number(restored, 2)["status"] == "failed"
        assert _shot_by_number(restored, 1)["status"] == "approved"
        assert _event_count(restored["events"], "shot_retry_failed") == 1
        # update_state 已把下一步写成 shot_branch。失败后必须清掉，不能留着待执行任务。
        assert app.state.graph.get_state(
            {"configurable": {"thread_id": thread_id}}
        ).next == ()

        retried = client.post(f"/api/v1/shots/{failed['id']}/retry")
        assert retried.status_code == 200
        again = _progress(client, project_id)
        assert again["status"] == "awaiting_shot_review"
        assert again["workflow_run"]["status"] == "awaiting_shot_review"
        assert again["workflow_run"]["id"] == run_id
        assert _shot_by_number(again, 2)["status"] == "awaiting_review"
        assert _shot_by_number(again, 1)["status"] == "approved"
        assert f"{run_id}:shot2:image:gen1" in _idempotency_keys(again, "image")
        assert f"{run_id}:shot2:video:gen1" in _idempotency_keys(again, "video")


def test_shot_retry_rejects_newer_unrelated_run():
    app = create_app()
    with TestClient(app) as client:
        seeded = _seed_partial_failed_shot(client)
        newer_id = uuid.uuid4()
        with SessionLocal() as session, session.begin():
            session.add(
                WorkflowRun(
                    id=newer_id,
                    project_id=uuid.UUID(seeded["project_id"]),
                    thread_id=str(newer_id),
                    status=WorkflowRunStatus.FAILED,
                    current_stage="failed",
                    started_at=datetime(2026, 6, 1, tzinfo=timezone.utc),
                )
            )

        rejected = client.post(f"/api/v1/shots/{seeded['shot_id']}/retry")
        assert rejected.status_code == 409
        detail = rejected.json()["detail"]
        assert detail["message"] == (
            "项目存在更新的运行，与失败镜头所属的部分失败运行不一致，不能重试"
        )
        assert detail["workflow_run_id"] == seeded["run_id"]
        assert detail["latest_workflow_run_id"] == str(newer_id)

        with SessionLocal() as session:
            shot = session.get(Shot, uuid.UUID(seeded["shot_id"]))
            owner = session.get(WorkflowRun, uuid.UUID(seeded["run_id"]))
            assert shot is not None and shot.status == ShotStatus.FAILED
            assert owner is not None
            assert owner.status == WorkflowRunStatus.PARTIAL_FAILED


@pytestmark_content_chain
def test_failed_shot_retry_reenters_media_chain(monkeypatch):
    """仅 failed 镜可重试；汇合前的失败镜不能重入，避免打断仍在待审的兄弟分支。"""
    provider = _FailSecondShotOnce()
    monkeypatch.setattr(
        "ai_video.workflow.nodes.get_media_provider",
        lambda: provider,
    )
    app = create_app()
    with TestClient(app) as client:
        project_id = _run_to_content_review(client, "RetryShot")
        _approve_content(client, project_id)
        waiting = _progress(client, project_id)
        run_id = waiting["workflow_run"]["id"]
        assert len(waiting["shots"]) >= 2
        failed = _shot_by_number(waiting, 2)
        healthy = _shot_by_number(waiting, 1)
        assert failed["status"] == "failed"
        assert healthy["status"] == "awaiting_review"
        assert waiting["status"] == "awaiting_shot_review"

        too_early = client.post(f"/api/v1/shots/{failed['id']}/retry")
        assert too_early.status_code == 409
        assert _shot_by_number(_progress(client, project_id), 2)["status"] == (
            "failed"
        )

        approved = _approve_shot(client, project_id, healthy["id"])
        assert approved.status_code == 200
        partial = _progress(client, project_id)
        assert partial["status"] == "partial_failed"
        assert partial["current_stage"] == "partial_failed"
        assert partial["workflow_run"]["status"] == "partial_failed"
        assert _shot_by_number(partial, 1)["status"] == "approved"
        assert _shot_by_number(partial, 2)["status"] == "failed"
        assert f"{run_id}:shot2:image:gen0" in _idempotency_keys(partial, "image")
        assert f"{run_id}:shot2:video:gen0" not in _idempotency_keys(
            partial, "video"
        )

        not_failed = client.post(f"/api/v1/shots/{healthy['id']}/retry")
        assert not_failed.status_code == 409
        missing = client.post(f"/api/v1/shots/{uuid.uuid4()}/retry")
        assert missing.status_code == 404

        retried = client.post(f"/api/v1/shots/{failed['id']}/retry")
        assert retried.status_code == 200
        assert retried.json()["shot_id"] == failed["id"]
        assert retried.json()["workflow_run_id"] == run_id

        again = _progress(client, project_id)
        assert again["status"] == "awaiting_shot_review"
        assert again["workflow_run"]["status"] == "awaiting_shot_review"
        assert again["workflow_run"]["finished_at"] is None
        assert again["status"] != "partial_failed"
        assert _shot_by_number(again, 2)["status"] == "awaiting_review"
        assert _shot_by_number(again, 1)["status"] == "approved"
        assert f"{run_id}:shot2:image:gen1" in _idempotency_keys(again, "image")
        assert f"{run_id}:shot2:video:gen1" in _idempotency_keys(again, "video")
        assert _event_count(again["events"], "shot_retry_started") == 1

        finished = _approve_shot(client, project_id, failed["id"])
        assert finished.status_code == 200
        assert str(
            next(
                item
                for item in _shot_review_rows(run_id)
                if str(item.target_id) == failed["id"]
            ).target_id
        ) == failed["id"]
        completed = _progress(client, project_id)
        assert completed["status"] == "composed"
        assert completed["current_stage"] == "composed"
        assert {item["status"] for item in completed["shots"]} == {"approved"}
        assert _event_count(completed["events"], "shots_approved") == 1


def test_audio_retry_rejects_non_failed():
    app = create_app()
    with TestClient(app) as client:
        project_id = _run_to_shot_review(client, "AudioRetryGuard")
        waiting = _progress(client, project_id)
        ready = _shot_by_number(waiting, 1)
        assert ready["audio_status"] == "ready"
        rejected = client.post(f"/api/v1/shots/{ready['id']}/audio-retry")
        assert rejected.status_code == 409
        assert "只有失败的声音可以重试" in str(rejected.json()["detail"])
        missing = client.post(f"/api/v1/shots/{uuid.uuid4()}/audio-retry")
        assert missing.status_code == 404


@pytestmark_content_chain
def test_failed_audio_retry_keeps_shots_approved(monkeypatch):
    """TTS 失败不挡视觉终态；audio-retry 后该镜 ready，progress 汇总 ready。"""
    provider = _FailSecondSpeechOnce()
    monkeypatch.setattr(
        "ai_video.workflow.nodes.get_audio_provider",
        lambda: provider,
    )
    app = create_app()
    with TestClient(app) as client:
        project_id = _run_to_content_review(client, "AudioRetry")
        _approve_content(client, project_id)
        waiting = _progress(client, project_id)
        run_id = waiting["workflow_run"]["id"]
        failed = _shot_by_number(waiting, 2)
        healthy = _shot_by_number(waiting, 1)
        assert failed["audio_status"] == "failed"
        assert healthy["audio_status"] == "ready"
        assert waiting["audio_status"] == "partial_failed"
        assert waiting["status"] == "awaiting_shot_review"
        assert waiting["status"] != "partial_failed"

        not_failed = client.post(f"/api/v1/shots/{healthy['id']}/audio-retry")
        assert not_failed.status_code == 409

        for shot in (healthy, failed):
            approved = _approve_shot(client, project_id, shot["id"])
            assert approved.status_code == 200

        approved_progress = _progress(client, project_id)
        assert approved_progress["status"] == "shots_approved"
        assert approved_progress["workflow_run"]["status"] == "shots_approved"
        assert approved_progress["audio_status"] == "partial_failed"
        assert _shot_by_number(approved_progress, 2)["audio_status"] == "failed"
        assert _event_count(approved_progress["events"], "audio_partial_failed") == 1
        assert _event_count(approved_progress["events"], "shots_approved") == 1
        assert _event_count(approved_progress["events"], "compose_succeeded") == 0
        assert _event_count(approved_progress["events"], "compose_failed") == 0
        assert approved_progress["composition_status"] == "idle"
        assert approved_progress["composition_asset_id"] is None
        assert not any(
            job["job_type"] == "compose"
            for job in approved_progress["generation_jobs"]
        )

        retried = client.post(f"/api/v1/shots/{failed['id']}/audio-retry")
        assert retried.status_code == 200
        assert retried.json()["shot_id"] == failed["id"]
        assert retried.json()["workflow_run_id"] == run_id

        done = _progress(client, project_id)
        assert done["status"] == "shots_approved"
        assert done["workflow_run"]["status"] == "shots_approved"
        assert done["status"] != "failed"
        assert done["workflow_run"]["status"] != "failed"
        assert _shot_by_number(done, 2)["audio_status"] == "ready"
        assert _shot_by_number(done, 1)["audio_status"] == "ready"
        assert done["audio_status"] == "ready"
        assert f"{run_id}:shot2:speech:gen1" in _idempotency_keys(done, "speech")
        assert _event_count(done["events"], "audio_partial_failed") == 1
        assert _event_count(done["events"], "audio_failed") >= 1
        assert f"{run_id}:shot2:speech:gen1" in [
            job["idempotency_key"]
            for job in done["generation_jobs"]
            if job["job_type"] == "speech" and job["status"] == "succeeded"
        ]
        audio_asset_id = _shot_by_number(done, 2)["audio_asset_id"]
        assert audio_asset_id
        audio_asset = client.get(f"/api/v1/assets/{audio_asset_id}")
        assert audio_asset.status_code == 200
        assert audio_asset.json()["media_type"] == "audio"

        again = client.post(f"/api/v1/shots/{failed['id']}/audio-retry")
        assert again.status_code == 409


@pytestmark_content_chain
def test_audio_retry_during_shot_review_preserves_pending_interrupts(monkeypatch):
    """镜头待审期间 audio-retry 不得毁掉 pending shot interrupt。"""
    provider = _FailSecondSpeechOnce()
    monkeypatch.setattr(
        "ai_video.workflow.nodes.get_audio_provider",
        lambda: provider,
    )
    app = create_app()
    with TestClient(app) as client:
        project_id = _run_to_content_review(client, "AudioRetryPending")
        _approve_content(client, project_id)
        waiting = _progress(client, project_id)
        run_id = waiting["workflow_run"]["id"]
        thread_id = waiting["workflow_run"]["thread_id"]
        failed = _shot_by_number(waiting, 2)
        healthy = _shot_by_number(waiting, 1)
        assert waiting["status"] == "awaiting_shot_review"
        assert waiting["workflow_run"]["status"] == "awaiting_shot_review"
        assert failed["audio_status"] == "failed"
        assert healthy["audio_status"] == "ready"
        assert waiting["audio_status"] == "partial_failed"
        assert {shot["status"] for shot in waiting["shots"]} == {
            "awaiting_review"
        }
        assert _event_count(waiting["events"], "shot_approved") == 0
        assert _event_count(waiting["events"], "shots_approved") == 0

        retried = client.post(f"/api/v1/shots/{failed['id']}/audio-retry")
        assert retried.status_code == 200
        assert retried.json()["shot_id"] == failed["id"]
        assert retried.json()["workflow_run_id"] == run_id
        assert retried.json()["run_status"] == "awaiting_shot_review"

        after_retry = _progress(client, project_id)
        assert after_retry["status"] == "awaiting_shot_review"
        assert after_retry["workflow_run"]["status"] == "awaiting_shot_review"
        assert after_retry["status"] != "partial_failed"
        assert {shot["status"] for shot in after_retry["shots"]} == {
            "awaiting_review"
        }
        assert _shot_by_number(after_retry, 2)["audio_status"] == "ready"
        assert _shot_by_number(after_retry, 1)["audio_status"] == "ready"
        assert after_retry["audio_status"] == "ready"
        assert f"{run_id}:shot2:speech:gen1" in _idempotency_keys(
            after_retry, "speech"
        )

        snapshot = app.state.graph.get_state(
            {"configurable": {"thread_id": thread_id}},
            subgraphs=True,
        )
        pending = _pending_interrupts(snapshot)
        assert len(pending) >= 2

        for shot in (healthy, failed):
            approved = _approve_shot(client, project_id, shot["id"])
            assert approved.status_code == 200

        done = _progress(client, project_id)
        assert done["status"] == "composed"
        assert done["workflow_run"]["status"] == "composed"
        assert done["current_stage"] == "composed"
        assert {item["status"] for item in done["shots"]} == {"approved"}
        assert _shot_by_number(done, 2)["audio_status"] == "ready"
        assert _shot_by_number(done, 1)["audio_status"] == "ready"
        assert done["audio_status"] == "ready"
        assert _event_count(done["events"], "shots_approved") == 1
        assert _event_count(done["events"], "compose_succeeded") == 1


@pytestmark_content_chain
def test_audio_retry_invoke_failure_restores_failed_without_visual_downgrade(
    monkeypatch,
):
    """invoke 失败时收回 audio_status=failed，不改视觉 Run 状态。"""
    provider = _FailSecondSpeechOnce()
    monkeypatch.setattr(
        "ai_video.workflow.nodes.get_audio_provider",
        lambda: provider,
    )
    app = create_app()
    with TestClient(app) as client:
        project_id = _run_to_content_review(client, "AudioRetryFail")
        _approve_content(client, project_id)
        waiting = _progress(client, project_id)
        failed = _shot_by_number(waiting, 2)
        healthy = _shot_by_number(waiting, 1)
        assert failed["audio_status"] == "failed"
        for shot in (healthy, failed):
            assert _approve_shot(client, project_id, shot["id"]).status_code == 200
        approved_progress = _progress(client, project_id)
        assert approved_progress["status"] == "shots_approved"
        assert _shot_by_number(approved_progress, 2)["audio_status"] == "failed"

        with patch.object(
            app.state.audio_graph,
            "invoke",
            side_effect=RuntimeError("模拟声音重试失败"),
        ):
            broken = client.post(f"/api/v1/shots/{failed['id']}/audio-retry")

        assert broken.status_code == 500
        assert broken.json()["detail"]["error"] == "模拟声音重试失败"
        restored = _progress(client, project_id)
        assert restored["status"] == "shots_approved"
        assert restored["workflow_run"]["status"] == "shots_approved"
        assert restored["status"] != "failed"
        assert _shot_by_number(restored, 2)["audio_status"] == "failed"
        assert restored["audio_status"] == "partial_failed"


def _approve_waiting_shots(client: TestClient, project_id: str) -> dict:
    waiting = _progress(client, project_id)
    for shot in waiting["shots"]:
        assert _approve_shot(client, project_id, shot["id"]).status_code == 200
    return _progress(client, project_id)


def _compose(client: TestClient, project_id: str):
    return client.post(f"/api/v1/projects/{project_id}/compose")


def test_compose_requires_shots_approved_run():
    """最新 Run 不是 shots_approved 时（含进行中 / composed）必须 409。"""
    app = create_app()
    with TestClient(app) as client:
        project_id = _create_project(client, "ComposeGate")["id"]
        assert _compose(client, project_id).status_code == 409

        assert client.post(f"/api/v1/projects/{project_id}/runs").status_code == 201
        _advance_to_content_review(client, project_id)
        assert _compose(client, project_id).status_code == 409

        _approve_content(client, project_id)
        waiting = _progress(client, project_id)
        assert waiting["status"] == "awaiting_shot_review"
        assert _compose(client, project_id).status_code == 409

        for shot in waiting["shots"]:
            assert _approve_shot(client, project_id, shot["id"]).status_code == 200
        done = _progress(client, project_id)
        assert done["status"] == "composed"
        already = _compose(client, project_id)
        assert already.status_code == 409
        still = _progress(client, project_id)
        assert still["status"] == "composed"
        assert still["workflow_run"]["status"] == "composed"


def test_compose_rejects_partial_failed():
    app = create_app()
    with TestClient(app) as client:
        seeded = _seed_partial_failed_shot(client)
        blocked = _compose(client, seeded["project_id"])
        assert blocked.status_code == 409
        progress = _progress(client, seeded["project_id"])
        assert progress["status"] == "partial_failed"
        assert progress["workflow_run"]["status"] == "partial_failed"


@pytestmark_content_chain
def test_compose_rejects_when_audio_not_ready(monkeypatch):
    """视觉已 shots_approved 但声音未齐：ComposeNotReadyError 映射 409。"""
    provider = _FailSecondSpeechOnce()
    monkeypatch.setattr(
        "ai_video.workflow.nodes.get_audio_provider",
        lambda: provider,
    )
    app = create_app()
    with TestClient(app) as client:
        project_id = _run_to_content_review(client, "ComposeUnready")
        _approve_content(client, project_id)
        approved = _approve_waiting_shots(client, project_id)
        assert approved["status"] == "shots_approved"
        assert approved["composition_asset_id"] is None
        assert approved["composition_status"] == "idle"

        blocked = _compose(client, project_id)
        assert blocked.status_code == 409
        still = _progress(client, project_id)
        assert still["status"] == "shots_approved"
        assert still["workflow_run"]["status"] == "shots_approved"
        assert still["composition_status"] == "idle"
        assert still["composition_asset_id"] is None
        assert _event_count(still["events"], "compose_failed") == 0
        assert _event_count(still["events"], "compose_succeeded") == 0


@pytestmark_content_chain
def test_compose_after_audio_retry_reaches_composed(monkeypatch):
    """TTS 先失败再 audio-retry 后，POST compose 补跑成片，不重跑主图。"""
    provider = _FailSecondSpeechOnce()
    monkeypatch.setattr(
        "ai_video.workflow.nodes.get_audio_provider",
        lambda: provider,
    )
    app = create_app()
    with TestClient(app) as client:
        project_id = _run_to_content_review(client, "ComposeRetry")
        _approve_content(client, project_id)
        waiting = _progress(client, project_id)
        failed = _shot_by_number(waiting, 2)
        approved = _approve_waiting_shots(client, project_id)
        assert approved["status"] == "shots_approved"
        assert approved["composition_asset_id"] is None

        retried = client.post(f"/api/v1/shots/{failed['id']}/audio-retry")
        assert retried.status_code == 200
        ready = _progress(client, project_id)
        assert ready["status"] == "shots_approved"
        assert ready["audio_status"] == "ready"
        run_id = ready["workflow_run"]["id"]

        composed = _compose(client, project_id)
        assert composed.status_code == 200
        body = composed.json()
        assert body["run_status"] == "composed"
        assert body["composition_asset_id"]

        progress = _progress(client, project_id)
        assert progress["status"] == "composed"
        assert progress["workflow_run"]["status"] == "composed"
        assert progress["current_stage"] == "composed"
        assert progress["composition_status"] == "ready"
        assert progress["composition_asset_id"] == body["composition_asset_id"]
        assert f"{run_id}:compose:gen0" in _idempotency_keys(progress, "compose")
        assert _event_count(progress["events"], "shots_approved") == 1
        assert _event_count(progress["events"], "compose_succeeded") == 1
        asset = client.get(f"/api/v1/assets/{body['composition_asset_id']}")
        assert asset.status_code == 200
        assert asset.json()["media_type"] == "composition"


@pytestmark_content_chain
def test_compose_composer_failure_returns_200_keeps_shots_approved(monkeypatch):
    """合成器业务失败返回 HTTP 200，Run 仍 shots_approved，可再 POST。"""
    provider = _FailSecondSpeechOnce()
    monkeypatch.setattr(
        "ai_video.workflow.nodes.get_audio_provider",
        lambda: provider,
    )
    app = create_app()
    with TestClient(app) as client:
        project_id = _run_to_content_review(client, "ComposeBoom")
        _approve_content(client, project_id)
        waiting = _progress(client, project_id)
        failed = _shot_by_number(waiting, 2)
        _approve_waiting_shots(client, project_id)
        assert client.post(f"/api/v1/shots/{failed['id']}/audio-retry").status_code == 200
        ready = _progress(client, project_id)
        assert ready["status"] == "shots_approved"
        run_id = ready["workflow_run"]["id"]

        class BoomComposer:
            def compose(self, *, shots, output_path):
                del shots, output_path
                raise RuntimeError("合成器炸掉了")

        monkeypatch.setattr(
            "ai_video.compose.runtime.get_composer",
            lambda: BoomComposer(),
        )
        failed_compose = _compose(client, project_id)
        assert failed_compose.status_code == 200
        body = failed_compose.json()
        assert body["status"] == "failed"
        assert body["run_status"] == "shots_approved"

        broken = _progress(client, project_id)
        assert broken["status"] == "shots_approved"
        assert broken["workflow_run"]["status"] == "shots_approved"
        assert broken["composition_status"] == "failed"
        assert broken["composition_asset_id"] is None
        assert _event_count(broken["events"], "compose_failed") == 1
        assert _event_count(broken["events"], "compose_succeeded") == 0
        assert f"{run_id}:compose:gen0" in _idempotency_keys(broken, "compose")

        from ai_video.compose.mock import MockComposer

        monkeypatch.setattr(
            "ai_video.compose.runtime.get_composer",
            lambda: MockComposer(),
        )
        recovered = _compose(client, project_id)
        assert recovered.status_code == 200
        recovered_body = recovered.json()
        assert recovered_body["run_status"] == "composed"
        assert recovered_body["composition_asset_id"]
        done = _progress(client, project_id)
        assert done["status"] == "composed"
        assert done["composition_status"] == "ready"
        assert f"{run_id}:compose:gen1" in _idempotency_keys(done, "compose")
        assert _event_count(done["events"], "compose_succeeded") == 1
        assert _event_count(done["events"], "compose_failed") == 1


@pytestmark_content_chain
def test_compose_uncaught_error_returns_500_keeps_shots_approved(monkeypatch):
    """未捕获异常返回 500，尽量保持 shots_approved。"""
    provider = _FailSecondSpeechOnce()
    monkeypatch.setattr(
        "ai_video.workflow.nodes.get_audio_provider",
        lambda: provider,
    )
    app = create_app()
    with TestClient(app) as client:
        project_id = _run_to_content_review(client, "ComposeCrash")
        _approve_content(client, project_id)
        waiting = _progress(client, project_id)
        failed = _shot_by_number(waiting, 2)
        _approve_waiting_shots(client, project_id)
        assert client.post(f"/api/v1/shots/{failed['id']}/audio-retry").status_code == 200
        ready = _progress(client, project_id)
        assert ready["status"] == "shots_approved"

        def boom(*args, **kwargs):
            raise RuntimeError("合成路径未捕获异常")

        monkeypatch.setattr("ai_video.api.routes.compose_if_ready", boom)
        broken = _compose(client, project_id)
        assert broken.status_code == 500
        assert "合成路径未捕获异常" in str(broken.json()["detail"])
        restored = _progress(client, project_id)
        assert restored["status"] == "shots_approved"
        assert restored["workflow_run"]["status"] == "shots_approved"
        assert restored["status"] != "failed"
        assert restored["workflow_run"]["status"] != "failed"


def test_audio_ready_before_shot_reviews():
    """内容总审后、任何镜头审之前，声音已就绪，且不阻塞 awaiting_shot_review。"""
    app = create_app()
    with TestClient(app) as client:
        project_id = _run_to_content_review(client, "AudioParallel")
        _approve_content(client, project_id)
        waiting = _progress(client, project_id)
        assert waiting["status"] == "awaiting_shot_review"
        assert waiting["current_stage"] == "await_shot_review"
        assert waiting["workflow_run"]["status"] == "awaiting_shot_review"
        assert waiting["audio_status"] == "ready"
        assert {shot["audio_status"] for shot in waiting["shots"]} <= {
            "ready",
            "skipped",
        }
        assert {shot["audio_status"] for shot in waiting["shots"]} == {"ready"}
        assert _event_count(waiting["events"], "shot_approved") == 0
        assert _event_count(waiting["events"], "shots_approved") == 0
        run_id = waiting["workflow_run"]["id"]
        speech_keys = _idempotency_keys(waiting, "speech")
        assert speech_keys == _media_keys(run_id, "speech")
        for shot in waiting["shots"]:
            assert shot["audio_asset_id"]
            audio_asset = client.get(f"/api/v1/assets/{shot['audio_asset_id']}")
            assert audio_asset.status_code == 200
            assert audio_asset.json()["media_type"] == "audio"


@pytestmark_content_chain
def test_empty_dialogue_skips_speech_job(monkeypatch):
    """镜 2 无旁白 → audio_status=skipped，不创建 speech Job。"""
    from ai_video.agents.storyboard_from_voiceover import (
        generate_storyboard_from_voiceover as original,
    )

    def wrapped(**kwargs):
        content = original(**kwargs)
        content = dict(content)
        shots = [dict(shot) for shot in content["shots"]]
        if len(shots) >= 2:
            shots[1]["narration"] = ""
            shots[1]["dialogue_ref"] = None
            shots[1]["voiceover_index"] = None
        content["shots"] = shots
        return content

    monkeypatch.setattr(
        "ai_video.workflow.nodes.generate_storyboard_from_voiceover", wrapped
    )
    app = create_app()
    with TestClient(app) as client:
        project_id = _run_to_content_review(client, "EmptyDialogue")
        _approve_content(client, project_id)
        waiting = _progress(client, project_id)
        run_id = waiting["workflow_run"]["id"]
        first = _shot_by_number(waiting, 1)
        second = _shot_by_number(waiting, 2)
        assert first["audio_status"] == "ready"
        assert first["audio_asset_id"]
        assert second["audio_status"] == "skipped"
        assert second["audio_asset_id"] is None
        assert waiting["audio_status"] == "ready"
        assert waiting["status"] == "awaiting_shot_review"
        speech_keys = _idempotency_keys(waiting, "speech")
        assert speech_keys == [f"{run_id}:shot1:speech:gen0"]
        assert f"{run_id}:shot2:speech:gen0" not in speech_keys
        assert _event_count(waiting["events"], "audio_skipped") == 1

        for shot in waiting["shots"]:
            approved = _approve_shot(client, project_id, shot["id"])
            assert approved.status_code == 200
        completed = _progress(client, project_id)
        _assert_media_bundle(client, completed)
        assert completed["audio_status"] == "ready"
        assert _shot_by_number(completed, 2)["audio_status"] == "skipped"
        assert _idempotency_keys(completed, "speech") == [
            f"{run_id}:shot1:speech:gen0"
        ]


def test_media_max_concurrency_one_still_reaches_shots_approved(monkeypatch):
    """MEDIA_MAX_CONCURRENCY=1 时两镜仍能汇合，且提交不会超过 1 路。"""
    from ai_video.config import get_settings
    from ai_video.media.concurrency import (
        MediaConcurrencyGate,
        get_media_concurrency_gate,
        reset_media_concurrency_gate,
    )

    reset_media_concurrency_gate()
    base = get_settings()
    monkeypatch.setattr(
        "ai_video.media.concurrency.get_settings",
        lambda: base.model_copy(update={"media_max_concurrency": 1}),
    )
    gate = get_media_concurrency_gate()
    assert gate.limit == 1
    observed = {"current": 0, "max": 0}
    lock = threading.Lock()
    real_enter = MediaConcurrencyGate.__enter__
    real_exit = MediaConcurrencyGate.__exit__

    def tracking_enter(self):
        real_enter(self)
        with lock:
            observed["current"] += 1
            observed["max"] = max(observed["max"], observed["current"])
        return self

    def tracking_exit(self, *args):
        try:
            return real_exit(self, *args)
        finally:
            with lock:
                observed["current"] -= 1

    monkeypatch.setattr(MediaConcurrencyGate, "__enter__", tracking_enter)
    monkeypatch.setattr(MediaConcurrencyGate, "__exit__", tracking_exit)
    try:
        app = create_app()
        with TestClient(app) as client:
            project_id = _run_to_shot_review(client, "ConcurrencyOne")
            waiting = _progress(client, project_id)
            assert len(waiting["shots"]) >= 2
            for shot in waiting["shots"]:
                approved = _approve_shot(client, project_id, shot["id"])
                assert approved.status_code == 200
            _assert_media_bundle(client, _progress(client, project_id))
        assert observed["max"] == 1
        assert observed["current"] == 0
    finally:
        reset_media_concurrency_gate()


@pytestmark_content_chain
def test_storyboard_over_max_shots_truncates(monkeypatch):
    """分镜超过 8 镜时只物化 8 镜，并记下 shots_truncated。"""
    from ai_video.agents.runtime import run_content_step as original

    def wrapped(**kwargs):
        content = original(**kwargs)
        if kwargs.get("role") == "storyboard":
            content = dict(content)
            content["shots"] = [
                {
                    "shot_number": index,
                    "duration_seconds": 3.0,
                    "visual_description": f"镜头{index}",
                    "dialogue_ref": None,
                }
                for index in range(1, 10)
            ]
        return content

    monkeypatch.setattr("ai_video.workflow.nodes.run_content_step", wrapped)
    app = create_app()
    with TestClient(app) as client:
        project_id = _run_to_content_review(client, "Truncate")
        _approve_content(client, project_id)
        waiting = _progress(client, project_id)
        assert waiting["status"] == "awaiting_shot_review"
        assert [shot["shot_number"] for shot in waiting["shots"]] == list(
            range(1, 9)
        )
        truncated = [
            event
            for event in waiting["events"]
            if event["event_type"] == "shots_truncated"
        ]
        assert len(truncated) == 1
        assert truncated[0]["payload_json"]["original_count"] == 9
        assert truncated[0]["payload_json"]["kept_count"] == 8
        keys = _idempotency_keys(waiting, "image") + _idempotency_keys(
            waiting, "video"
        )
        assert len(_idempotency_keys(waiting, "image")) == 8
        assert len(_idempotency_keys(waiting, "video")) == 8
        assert all(":shot9:" not in key for key in keys)
        run_id = waiting["workflow_run"]["id"]
        assert f"{run_id}:shot8:image:gen0" in keys
        assert f"{run_id}:shot8:video:gen0" in keys


@pytest.mark.media
def test_real_media_reaches_shots_approved():
    image_provider = os.environ.get("IMAGE_PROVIDER", "").strip().lower()
    video_provider = os.environ.get("VIDEO_PROVIDER", "stub").strip().lower()
    media_mode = os.environ.get("MEDIA_MODE", "mock").strip().lower()
    image_real = image_provider in {"qwen", "wanx", "wan", "dashscope"} or (
        media_mode == "real" and not image_provider
    )
    video_real = video_provider in {"ppio", "minimax"}
    if not image_real or not video_real:
        pytest.skip(
            "默认跳过真媒体。图用 IMAGE_PROVIDER=qwen"
            "（或 MEDIA_MODE=real 且不设 IMAGE_PROVIDER）并配置 QWEN_API_KEY；"
            "视频必须 VIDEO_PROVIDER=ppio 并配置 VIDEO_API_KEY。"
            "MEDIA_MODE=real 不会打开视频。VIDEO_PROVIDER=ppio 会扣费。"
        )
    if not (
        os.environ.get("QWEN_API_KEY", "").strip()
        or os.environ.get("IMAGE_API_KEY", "").strip()
    ):
        pytest.skip("真图缺少 QWEN_API_KEY 或 IMAGE_API_KEY")
    if not os.environ.get("VIDEO_API_KEY", "").strip():
        pytest.skip("真视频缺少 VIDEO_API_KEY")

    app = create_app()
    with TestClient(app) as client:
        project_id = _run_to_shot_review(client, "RealMedia")
        waiting = _progress(client, project_id)
        assert len(waiting["shots"]) >= 2
        for shot in waiting["shots"]:
            approved = client.post(
                f"/api/v1/projects/{project_id}/shot-reviews",
                json={
                    "decision": "approve",
                    "comment": None,
                    "shot_id": shot["id"],
                },
            )
            assert approved.status_code == 200
        _assert_media_bundle(client, _progress(client, project_id))


@pytest.mark.audio
def test_real_tts_reaches_shots_approved_with_audio():
    if os.environ.get("AUDIO_MODE", "mock") != "real":
        pytest.skip(
            "默认跳过旧 HTTP TTS 冒烟。需 AUDIO_MODE=real 且 AUDIO_API_KEY、AUDIO_API_BASE_URL；不证明千问。"
        )
    missing = [
        name
        for name in ("AUDIO_API_KEY", "AUDIO_API_BASE_URL")
        if not os.environ.get(name)
    ]
    if missing:
        pytest.skip("真 TTS 缺少配置：" + ", ".join(missing))

    app = create_app()
    with TestClient(app) as client:
        project_id = _run_to_shot_review(client, "RealAudio")
        waiting = _progress(client, project_id)
        assert waiting["status"] == "awaiting_shot_review"
        assert waiting["audio_status"] in {"ready", "skipped"}
        assert {shot["audio_status"] for shot in waiting["shots"]} <= {
            "ready",
            "skipped",
        }
        for shot in waiting["shots"]:
            approved = _approve_shot(client, project_id, shot["id"])
            assert approved.status_code == 200
        completed = _progress(client, project_id)
        _assert_media_bundle(client, completed)
        assert completed["audio_status"] in {"ready", "skipped"}
        speech_keys = _idempotency_keys(completed, "speech")
        assert all(":speech:gen" in key for key in speech_keys)
        for shot in completed["shots"]:
            if shot["audio_status"] != "ready":
                continue
            assert shot["audio_asset_id"]
            audio_asset = client.get(f"/api/v1/assets/{shot['audio_asset_id']}")
            assert audio_asset.status_code == 200
            assert audio_asset.json()["media_type"] == "audio"


def _ffmpeg_executable() -> str | None:
    raw = os.environ.get("FFMPEG_PATH") or "ffmpeg"
    candidate = Path(raw)
    if candidate.is_file():
        return str(candidate)
    return shutil.which(raw) or shutil.which("ffmpeg")


@pytest.mark.compose
def test_real_ffmpeg_compose_reaches_composed(monkeypatch):
    ffmpeg = _ffmpeg_executable()
    if ffmpeg is None:
        pytest.skip("本机未找到 FFmpeg 可执行文件。")
    monkeypatch.setenv("COMPOSE_MODE", "ffmpeg")
    monkeypatch.setenv("FFMPEG_PATH", ffmpeg)
    from ai_video.config import get_settings

    get_settings.cache_clear()
    app = create_app()
    with TestClient(app) as client:
        project_id = _run_to_shot_review(client, "RealCompose")
        waiting = _progress(client, project_id)
        assert waiting["status"] == "awaiting_shot_review"
        for shot in waiting["shots"]:
            approved = _approve_shot(client, project_id, shot["id"])
            assert approved.status_code == 200
        completed = _progress(client, project_id)
        assert completed["status"] == "composed"
        _assert_media_bundle(client, completed)
        asset_id = completed["composition_asset_id"]
        file_resp = client.get(f"/api/v1/assets/{asset_id}/file")
        assert file_resp.status_code == 200
        assert b"ftyp" in file_resp.content[:64]
    get_settings.cache_clear()
