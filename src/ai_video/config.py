from functools import lru_cache

from pydantic_settings import BaseSettings, SettingsConfigDict


class Settings(BaseSettings):
    model_config = SettingsConfigDict(env_file=".env", extra="ignore")

    database_url: str = "postgresql+psycopg://ai_video:ai_video@127.0.0.1:5432/ai_video"
    checkpoint_database_url: str = "postgresql://ai_video:ai_video@127.0.0.1:5432/ai_video"
    storage_root: str = "./storage"
    app_host: str = "127.0.0.1"
    app_port: int = 8000


@lru_cache
def get_settings() -> Settings:
    return Settings()
