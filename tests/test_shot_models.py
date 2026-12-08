from ai_video.db import Base, SessionLocal, get_engine
from ai_video.domain.enums import MediaType, ReferenceSlotStatus, ShotStatus
from ai_video.domain.models import Asset, Project, ReferenceSlot, Shot
from ai_video.domain.schemas import AssetRead, ReferenceSlotRead, ShotRead


def test_shot_slot_asset_persist():
    # db 模块导出 get_engine()，没有模块级 engine。
    engine = get_engine()
    Base.metadata.create_all(bind=engine)
    with SessionLocal() as session:
        project = Project(title="t", source_prompt="p")
        session.add(project)
        session.flush()
        shot = Shot(
            project_id=project.id,
            shot_number=1,
            visual_description="晨光中的猫",
            duration_seconds=3.0,
            status=ShotStatus.PENDING,
            sort_order=1,
        )
        session.add(shot)
        session.flush()
        slot = ReferenceSlot(
            project_id=project.id,
            shot_id=shot.id,
            slot_type="first_frame",
            required=True,
            status=ReferenceSlotStatus.MISSING,
        )
        asset = Asset(
            project_id=project.id,
            media_type=MediaType.IMAGE,
            storage_uri="storage/x.png",
        )
        session.add_all([slot, asset])
        session.commit()
        assert ShotRead.model_validate(shot).shot_number == 1
        assert ReferenceSlotRead.model_validate(slot).slot_type == "first_frame"
        assert AssetRead.model_validate(asset).media_type == MediaType.IMAGE
