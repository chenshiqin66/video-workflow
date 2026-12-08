import uuid

from fastapi.testclient import TestClient

from ai_video.api.main import create_app
from ai_video.config import get_settings
from ai_video.db import SessionLocal
from ai_video.domain.enums import MediaType
from ai_video.domain.services import create_asset, create_project


CLIP_BYTES = b"0123456789abcdef0123456789abcdef"


def _point_storage(monkeypatch, tmp_path) -> None:
    monkeypatch.setenv("STORAGE_ROOT", str(tmp_path))
    get_settings.cache_clear()


def _seed_clip_asset(storage_uri: str) -> uuid.UUID:
    with SessionLocal() as session:
        project = create_project(session, title="file", source_prompt="p")
        session.flush()
        asset = create_asset(
            session,
            project_id=project.id,
            media_type=MediaType.VIDEO,
            storage_uri=storage_uri,
            mime_type="video/mp4",
        )
        session.commit()
        return asset.id


def test_resolve_relative_path_inside_root(tmp_path):
    from ai_video.domain.services import resolve_asset_file_path

    clip = tmp_path / "clip.mp4"
    clip.write_bytes(CLIP_BYTES)
    resolved = resolve_asset_file_path(str(tmp_path), "clip.mp4")
    assert resolved == clip.resolve()


def test_resolve_parent_escape_returns_none(tmp_path):
    from ai_video.domain.services import resolve_asset_file_path

    root = tmp_path / "root"
    root.mkdir()
    outside = tmp_path / "outside.mp4"
    outside.write_bytes(CLIP_BYTES)
    assert resolve_asset_file_path(str(root), "../outside.mp4") is None


def test_resolve_cwd_relative_uri_prefixed_with_root(tmp_path, monkeypatch):
    from ai_video.domain.services import resolve_asset_file_path

    storage = tmp_path / "storage"
    storage.mkdir()
    clip = storage / "clip.mp4"
    clip.write_bytes(CLIP_BYTES)
    monkeypatch.chdir(tmp_path)
    resolved = resolve_asset_file_path("storage", "storage/clip.mp4")
    assert resolved == clip.resolve()


def test_get_asset_file_returns_bytes(tmp_path, monkeypatch):
    (tmp_path / "clip.mp4").write_bytes(CLIP_BYTES)
    _point_storage(monkeypatch, tmp_path)
    try:
        with TestClient(create_app()) as client:
            asset_id = _seed_clip_asset("clip.mp4")
            response = client.get(f"/api/v1/assets/{asset_id}/file")
            assert response.status_code == 200
            assert response.content == CLIP_BYTES
    finally:
        get_settings.cache_clear()


def test_download_sets_attachment_disposition(tmp_path, monkeypatch):
    (tmp_path / "clip.mp4").write_bytes(CLIP_BYTES)
    _point_storage(monkeypatch, tmp_path)
    try:
        with TestClient(create_app()) as client:
            asset_id = _seed_clip_asset("clip.mp4")
            response = client.get(
                f"/api/v1/assets/{asset_id}/file",
                params={"download": 1},
            )
            assert response.status_code == 200
            disposition = response.headers.get("content-disposition", "")
            assert "attachment" in disposition.lower()
    finally:
        get_settings.cache_clear()


def test_range_request_returns_file_prefix(tmp_path, monkeypatch):
    (tmp_path / "clip.mp4").write_bytes(CLIP_BYTES)
    _point_storage(monkeypatch, tmp_path)
    try:
        with TestClient(create_app()) as client:
            asset_id = _seed_clip_asset("clip.mp4")
            response = client.get(
                f"/api/v1/assets/{asset_id}/file",
                headers={"range": "bytes=0-3"},
            )
            assert response.status_code in (200, 206)
            assert response.content[:4] == CLIP_BYTES[:4]
            if response.status_code == 206:
                assert response.content == CLIP_BYTES[:4]
    finally:
        get_settings.cache_clear()


def test_storage_uri_outside_root_is_404(tmp_path, monkeypatch):
    (tmp_path / "clip.mp4").write_bytes(CLIP_BYTES)
    outside = tmp_path.parent / f"escape-{uuid.uuid4()}.mp4"
    outside.write_bytes(CLIP_BYTES)
    _point_storage(monkeypatch, tmp_path)
    try:
        with TestClient(create_app()) as client:
            asset_id = _seed_clip_asset(str(outside))
            response = client.get(f"/api/v1/assets/{asset_id}/file")
            assert response.status_code == 404
    finally:
        outside.unlink(missing_ok=True)
        get_settings.cache_clear()


def test_unknown_asset_id_is_404(tmp_path, monkeypatch):
    (tmp_path / "clip.mp4").write_bytes(CLIP_BYTES)
    _point_storage(monkeypatch, tmp_path)
    try:
        with TestClient(create_app()) as client:
            missing = uuid.uuid4()
            response = client.get(f"/api/v1/assets/{missing}/file")
            assert response.status_code == 404
    finally:
        get_settings.cache_clear()
