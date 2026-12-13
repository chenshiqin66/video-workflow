"""分镜参考图固定坑位接口：上传/库导入/坑位覆盖/清除/目录归档。"""

import io
import uuid
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from ai_video.api.main import create_app
from ai_video.api.shot_routes import REFERENCE_SLOTS
from ai_video.config import get_settings
from ai_video.db import SessionLocal, init_db
from ai_video.domain.models import (
    LibraryFolder,
    LibraryItem,
    Project,
    ShotReference,
)

PNG_BYTES = bytes.fromhex(
    "89504e470d0a1a0a0000000d494844520000000100000001080600000"
    "01f15c4890000000a49444154789c6300010000050001"
    "0d0a2db40000000049454e44ae426082"
)
SECOND_PNG = PNG_BYTES.replace(b"IEND", b"IEND") + b"\x00"


@pytest.fixture()
def client():
    init_db()
    app = create_app()
    with TestClient(app) as test_client:
        yield test_client


@pytest.fixture()
def project_id(client) -> uuid.UUID:
    response = client.post(
        "/api/v1/projects",
        json={"title": f"slots-{uuid.uuid4()}", "source_prompt": "坑位测试"},
    )
    assert response.status_code == 201
    return uuid.UUID(response.json()["id"])


def _cleanup_project(project_id: uuid.UUID) -> None:
    with SessionLocal() as session:
        for ref in session.query(ShotReference).filter(
            ShotReference.project_id == project_id
        ).all():
            session.delete(ref)
        project = session.get(Project, project_id)
        if project is not None:
            session.delete(project)
        session.commit()
    root = Path(get_settings().storage_root).resolve()
    target = root / str(project_id)
    if target.is_dir():
        import shutil

        shutil.rmtree(target, ignore_errors=True)


def _cleanup_library(name: str) -> None:
    with SessionLocal() as session:
        for folder in session.query(LibraryFolder).filter(
            LibraryFolder.name == name
        ).all():
            for item in session.query(LibraryItem).filter(
                LibraryItem.folder_id == folder.id
            ).all():
                session.delete(item)
            session.flush()
            session.delete(folder)
        session.commit()


def _upload(client, project_id, slot, payload=PNG_BYTES, filename="a.png"):
    return client.post(
        f"/api/v1/projects/{project_id}/shots/1/references/{slot}/upload",
        files=[("file", (filename, io.BytesIO(payload), "image/png"))],
    )


def test_list_returns_five_fixed_slots(client, project_id):
    try:
        response = client.get(
            f"/api/v1/projects/{project_id}/shots/1/references"
        )
        assert response.status_code == 200
        slots = response.json()
        assert [entry["slot"] for entry in slots] == [
            key for key, _ in REFERENCE_SLOTS
        ]
        for entry in slots:
            assert entry["filled"] is False
            assert entry["image"] is None
    finally:
        _cleanup_project(project_id)


def test_slot_upload_overwrites_previous(client, project_id):
    try:
        first = _upload(client, project_id, "first_frame", PNG_BYTES, "v1.png")
        assert first.status_code == 200
        body = first.json()
        assert body["slot"] == "first_frame"
        assert body["filled"] is True
        first_id = body["image"]["id"]

        fetched = client.get(body["image"]["file_url"])
        assert fetched.status_code == 200
        assert fetched.content == PNG_BYTES
        assert "no-cache" in fetched.headers.get("cache-control", "")

        # 同坑位再传：旧记录与旧文件被替换
        second = _upload(client, project_id, "first_frame", SECOND_PNG, "v2.png")
        assert second.status_code == 200
        assert second.json()["image"]["id"] != first_id
        # 换图后 file_url 必须带新 ?v=，否则浏览器会显示缓存的旧图
        assert second.json()["image"]["file_url"] != body["image"]["file_url"]
        assert f"v={second.json()['image']['id'].replace('-', '')}" in second.json()["image"]["file_url"]
        assert client.get(
            f"/api/v1/projects/{project_id}/shots/1/references/first_frame/file"
        ).content == SECOND_PNG
        root = Path(get_settings().storage_root).resolve()
        slot_dir = root / str(project_id) / "shots" / "shot1" / "refs" / "first_frame"
        # 覆盖后同坑位目录只剩最新一张
        assert len(list(slot_dir.glob("*.png"))) == 1

        slots = client.get(
            f"/api/v1/projects/{project_id}/shots/1/references"
        ).json()
        by_key = {entry["slot"]: entry for entry in slots}
        assert by_key["first_frame"]["filled"] is True
        assert by_key["last_frame"]["filled"] is False

        # 文件在 项目/镜头/坑位 目录
        root = Path(get_settings().storage_root).resolve()
        slot_dir = root / str(project_id) / "shots" / "shot1" / "refs" / "first_frame"
        assert list(slot_dir.glob("*.png"))

        deleted = client.delete(
            f"/api/v1/projects/{project_id}/shots/1/references/first_frame"
        )
        assert deleted.status_code == 204
        assert not list(slot_dir.glob("*.png"))
        after = client.get(
            f"/api/v1/projects/{project_id}/shots/1/references"
        ).json()
        assert {e["slot"]: e["filled"] for e in after}["first_frame"] is False
    finally:
        _cleanup_project(project_id)


def test_import_from_library_fills_single_slot(client, project_id):
    folder_name = f"slot-lib-{uuid.uuid4().hex[:8]}"
    try:
        folder = client.post(
            "/api/v1/library/folders", json={"name": folder_name}
        )
        folder_id = folder.json()["id"]
        uploaded = client.post(
            f"/api/v1/library/folders/{folder_id}/items",
            files=[("files", ("lib.png", io.BytesIO(PNG_BYTES), "image/png"))],
        )
        library_item = uploaded.json()[0]

        imported = client.post(
            f"/api/v1/projects/{project_id}/shots/2/references/prop/from-library",
            json={"library_item_id": library_item["id"]},
        )
        assert imported.status_code == 200
        body = imported.json()
        assert body["slot"] == "prop"
        assert body["image"]["source"] == "library"
        assert body["image"]["filename"] == "lib.png"

        fetched = client.get(body["image"]["file_url"])
        assert fetched.content == PNG_BYTES

        # 导入是复制：清除坑位不影响素材库原件
        client.delete(
            f"/api/v1/projects/{project_id}/shots/2/references/prop"
        )
        assert client.get(library_item["file_url"]).status_code == 200
    finally:
        _cleanup_project(project_id)
        _cleanup_library(folder_name)


def test_unknown_slot_and_bad_input(client, project_id):
    try:
        bad = _upload(client, project_id, "not_a_slot")
        assert bad.status_code == 404

        txt = client.post(
            f"/api/v1/projects/{project_id}/shots/1/references/prop/upload",
            files=[("file", ("x.txt", io.BytesIO(b"hi"), "text/plain"))],
        )
        assert txt.status_code == 422

        missing_project = client.post(
            f"/api/v1/projects/{uuid.uuid4()}/shots/1/references/prop/upload",
            files=[("file", ("a.png", io.BytesIO(PNG_BYTES), "image/png"))],
        )
        assert missing_project.status_code == 404

        empty_delete = client.delete(
            f"/api/v1/projects/{project_id}/shots/1/references/key_frame"
        )
        assert empty_delete.status_code == 404
    finally:
        _cleanup_project(project_id)
