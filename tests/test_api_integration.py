from fastapi.testclient import TestClient

from ai_video.api.main import create_app


def test_create_project():
    app = create_app()
    with TestClient(app) as client:
        response = client.post(
            "/api/v1/projects",
            json={"title": "Demo", "source_prompt": "一只猫的旅行"},
        )

        assert response.status_code == 201
        body = response.json()
        assert "id" in body
        get_response = client.get(f"/api/v1/projects/{body['id']}")
        assert get_response.status_code == 200


def test_start_run_and_reject_duplicate_active_run():
    app = create_app()
    with TestClient(app) as client:
        project = client.post(
            "/api/v1/projects",
            json={"title": "Conflict", "source_prompt": "测试重复运行"},
        ).json()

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
