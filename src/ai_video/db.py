from collections.abc import Generator

from sqlalchemy import create_engine, text
from sqlalchemy.engine import Engine
from sqlalchemy.orm import DeclarativeBase, Session, sessionmaker

from ai_video.config import get_settings


class Base(DeclarativeBase):
    pass


_engine = None
SessionLocal = sessionmaker(autoflush=False, autocommit=False)


def get_engine():
    global _engine
    if _engine is None:
        _engine = create_engine(get_settings().database_url, pool_pre_ping=True, connect_args={'connect_timeout': 10})
        SessionLocal.configure(bind=_engine)
    return _engine


def init_db() -> None:
    from ai_video.domain import models  # noqa: F401

    engine = get_engine()
    Base.metadata.create_all(bind=engine)
    ensure_schema(engine)


def ensure_schema(engine: Engine | None = None) -> None:
    """为 create_all 无法迁移的现有 PostgreSQL 表补齐必要索引。"""
    target_engine = engine or get_engine()
    if target_engine.dialect.name != "postgresql":
        return

    with target_engine.begin() as connection:
        connection.execute(
            text(
                "CREATE UNIQUE INDEX IF NOT EXISTS "
                "uq_artifacts_created_by_task_id "
                "ON artifacts (created_by_task_id)"
            )
        )
        connection.execute(
            text(
                "CREATE UNIQUE INDEX IF NOT EXISTS "
                "uq_reference_slots_shot_id_slot_type "
                "ON reference_slots (shot_id, slot_type)"
            )
        )
        connection.execute(
            text(
                "CREATE UNIQUE INDEX IF NOT EXISTS "
                "uq_shots_project_id_shot_number "
                "ON shots (project_id, shot_number)"
            )
        )
        # create_all 不会放宽已有 varchar；awaiting_shot_review 长度为 20。
        connection.execute(
            text("ALTER TABLE projects ALTER COLUMN status TYPE VARCHAR(32)")
        )
        connection.execute(
            text(
                "ALTER TABLE workflow_runs ALTER COLUMN status TYPE VARCHAR(32)"
            )
        )
        connection.execute(
            text(
                "ALTER TABLE shots ADD COLUMN IF NOT EXISTS audio_status VARCHAR(32) "
                "DEFAULT 'pending'"
            )
        )
        connection.execute(
            text("ALTER TABLE shots ADD COLUMN IF NOT EXISTS audio_asset_id UUID")
        )
        # create_all 不会放宽已有 varchar；composition 长度为 11。
        connection.execute(
            text("ALTER TABLE assets ALTER COLUMN media_type TYPE VARCHAR(32)")
        )
        connection.execute(
            text(
                "ALTER TABLE projects ADD COLUMN IF NOT EXISTS "
                "deleted_at TIMESTAMPTZ"
            )
        )
        connection.execute(
            text(
                "ALTER TABLE workflow_runs ADD COLUMN IF NOT EXISTS "
                "heartbeat_at TIMESTAMPTZ"
            )
        )
        # 参考图坑位化：早期 shot_references 没有 slot 列。
        connection.execute(
            text("ALTER TABLE shot_references ADD COLUMN IF NOT EXISTS slot VARCHAR(32)")
        )
        connection.execute(
            text(
                "ALTER TABLE shot_references ADD COLUMN IF NOT EXISTS "
                "updated_at TIMESTAMPTZ"
            )
        )
        # 老数据没有 slot，先按 upload 兜底填 first_frame，再加唯一约束。
        connection.execute(
            text("UPDATE shot_references SET slot='first_frame' WHERE slot IS NULL")
        )
        # 每镜旧数据可能有多张，坑位化后只保留最新一张，其余连同文件由应用层清理。
        connection.execute(
            text(
                "DELETE FROM shot_references a USING shot_references b "
                "WHERE a.slot = b.slot AND a.project_id = b.project_id "
                "AND a.shot_number = b.shot_number AND a.id < b.id"
            )
        )
        connection.execute(
            text("ALTER TABLE shot_references ALTER COLUMN slot SET NOT NULL")
        )
        connection.execute(
            text(
                "CREATE UNIQUE INDEX IF NOT EXISTS uq_shot_references_slot "
                "ON shot_references (project_id, shot_number, slot)"
            )
        )


def get_session() -> Generator[Session, None, None]:
    if _engine is None:
        get_engine()
    session = SessionLocal()
    try:
        yield session
        session.commit()
    except Exception:
        session.rollback()
        raise
    finally:
        session.close()
