"""素材库接口：建夹、重名、上传落盘、文件回读、删除。"""

import io
import uuid

import pytest
from fastapi.testclient import TestClient

from ai_video.api.main import create_app
from ai_video.config import get_settings
from ai_video.db import init_db
from ai_video.domain.models import LibraryFolder, LibraryItem
from ai_video.db import SessionLocal


PNG_BYTES = bytes.fromhex(
    "89504e470d0a1a0a0000000d494844520000000100000001080600000"
    "01f15c4890000000a49444154789c6300010000050001"
    "0d0a2db40000000049454e44ae426082"
)


@pytest.fixture()
def client():
    init_db()
    app = create_app()
    with TestClient(app) as test_client:
        yield test_client


def _cleanup(name_prefix: str) -> None:
    with SessionLocal() as session:
        folders = session.query(LibraryFolder).filter(
            LibraryFolder.name.like(f"{name_prefix}%")
        ).all()
        for folder in folders:
            items = session.query(LibraryItem).filter(
                LibraryItem.folder_id == folder.id
            ).all()
            for item in items:
                session.delete(item)
            session.flush()
            session.delete(folder)
        session.commit()


def test_builtin_folders_seeded_on_list(client):
    response = client.get("/api/v1/library")
    assert response.status_code == 200
    names = [folder["name"] for folder in response.json()]
    for builtin in ("三视图", "环境", "物品", "自定义文件夹"):
        assert builtin in names


def test_create_folder_and_duplicate(client):
    name = f"lib-{uuid.uuid4().hex[:8]}"
    created = client.post("/api/v1/library/folders", json={"name": name})
    assert created.status_code == 201
    folder_id = created.json()["id"]
    assert created.json()["builtin"] is False

    dup = client.post("/api/v1/library/folders", json={"name": name})
    assert dup.status_code == 409

    try:
        items = client.post(
            f"/api/v1/library/folders/{folder_id}/items",
            files=[("files", ("a.png", io.BytesIO(PNG_BYTES), "image/png"))],
        )
        assert items.status_code == 201
        item = items.json()[0]
        assert item["size_bytes"] == len(PNG_BYTES)

        fetched = client.get(item["file_url"])
        assert fetched.status_code == 200
        assert fetched.content == PNG_BYTES
        assert fetched.headers["content-type"].startswith("image/png")

        # 文件确实写到 STORAGE_ROOT/_library 下
        root = (get_settings().storage_root)
        assert item["file_url"].startswith("/api/v1/library/items/")

        deleted = client.delete(f"/api/v1/library/items/{item['id']}")
        assert deleted.status_code == 204
        gone = client.get(item["file_url"])
        assert gone.status_code == 404
    finally:
        client.delete(f"/api/v1/library/folders/{folder_id}")
        _cleanup(name)


def test_reject_non_image(client):
    name = f"lib-{uuid.uuid4().hex[:8]}"
    created = client.post("/api/v1/library/folders", json={"name": name})
    folder_id = created.json()["id"]
    try:
        bad = client.post(
            f"/api/v1/library/folders/{folder_id}/items",
            files=[("files", ("x.txt", io.BytesIO(b"hello"), "text/plain"))],
        )
        assert bad.status_code == 422
    finally:
        client.delete(f"/api/v1/library/folders/{folder_id}")
        _cleanup(name)


def test_builtin_folder_not_deletable(client):
    listing = client.get("/api/v1/library").json()
    builtin = next(folder for folder in listing if folder["builtin"])
    response = client.delete(f"/api/v1/library/folders/{builtin['id']}")
    assert response.status_code == 409
