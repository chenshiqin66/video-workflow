"""分镜页参考图固定坑位。

坑位：三视图/首帧/尾帧/关键帧/物品，每镜每坑位最多一张，文件按
项目/镜号/坑位 归档，作为生视频接口参数。
生视频由工作流闸门控制，接口在 routes.py 的 trigger-video。
"""

import logging
import uuid
from pathlib import Path
from typing import Annotated, Any

from fastapi import APIRouter, Depends, File, HTTPException, UploadFile, status
from fastapi.responses import FileResponse
from pydantic import BaseModel
from sqlalchemy import select
from sqlalchemy.orm import Session

from ai_video.api.deps import get_session
from ai_video.config import get_settings
from ai_video.db import SessionLocal
from ai_video.domain.models import LibraryItem, Project, Shot, ShotReference
from ai_video.domain.services import resolve_asset_file_path

logger = logging.getLogger(__name__)

router = APIRouter(prefix="/api/v1")
SessionDep = Annotated[Session, Depends(get_session)]

MAX_UPLOAD_BYTES = 20 * 1024 * 1024
_ALLOWED_MIME = {
    "image/png": ".png",
    "image/jpeg": ".jpg",
    "image/webp": ".webp",
    "image/gif": ".gif",
}

# 固定坑位：顺序即前端展示顺序，值作为生视频接口参数名。
REFERENCE_SLOTS: tuple[tuple[str, str], ...] = (
    ("three_view", "三视图"),
    ("first_frame", "首帧"),
    ("last_frame", "尾帧"),
    ("key_frame", "关键帧"),
    ("prop", "物品"),
)
SLOT_KEYS = {key for key, _ in REFERENCE_SLOTS}


class SlotImageRead(BaseModel):
    id: uuid.UUID
    filename: str
    mime_type: str
    size_bytes: int
    source: str
    file_url: str


class SlotRead(BaseModel):
    slot: str
    label: str
    filled: bool
    image: SlotImageRead | None = None


def _refs_dir(project_id: uuid.UUID, shot_number: int, slot: str) -> Path:
    root = Path(get_settings().storage_root).resolve()
    target = root / str(project_id) / "shots" / f"shot{shot_number}" / "refs" / slot
    target.mkdir(parents=True, exist_ok=True)
    return target


def _project_or_404(session: Session, project_id: uuid.UUID) -> Project:
    project = session.get(Project, project_id)
    if project is None or project.deleted_at is not None:
        raise HTTPException(status_code=404, detail="项目不存在")
    return project


def _slot_or_400(slot: str) -> None:
    if slot not in SLOT_KEYS:
        raise HTTPException(status_code=404, detail="未知坑位")


def _read_image(item: ShotReference) -> dict[str, Any]:
    return {
        "id": item.id,
        "filename": item.filename,
        "mime_type": item.mime_type,
        "size_bytes": item.size_bytes,
        "source": item.source,
        # ?v=图片id：坑位覆盖后 id 变化，URL 随之变化，绕开浏览器对同路径旧图的缓存。
        "file_url": (
            f"/api/v1/projects/{item.project_id}/shots/{item.shot_number}"
            f"/references/{item.slot}/file?v={item.id.hex}"
        ),
    }


def _get_slot_item(
    session: Session, project_id: uuid.UUID, shot_number: int, slot: str
) -> ShotReference | None:
    return session.scalar(
        select(ShotReference).where(
            ShotReference.project_id == project_id,
            ShotReference.shot_number == shot_number,
            ShotReference.slot == slot,
        )
    )


def _shot_exists(session: Session, project_id: uuid.UUID, shot_number: int) -> bool:
    """分镜可能还没物化成 Shot 行，允许 1..MAX 的镜号。"""
    row = session.scalar(
        select(Shot).where(
            Shot.project_id == project_id, Shot.shot_number == shot_number
        )
    )
    if row is not None:
        return True
    return 1 <= shot_number <= get_settings().max_shots_per_project


def _clear_slot_file(session: Session, item: ShotReference) -> None:
    path = resolve_asset_file_path(get_settings().storage_root, item.storage_uri)
    if path is not None:
        try:
            path.unlink(missing_ok=True)
        except OSError:
            logger.warning("参考图文件删除失败: %s", path)
    session.delete(item)


def _store_image(
    session: Session,
    *,
    project_id: uuid.UUID,
    shot_number: int,
    slot: str,
    filename: str,
    mime_type: str,
    data: bytes,
    source: str,
    library_item_id: uuid.UUID | None = None,
) -> ShotReference:
    existing = _get_slot_item(session, project_id, shot_number, slot)
    if existing is not None:
        _clear_slot_file(session, existing)
        session.flush()
    extension = _ALLOWED_MIME.get(mime_type) or Path(filename).suffix or ".png"
    item = ShotReference(
        id=uuid.uuid4(),
        project_id=project_id,
        shot_number=shot_number,
        slot=slot,
        filename=filename[:255],
        mime_type=mime_type,
        storage_uri=(
            f"{project_id}/shots/shot{shot_number}/refs/{slot}/"
            f"{uuid.uuid4().hex}{extension}"
        ),
        size_bytes=len(data),
        source=source,
        library_item_id=library_item_id,
    )
    target = _refs_dir(project_id, shot_number, slot) / Path(item.storage_uri).name
    target.write_bytes(data)
    session.add(item)
    session.flush()
    return item


