"""素材库：文件夹与图片上传，文件落 STORAGE_ROOT/_library/。"""

import logging
import uuid
from pathlib import Path
from typing import Annotated, Any

from fastapi import APIRouter, Depends, File, HTTPException, UploadFile, status
from fastapi.responses import FileResponse
from pydantic import BaseModel, ConfigDict, Field
from sqlalchemy import select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from ai_video.api.deps import get_session
from ai_video.config import get_settings
from ai_video.db import SessionLocal
from ai_video.domain.models import LibraryFolder, LibraryItem
from ai_video.domain.services import resolve_asset_file_path

logger = logging.getLogger(__name__)

router = APIRouter(prefix="/api/v1/library")
SessionDep = Annotated[Session, Depends(get_session)]

BUILTIN_FOLDERS = ("三视图", "环境", "物品", "自定义文件夹")
MAX_UPLOAD_BYTES = 20 * 1024 * 1024
_ALLOWED_MIME = {
    "image/png": ".png",
    "image/jpeg": ".jpg",
    "image/webp": ".webp",
    "image/gif": ".gif",
}


class FolderCreate(BaseModel):
    name: str = Field(min_length=1, max_length=24)


class FolderRead(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: uuid.UUID
    name: str
    builtin: bool


class ItemRead(BaseModel):
    id: uuid.UUID
    folder_id: uuid.UUID
    filename: str
    mime_type: str
    size_bytes: int
    file_url: str


class FolderWithItems(BaseModel):
    id: uuid.UUID
    name: str
    builtin: bool
    items: list[ItemRead]


def _library_dir() -> Path:
    root = Path(get_settings().storage_root).resolve()
    target = root / "_library"
    target.mkdir(parents=True, exist_ok=True)
    return target


def _seed_builtin_folders(session: Session) -> None:
    existing = set(session.scalars(select(LibraryFolder.name)))
    missing = [name for name in BUILTIN_FOLDERS if name not in existing]
    if not missing:
        return
    base = session.scalar(
        select(LibraryFolder.sort_order).order_by(LibraryFolder.sort_order.desc()).limit(1)
    )
    next_order = (base or 0) + 1
    for index, name in enumerate(missing):
        session.add(
            LibraryFolder(
                id=uuid.uuid4(), name=name, builtin=True, sort_order=next_order + index
            )
        )
    try:
        session.flush()
    except IntegrityError:
        # 并发首访时另一进程已建好同名分类。
        session.rollback()


def _folder_or_404(session: Session, folder_id: uuid.UUID) -> LibraryFolder:
    folder = session.get(LibraryFolder, folder_id)
    if folder is None:
        raise HTTPException(status_code=404, detail="文件夹不存在")
    return folder


def _item_file_path(item: LibraryItem) -> Path | None:
    return resolve_asset_file_path(get_settings().storage_root, item.storage_uri)


def _read_item(item: LibraryItem) -> dict[str, Any]:
    return {
        "id": item.id,
        "folder_id": item.folder_id,
        "filename": item.filename,
        "mime_type": item.mime_type,
        "size_bytes": item.size_bytes,
        "file_url": f"/api/v1/library/items/{item.id}/file",
    }


@router.get("", response_model=list[FolderWithItems])
def list_library(session: SessionDep):
    _seed_builtin_folders(session)
    folders = session.scalars(
        select(LibraryFolder).order_by(LibraryFolder.sort_order, LibraryFolder.created_at)
    ).all()
    items = session.scalars(
        select(LibraryItem).order_by(LibraryItem.created_at, LibraryItem.id)
    ).all()
    grouped: dict[uuid.UUID, list[dict[str, Any]]] = {}
    for item in items:
        grouped.setdefault(item.folder_id, []).append(_read_item(item))
    return [
        {
            "id": folder.id,
            "name": folder.name,
            "builtin": folder.builtin,
            "items": grouped.get(folder.id, []),
        }
        for folder in folders
    ]


@router.post(
    "/folders",
    response_model=FolderRead,
    status_code=status.HTTP_201_CREATED,
)
def create_folder(payload: FolderCreate, session: SessionDep):
    name = payload.name.strip()
    if not name:
        raise HTTPException(status_code=422, detail="文件夹名称不能为空")
    exists = session.scalar(select(LibraryFolder).where(LibraryFolder.name == name))
    if exists is not None:
        raise HTTPException(status_code=409, detail="已有同名文件夹")
    top = session.scalar(
        select(LibraryFolder.sort_order).order_by(LibraryFolder.sort_order.desc()).limit(1)
    )
    folder = LibraryFolder(
        id=uuid.uuid4(), name=name, builtin=False, sort_order=(top or 0) + 1
    )
    session.add(folder)
    try:
        session.flush()
    except IntegrityError:
        session.rollback()
        raise HTTPException(status_code=409, detail="已有同名文件夹") from None
    session.refresh(folder)
    return folder


@router.delete(
    "/folders/{folder_id}",
    status_code=status.HTTP_204_NO_CONTENT,
)
def delete_folder(folder_id: uuid.UUID, session: SessionDep):
    folder = _folder_or_404(session, folder_id)
    if folder.builtin:
        raise HTTPException(status_code=409, detail="内置分类不能删除")
    library_dir = _library_dir()
    for item in session.scalars(
        select(LibraryItem).where(LibraryItem.folder_id == folder.id)
    ).all():
        _discard_item_file(item, library_dir)
        session.delete(item)
    # 没有 relationship 声明，删除顺序需手动 flush 保证子行先走。
    session.flush()
    session.delete(folder)


def _discard_item_file(item: LibraryItem, library_dir: Path) -> None:
    path = _item_file_path(item)
    if path is None:
        return
    try:
        if path.is_relative_to(library_dir.resolve()):
            path.unlink(missing_ok=True)
    except OSError:
        logger.warning("素材文件删除失败: %s", path)


@router.post(
    "/folders/{folder_id}/items",
    response_model=list[ItemRead],
    status_code=status.HTTP_201_CREATED,
)
async def upload_items(
    folder_id: uuid.UUID,
    session: SessionDep,
    files: Annotated[list[UploadFile], File()],
):
    _folder_or_404(session, folder_id)
    if not files:
        raise HTTPException(status_code=422, detail="没有收到文件")
    library_dir = _library_dir()
    created: list[LibraryItem] = []
    for upload in files:
        data = await upload.read()
        if not data:
            raise HTTPException(status_code=422, detail="空文件")
        if len(data) > MAX_UPLOAD_BYTES:
            raise HTTPException(status_code=413, detail="单张图片不能超过 20MB")
        mime = (upload.content_type or "").lower()
        extension = _ALLOWED_MIME.get(mime)
        if extension is None:
            raise HTTPException(
                status_code=422,
                detail=f"不支持的图片类型：{upload.content_type or '未知'}（仅 png/jpeg/webp/gif）",
            )
        item = LibraryItem(
            id=uuid.uuid4(),
            folder_id=folder_id,
            filename=(upload.filename or "image")[:255],
            mime_type=mime,
            storage_uri=f"_library/{uuid.uuid4().hex}{extension}",
            size_bytes=len(data),
        )
        target = library_dir / Path(item.storage_uri).name
        target.write_bytes(data)
        session.add(item)
        created.append(item)
    session.flush()
    return [_read_item(item) for item in created]


@router.get("/items/{item_id}/file")
def read_item_file(item_id: uuid.UUID):
    """手动管 session：响应发出前释放连接，避免流式下载期间挂住。"""
    with SessionLocal() as session:
        item = session.get(LibraryItem, item_id)
        if item is None:
            raise HTTPException(status_code=404, detail="素材不存在")
        path = _item_file_path(item)
        mime_type = item.mime_type
    if path is None:
        raise HTTPException(status_code=404, detail="素材文件不存在")
    return FileResponse(path, media_type=mime_type)


@router.delete(
    "/items/{item_id}",
    status_code=status.HTTP_204_NO_CONTENT,
)
def delete_item(item_id: uuid.UUID, session: SessionDep):
    item = session.get(LibraryItem, item_id)
    if item is None:
        raise HTTPException(status_code=404, detail="素材不存在")
    _discard_item_file(item, _library_dir())
    session.delete(item)
