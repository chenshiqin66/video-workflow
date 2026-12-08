from functools import lru_cache
from typing import Literal

from pydantic_settings import BaseSettings, SettingsConfigDict


class Settings(BaseSettings):
    model_config = SettingsConfigDict(env_file=".env", extra="ignore")

    database_url: str = "postgresql+psycopg://ai_video:ai_video@127.0.0.1:5432/ai_video"
    checkpoint_database_url: str = "postgresql://ai_video:ai_video@127.0.0.1:5432/ai_video"
    storage_root: str = "./storage"
    app_host: str = "127.0.0.1"
    app_port: int = 8000
    content_llm_mode: Literal["mock", "real"] = "mock"
    content_llm_api_key: str = ""
    content_llm_base_url: str = "https://api.openai.com/v1"
    content_llm_model: str = "gpt-4o-mini"
    media_mode: Literal["mock", "real"] = "mock"
    media_max_concurrency: int = 2
    max_shots_per_project: int = 8
    image_api_key: str = ""
    image_api_base_url: str = ""
    image_api_model: str = ""
    video_api_key: str = ""
    video_api_base_url: str = ""
    video_api_model: str = ""
    audio_mode: Literal["mock", "real"] = "mock"
    audio_api_key: str = ""
    audio_api_base_url: str = ""
    audio_api_model: str = ""
    audio_max_concurrency: int = 2
    compose_mode: Literal["mock", "ffmpeg"] = "mock"
    ffmpeg_path: str = "ffmpeg"


@lru_cache
def get_settings() -> Settings:
    return Settings()