@router.get(
    "/projects/{project_id}/shots/{shot_number}/references",
    response_model=list[SlotRead],
)
def list_shot_references(
    project_id: uuid.UUID, shot_number: int, session: SessionDep
):
    _project_or_404(session, project_id)
    stored = {
        item.slot: item
        for item in session.scalars(
            select(ShotReference).where(
                ShotReference.project_id == project_id,
                ShotReference.shot_number == shot_number,
            )
        ).all()
    }
    result: list[dict[str, Any]] = []
    for key, label in REFERENCE_SLOTS:
        item = stored.get(key)
        result.append(
            {
                "slot": key,
                "label": label,
                "filled": item is not None,
                "image": _read_image(item) if item is not None else None,
            }
        )
    return result


@router.post(
    "/projects/{project_id}/shots/{shot_number}/references/{slot}/upload",
    response_model=SlotRead,
)
async def upload_slot_reference(
    project_id: uuid.UUID,
    shot_number: int,
    slot: str,
    session: SessionDep,
    file: Annotated[UploadFile, File()],
):
    _project_or_404(session, project_id)
    _slot_or_400(slot)
    if not _shot_exists(session, project_id, shot_number):
        raise HTTPException(status_code=404, detail="镜头不存在")
    data = await file.read()
    if not data:
        raise HTTPException(status_code=422, detail="空文件")
    if len(data) > MAX_UPLOAD_BYTES:
        raise HTTPException(status_code=413, detail="单张图片不能超过 20MB")
    mime = (file.content_type or "").lower()
    if mime not in _ALLOWED_MIME:
        raise HTTPException(
            status_code=422,
            detail=f"不支持的图片类型：{file.content_type or '未知'}（仅 png/jpeg/webp/gif）",
        )
    item = _store_image(
        session,
        project_id=project_id,
        shot_number=shot_number,
        slot=slot,
        filename=file.filename or "image",
        mime_type=mime,
        data=data,
        source="upload",
    )
    return {
        "slot": slot,
        "label": dict(REFERENCE_SLOTS)[slot],
        "filled": True,
        "image": _read_image(item),
    }


class ImportSlotFromLibrary(BaseModel):
    library_item_id: uuid.UUID


@router.post(
    "/projects/{project_id}/shots/{shot_number}/references/{slot}/from-library",
    response_model=SlotRead,
)
def import_slot_from_library(
    project_id: uuid.UUID,
    shot_number: int,
    slot: str,
    payload: ImportSlotFromLibrary,
    session: SessionDep,
):
    _project_or_404(session, project_id)
    _slot_or_400(slot)
    if not _shot_exists(session, project_id, shot_number):
        raise HTTPException(status_code=404, detail="镜头不存在")
    library_item = session.get(LibraryItem, payload.library_item_id)
    if library_item is None:
        raise HTTPException(status_code=404, detail="素材不存在")
    source_path = resolve_asset_file_path(
        get_settings().storage_root, library_item.storage_uri
    )
    if source_path is None:
        raise HTTPException(status_code=404, detail="素材文件不存在")
    item = _store_image(
        session,
        project_id=project_id,
        shot_number=shot_number,
        slot=slot,
        filename=library_item.filename,
        mime_type=library_item.mime_type,
        data=source_path.read_bytes(),
        source="library",
        library_item_id=library_item.id,
    )
    return {
        "slot": slot,
        "label": dict(REFERENCE_SLOTS)[slot],
        "filled": True,
        "image": _read_image(item),
    }


@router.get(
    "/projects/{project_id}/shots/{shot_number}/references/{slot}/file"
)
def read_slot_reference_file(
    project_id: uuid.UUID,
    shot_number: int,
    slot: str,
):
    """手动管 session：响应发出前释放连接，避免流式下载期间挂住。"""
    _slot_or_400(slot)
    with SessionLocal() as session:
        item = _get_slot_item(session, project_id, shot_number, slot)
        if item is None:
            raise HTTPException(status_code=404, detail="参考图不存在")
        path = resolve_asset_file_path(get_settings().storage_root, item.storage_uri)
        mime_type = item.mime_type
    if path is None:
        raise HTTPException(status_code=404, detail="参考图文件不存在")
    return FileResponse(
        path,
        media_type=mime_type,
        headers={"Cache-Control": "no-cache"},
    )


@router.delete(
    "/projects/{project_id}/shots/{shot_number}/references/{slot}",
    status_code=status.HTTP_204_NO_CONTENT,
)
def delete_slot_reference(
    project_id: uuid.UUID,
    shot_number: int,
    slot: str,
    session: SessionDep,
):
    _slot_or_400(slot)
    item = _get_slot_item(session, project_id, shot_number, slot)
    if item is None:
        raise HTTPException(status_code=404, detail="参考图不存在")
    _clear_slot_file(session, item)
