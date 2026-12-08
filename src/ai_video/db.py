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
