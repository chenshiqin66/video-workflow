"""一次性迁移：shot_references(手动坑位) → reference_slots(工作流坑位)。

规则（用户已确认）：
- 只迁"项目未删 + shots 有对应行 + 该槽位没有 AI 图"的
- 同一镜同槽位若已有 AI 图 → 跳过（保留 AI）
- 无 Shot 行 / 项目已删 → 跳过
- 迁移前把 shot_references 备份到 shot_references_backup

默认 dry-run；加 --apply 才真正写入。
"""

from __future__ import annotations

import argparse
import uuid
from datetime import datetime, timezone
from pathlib import Path

from sqlalchemy import select, text

from ai_video.db import SessionLocal, init_db
from ai_video.domain.enums import MediaType, ReferenceSlotStatus, ShotStatus
from ai_video.domain.models import Asset, Project, ReferenceSlot, Shot, ShotReference


# 只给这些项目自动建占位镜（用户指定：贾宝玉）。其余无 Shot 行仍跳过。
PLACEHOLDER_PROJECTS = {"7376cb14-182d-44e4-b2ec-1232b5e6b842"}


def item_allow_placeholder(ref: ShotReference) -> bool:
    return str(ref.project_id) in PLACEHOLDER_PROJECTS


def plan(session) -> tuple[list[dict], list[str]]:
    todo: list[dict] = []
    skipped: list[str] = []
    rows = session.scalars(
        select(ShotReference).order_by(
            ShotReference.project_id, ShotReference.shot_number, ShotReference.slot
        )
    ).all()
    for ref in rows:
        tag = f"{str(ref.project_id)[:8]} 镜{ref.shot_number} {ref.slot}"
        project = session.get(Project, ref.project_id)
        if project is None or project.deleted_at is not None:
            skipped.append(f"{tag}: 项目已删除")
            continue
        shot = session.scalar(
            select(Shot).where(
                Shot.project_id == ref.project_id,
                Shot.shot_number == ref.shot_number,
            )
        )
        if shot is None:
            if item_allow_placeholder(ref):
                todo.append({"ref": ref, "shot_id": None, "existing_slot": None})
                continue
            skipped.append(f"{tag}: 无 Shot 行")
            continue
        slot = session.scalar(
            select(ReferenceSlot).where(
                ReferenceSlot.shot_id == shot.id,
                ReferenceSlot.slot_type == ref.slot,
            )
        )
        if slot is not None and slot.selected_asset_id is not None:
            skipped.append(f"{tag}: 已有 AI 图，保留")
            continue
        todo.append(
            {
                "ref": ref,
                "shot_id": shot.id,
                "existing_slot": slot,
            }
        )
    return todo, skipped


def apply(session, todo: list[dict]) -> int:
    done = 0
    placeholder_cache: dict[tuple[uuid.UUID, int], uuid.UUID] = {}
    for item in todo:
        ref: ShotReference = item["ref"]
        if item["shot_id"] is None:
            key = (ref.project_id, ref.shot_number)
            cached = placeholder_cache.get(key)
            if cached is not None:
                item["shot_id"] = cached
            else:
                # 同一镜号只建一次占位镜（pending），供后续工作流复用。
                placeholder = Shot(
                    id=uuid.uuid4(),
                    project_id=ref.project_id,
                    shot_number=ref.shot_number,
                    status=ShotStatus.PENDING,
                    sort_order=ref.shot_number,
                )
                session.add(placeholder)
                session.flush()
                placeholder_cache[key] = placeholder.id
                item["shot_id"] = placeholder.id
        asset = Asset(
            id=uuid.uuid4(),
            project_id=ref.project_id,
            media_type=MediaType.IMAGE,
            storage_uri=ref.storage_uri,
            mime_type=ref.mime_type,
        )
        session.add(asset)
        session.flush()

        slot: ReferenceSlot | None = item["existing_slot"]
        if slot is None:
            slot = ReferenceSlot(
                id=uuid.uuid4(),
                project_id=ref.project_id,
                shot_id=item["shot_id"],
                slot_type=ref.slot,
                required=True,
            )
            session.add(slot)
        slot.selected_asset_id = asset.id
        slot.status = ReferenceSlotStatus.READY
        slot.updated_at = datetime.now(timezone.utc)
        session.flush()
        done += 1
    return done


def main() -> None:
    parser = argparse.ArgumentParser()
    parser.add_argument("--apply", action="store_true", help="真正写入（默认只演练）")
    args = parser.parse_args()

    init_db()
    with SessionLocal() as session:
        todo, skipped = plan(session)
        print(f"可迁移 {len(todo)} 张，跳过 {len(skipped)} 张")
        for item in todo:
            ref = item["ref"]
            print(f"  迁移 {str(ref.project_id)[:8]} 镜{ref.shot_number} {ref.slot}")
        for line in skipped:
            print(f"  跳过 {line}")

        if not args.apply:
            print("\n(dry-run，未写入。加 --apply 执行)")
            return

        # 备份
        session.execute(
            text(
                "drop table if exists shot_references_backup;"
                "create table shot_references_backup as "
                "select * from shot_references;"
            )
        )
        done = apply(session, todo)
        session.commit()
        print(f"\n已迁移 {done} 张，已备份到 shot_references_backup")


if __name__ == "__main__":
    main()