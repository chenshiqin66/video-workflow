from ai_video.config import get_settings
from ai_video.db import get_engine, init_db
from sqlalchemy import text


def test_settings_have_database_url():
    settings = get_settings()
    assert settings.database_url.startswith("postgresql")


def test_init_db_connects():
    init_db()
    with get_engine().connect() as conn:
        assert conn.execute(text("SELECT 1")).scalar() == 1
