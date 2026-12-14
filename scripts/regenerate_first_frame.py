"""补生成某镜首帧图，并绑到 reference_slots。

用法：python scripts/regenerate_first_frame.py <project_id> <shot_number>
仅用于首帧图丢失（文件被删）后的补救。
"""

from __future__ import annotations

import sys
import time
import uuid
from pathlib import Path

from sqlalchemy import select

from ai_video.config import get_settings
from ai_video.db import SessionLocal, init_db
from ai_video.domain.enums import MediaType, ReferenceSlotStatus
from ai_video.domain.models import Artifact, Asset, ReferenceSlot, Shot
from ai_video.domain.services import create_asset
from ai_video.media.runtime import get_media_provider


def main() -> None:
    project_id = uuid.UUID(sys.argv[1])
    shot_number = int(sys.argv[2])
    init_db()
    settings = get_settings()

    with SessionLocal() as session:
        shot = session.scalar(
            select(Shot).where(
                Shot.project_id == project_id, Shot.shot_number == shot_number
            )
        )
        if shot is None:
            raise SystemExit(f"镜{shot_number} 不存在")
        board = session.scalar(
            select(Artifact)
            .where(
                Artifact.project_id == project_id,
                Artifact.artifact_type == "storyboard",
                Artifact.status != "superseded",
            )
            .order_by(Artifact.created_at.desc())
        )
        visual = ""
        if board is not None:
            for item in (board.content_json or {}).get("shots") or []:
                if int(item.get("shot_number") or 0) == shot_number:
                    visual = str(item.get("visual_description") or "").strip()
                    break
        if not visual:
            raise SystemExit("分镜里没有该镜画面描述，无法生图")
        shot_id = shot.id

    print("提示词:", visual[:100])
    root = Path(settings.storage_root).resolve()
    out_dir = root / str(project_id) / "shots" / f"shot{shot_number}" / "refs" / "first_frame"
    out_dir.mkdir(parents=True, exist_ok=True)
    out_path = out_dir / f"{uuid.uuid4().hex}.png"

    provider = get_media_provider()
    task = provider.submit_image(prompt=visual, output_path=out_path)
    print("已提交生图任务:", task)
    for _ in range(120):
        time.sleep(3)
        status = provider.poll(provider_task_id=task)
        print("  poll:", status)
        if status == "succeeded":
            break
        if status == "failed":
            raise SystemExit("生图失败")
    else:
        raise SystemExit("生图超时")
    if not out_path.exists():
        raise SystemExit(f"任务成功但文件不存在: {out_path}")

    relative = out_path.relative_to(root).as_posix()
    with SessionLocal() as session, session.begin():
        asset = create_asset(
            session,
            project_id=project_id,
            media_type=MediaType.IMAGE,
            storage_uri=relative,
            mime_type="image/png",
        )
        session.flush()
        slot = session.scalar(
            select(ReferenceSlot).where(
                ReferenceSlot.shot_id == shot_id,
                ReferenceSlot.slot_type == "first_frame",
            )
        )
        if slot is None:
            slot = ReferenceSlot(
                id=uuid.uuid4(),
                project_id=project_id,
                shot_id=shot_id,
                slot_type="first_frame",
                required=True,
            )
            session.add(slot)
        slot.selected_asset_id = asset.id
        slot.status = ReferenceSlotStatus.READY
    print(f"已绑定镜{shot_number}首帧：{relative}")


if __name__ == "__main__":
    main()