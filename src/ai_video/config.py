from functools import lru_cache
from typing import Literal

from pydantic_settings import (
    BaseSettings,
    PydanticBaseSettingsSource,
    SettingsConfigDict,
)


class Settings(BaseSettings):
    model_config = SettingsConfigDict(env_file=".env", extra="ignore")

    @classmethod
    def settings_customise_sources(
        cls,
        settings_cls,
        init_settings,
        env_settings,
        dotenv_settings,
        file_secret_settings,
    ):
        # 进程环境变量优先于 .env：测试与临时覆盖走 env。
        return (init_settings, env_settings, dotenv_settings, file_secret_settings)

    database_url: str = "postgresql+psycopg://ai_video:ai_video@127.0.0.1:5432/ai_video"
    checkpoint_database_url: str = "postgresql://ai_video:ai_video@127.0.0.1:5432/ai_video"
    storage_root: str = "./storage"
    app_host: str = "127.0.0.1"
    app_port: int = 8000
    content_llm_mode: Literal["mock", "real"] = "mock"
    content_llm_api_key: str = ""
    content_llm_base_url: str = "https://api.openai.com/v1"
    content_llm_model: str = "gpt-4o-mini"
    # 需求对话。real 且有千问或内容模型密钥时走 LangChain ChatOpenAI。
    intake_llm_mode: Literal["mock", "real"] = "real"
    text_model: str = "qwen3.8-flash"
    # 资料检索。qwen 走隔壁项目同一条 Responses API + web_search。测试默认 mock。
    research_mode: Literal["mock", "qwen"] = "mock"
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
    # 旧 HTTP 适配器仍读此字段。千问 TTS 模型名在 audio_model（环境变量 AUDIO_MODEL）。
    audio_api_model: str = ""
    audio_max_concurrency: int = 2
    qwen_api_key: str = ""
    qwen_base_url: str = "https://token-plan.cn-beijing.maas.aliyuncs.com/compatible-mode/v1"
    # None 表示环境变量未设置。显式 stub/mock 不能再被 MEDIA_MODE=real 改写成千问。
    image_provider: str | None = None
    image_model: str = "wan2.7-image"
    image_size: str = "1.5K"
    image_ratio: str = "16:9"
    # None 表示环境变量未设置。显式 stub/mock 不能再被 AUDIO_MODE=real 改写成千问。
    audio_provider: str | None = None
    audio_model: str = "qwen-audio-3.0-tts-plus"
    audio_voice: str = "longanlingxin"
    audio_sample_rate: int = 24000
    video_provider: str = "stub"
    # manual：镜头视频只在用户点「生成镜头」后调接口（默认，控成本）。
    # auto：内容审通过后自动提交生视频（旧行为，测试用）。
    video_trigger: Literal["auto", "manual"] = "manual"
    video_base_url: str = "https://api.ppio.com"
    video_model: str = "MiniMax-H3-Lite"
    video_resolution: str = "480P"
    video_duration: int = 4
    video_ratio: str = "16:9"
    compose_mode: Literal["mock", "ffmpeg"] = "mock"
    ffmpeg_path: str = "ffmpeg"


@lru_cache
def get_settings() -> Settings:
    return Settings()
