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
from ai_video.domain.enums import MediaType, ReferenceSlotStatus, ShotStatus
from ai_video.domain.models import Asset, LibraryItem, Project, ReferenceSlot, Shot
from ai_video.domain.services import create_asset, resolve_asset_file_path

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


def _read_image(shot: Shot, slot: ReferenceSlot, asset: Asset) -> dict[str, Any]:
    return {
        "id": asset.id,
        "filename": Path(asset.storage_uri).name,
        "mime_type": asset.mime_type or "image/png",
        "size_bytes": 0,
        "source": "slot",
        # ?v=资产id：坑位覆盖后资产变化，URL 随之变化，绕开浏览器缓存。
        "file_url": (
            f"/api/v1/projects/{shot.project_id}/shots/{shot.shot_number}"
            f"/references/{slot.slot_type}/file?v={asset.id.hex}"
        ),
    }


def _get_shot(
    session: Session, project_id: uuid.UUID, shot_number: int
) -> Shot | None:
    return session.scalar(
        select(Shot).where(
            Shot.project_id == project_id, Shot.shot_number == shot_number
        )
    )


def _ensure_shot(
    session: Session, project_id: uuid.UUID, shot_number: int
) -> Shot:
    """取镜头，没有就建一条 pending 占位镜，供坑位挂图。"""
    shot = _get_shot(session, project_id, shot_number)
    if shot is not None:
        return shot
    if not 1 <= shot_number <= get_settings().max_shots_per_project:
        raise HTTPException(status_code=404, detail="镜头不存在")
    shot = Shot(
        id=uuid.uuid4(),
        project_id=project_id,
        shot_number=shot_number,
        status=ShotStatus.PENDING,
        sort_order=shot_number,
    )
    session.add(shot)
    session.flush()
    return shot


def _get_slot(
    session: Session, shot_id: uuid.UUID, slot: str
) -> ReferenceSlot | None:
    return session.scalar(
        select(ReferenceSlot).where(
            ReferenceSlot.shot_id == shot_id,
            ReferenceSlot.slot_type == slot,
        )
    )


def _slot_asset(session: Session, slot: ReferenceSlot | None) -> Asset | None:
    if slot is None or slot.selected_asset_id is None:
        return None
    return session.get(Asset, slot.selected_asset_id)


def _clear_slot(session: Session, slot: ReferenceSlot, shot: Shot) -> None:
    """清空坑位：删资产文件与 Asset 行，坑位置回 missing。"""
    asset = _slot_asset(session, slot)
    if asset is not None:
        path = resolve_asset_file_path(get_settings().storage_root, asset.storage_uri)
        if path is not None:
            try:
                path.unlink(missing_ok=True)
            except OSError:
                logger.warning("参考图文件删除失败: %s", path)
        session.delete(asset)
    slot.selected_asset_id = None
    slot.status = ReferenceSlotStatus.MISSING
    session.flush()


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
) -> tuple[Shot, ReferenceSlot, Asset]:
    """写图：落文件 → 建 Asset → 绑到 reference_slots。"""
    shot = _ensure_shot(session, project_id, shot_number)
    existing = _get_slot(session, shot.id, slot)
    if existing is not None and existing.selected_asset_id is not None:
        _clear_slot(session, existing, shot)

    extension = _ALLOWED_MIME.get(mime_type) or Path(filename).suffix or ".png"
    relative = (
        f"{project_id}/shots/shot{shot_number}/refs/{slot}/"
        f"{uuid.uuid4().hex}{extension}"
    )
    target = _refs_dir(project_id, shot_number, slot) / Path(relative).name
    target.write_bytes(data)

    asset = create_asset(
        session,
        project_id=project_id,
        media_type=MediaType.IMAGE,
        storage_uri=relative,
        mime_type=mime_type,
    )
    session.flush()

    if existing is None:
        existing = ReferenceSlot(
            id=uuid.uuid4(),
            project_id=project_id,
            shot_id=shot.id,
            slot_type=slot,
            required=True,
        )
        session.add(existing)
    existing.selected_asset_id = asset.id
    existing.status = ReferenceSlotStatus.READY
    session.flush()
    return shot, existing, asset


@router.get(
    "/projects/{project_id}/shots/{shot_number}/references",
    response_model=list[SlotRead],
)
def list_shot_references(
    project_id: uuid.UUID, shot_number: int, session: SessionDep
):
    _project_or_404(session, project_id)
    shot = _get_shot(session, project_id, shot_number)
    stored: dict[str, tuple[ReferenceSlot, Asset]] = {}
    if shot is not None:
        for slot in session.scalars(
            select(ReferenceSlot).where(ReferenceSlot.shot_id == shot.id)
        ):
            asset = _slot_asset(session, slot)
            if asset is not None:
                stored[slot.slot_type] = (slot, asset)
    result: list[dict[str, Any]] = []
    for key, label in REFERENCE_SLOTS:
        hit = stored.get(key)
        result.append(
            {
                "slot": key,
                "label": label,
                "filled": hit is not None,
                "image": _read_image(shot, hit[0], hit[1]) if hit else None,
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
    shot, slot_row, asset = _store_image(
        session,
        project_id=project_id,
        shot_number=shot_number,
        slot=slot,
        filename=file.filename or "image",
        mime_type=mime,
        data=data,
        source="upload",
    )
    session.commit()
    return {
        "slot": slot,
        "label": dict(REFERENCE_SLOTS)[slot],
        "filled": True,
        "image": _read_image(shot, slot_row, asset),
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
    library_item = session.get(LibraryItem, payload.library_item_id)
    if library_item is None:
        raise HTTPException(status_code=404, detail="素材不存在")
    source_path = resolve_asset_file_path(
        get_settings().storage_root, library_item.storage_uri
    )
    if source_path is None:
        raise HTTPException(status_code=404, detail="素材文件不存在")
    shot, slot_row, asset = _store_image(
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
    session.commit()
    return {
        "slot": slot,
        "label": dict(REFERENCE_SLOTS)[slot],
        "filled": True,
        "image": _read_image(shot, slot_row, asset),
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
        shot = _get_shot(session, project_id, shot_number)
        if shot is None:
            raise HTTPException(status_code=404, detail="参考图不存在")
        slot_row = _get_slot(session, shot.id, slot)
        asset = _slot_asset(session, slot_row)
        if asset is None:
            raise HTTPException(status_code=404, detail="参考图不存在")
        path = resolve_asset_file_path(get_settings().storage_root, asset.storage_uri)
        mime_type = asset.mime_type or "image/png"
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
    shot = _get_shot(session, project_id, shot_number)
    slot_row = _get_slot(session, shot.id, slot) if shot is not None else None
    if shot is None or slot_row is None or slot_row.selected_asset_id is None:
        raise HTTPException(status_code=404, detail="参考图不存在")
    _clear_slot(session, slot_row, shot)
    session.commit()
