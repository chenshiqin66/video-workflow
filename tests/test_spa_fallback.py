from fastapi.testclient import TestClient

from ai_video.api.main import create_app


MISSING_PROJECT_ID = "00000000-0000-0000-0000-000000000001"


def test_root_without_dist_returns_plaintext_hint():
    with TestClient(create_app()) as client:
        response = client.get("/")
    assert response.status_code == 200
    assert "前端未构建" in response.text


def test_spa_deep_link_serves_index_html(tmp_path, monkeypatch):
    (tmp_path / "index.html").write_text("SPA_OK", encoding="utf-8")
    monkeypatch.setattr("ai_video.api.main.web_dist_dir", lambda: tmp_path)

    with TestClient(create_app()) as client:
        response = client.get(f"/p/{MISSING_PROJECT_ID}")
    assert response.status_code == 200
    assert "SPA_OK" in response.text


def test_missing_project_api_stays_json_404():
    with TestClient(create_app()) as client:
        response = client.get(f"/api/v1/projects/{MISSING_PROJECT_ID}")
    assert response.status_code == 404
    assert response.headers.get("content-type", "").startswith("application/json")
    assert "SPA_OK" not in response.text
    assert "<html" not in response.text.lower()
