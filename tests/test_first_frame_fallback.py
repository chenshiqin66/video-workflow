"""删掉首帧图后，checkpoint 里旧的 first_frame_asset_id 失效，
取首帧应回退到 reference_slots 当前绑定的图，而不是直接报错。
"""

import uuid

import pytest
from sqlalchemy import select

from ai_video.config import get_settings
from ai_video.db import SessionLocal, init_db
from ai_video.domain.enums import MediaType, ReferenceSlotStatus
from ai_video.domain.models import Asset, Project, ReferenceSlot, Shot
from ai_video.domain.services import create_asset, create_project, delete_project_tree
from ai_video.workflow.nodes import WorkflowNodes


@pytest.fixture()
def env(monkeypatch, tmp_path):
    monkeypatch.setenv("MEDIA_MODE", "mock")
    get_settings.cache_clear()
    yield str(tmp_path)
    get_settings.cache_clear()


def test_first_frame_falls_back_to_slot_asset(env):
    init_db()
    project_id = None
    try:
        with SessionLocal() as session, session.begin():
            project = create_project(
                session, title="ff-fallback", source_prompt=f"回退-{uuid.uuid4()}"
            )
            session.flush()
            project_id = project.id
            shot = Shot(
                id=uuid.uuid4(),
                project_id=project_id,
                shot_number=1,
                sort_order=1,
            )
            session.add(shot)
            session.flush()
            # 旧图（会被删除）
            old_asset = create_asset(
                session,
                project_id=project_id,
                media_type=MediaType.IMAGE,
                storage_uri="x/old.png",
                mime_type="image/png",
            )
            session.flush()
            slot = ReferenceSlot(
                id=uuid.uuid4(),
                project_id=project_id,
                shot_id=shot.id,
                slot_type="first_frame",
                required=True,
                status=ReferenceSlotStatus.READY,
                selected_asset_id=old_asset.id,
            )
            session.add(slot)
            session.flush()
            shot_id = shot.id
            old_asset_id = old_asset.id

        nodes = WorkflowNodes(session_factory=SessionLocal, storage_root=env)
        # checkpoint 里仍指向已删除的旧 id
        state = {
            "project_id": str(project_id),
            "workflow_run_id": str(uuid.uuid4()),
            "shot_id": str(shot_id),
            "first_frame_asset_id": str(old_asset_id),
        }

        with SessionLocal() as session, session.begin():
            # 模拟"删图 + 重新上传"：删旧资产，槽位绑新图
            session.delete(session.get(Asset, old_asset_id))
            session.flush()
            new_asset = create_asset(
                session,
                project_id=project_id,
                media_type=MediaType.IMAGE,
                storage_uri="x/new.png",
                mime_type="image/png",
            )
            session.flush()
            slot = session.scalar(
                select(ReferenceSlot).where(ReferenceSlot.shot_id == shot_id)
            )
            slot.selected_asset_id = new_asset.id
            new_asset_id = new_asset.id

        with SessionLocal() as session:
            asset = nodes._first_frame_asset(session, state, project_id)
            assert asset.id == new_asset_id
    finally:
        if project_id is not None:
            with SessionLocal() as session, session.begin():
                delete_project_tree(session, project_id)


def test_first_frame_raises_when_slot_empty(env):
    init_db()
    project_id = None
    try:
        with SessionLocal() as session, session.begin():
            project = create_project(
                session, title="ff-empty", source_prompt=f"空坑-{uuid.uuid4()}"
            )
            session.flush()
            project_id = project.id
            shot = Shot(
                id=uuid.uuid4(), project_id=project_id, shot_number=1, sort_order=1
            )
            session.add(shot)
            session.flush()
            shot_id = shot.id

        nodes = WorkflowNodes(session_factory=SessionLocal, storage_root=env)
        state = {
            "project_id": str(project_id),
            "workflow_run_id": str(uuid.uuid4()),
            "shot_id": str(shot_id),
            "first_frame_asset_id": str(uuid.uuid4()),
        }
        with SessionLocal() as session:
            with pytest.raises(ValueError, match="首帧图缺失"):
                nodes._first_frame_asset(session, state, project_id)
    finally:
        if project_id is not None:
            with SessionLocal() as session, session.begin():
                delete_project_tree(session, project_id)