"""内容 Agent 的 Provider 无关运行时。"""

import json

from pydantic import BaseModel, ValidationError

from ai_video.agents.providers.base import ContentLLMProvider
from ai_video.agents.providers.mock import MockContentLLMProvider
from ai_video.agents.providers.openai_compatible import OpenAICompatibleProvider
from ai_video.agents.schemas import (
    CreativeBriefOut,
    DialogueOut,
    ResearchOut,
    ScriptOut,
    StoryboardOut,
    StoryOutlineOut,
)
from ai_video.config import get_settings

ROLE_SCHEMAS: dict[str, type[BaseModel]] = {
    "brief": CreativeBriefOut,
    "research": ResearchOut,
    "story": StoryOutlineOut,
    "script": ScriptOut,
    "dialogue": DialogueOut,
    "storyboard": StoryboardOut,
}


def get_provider() -> ContentLLMProvider:
    """根据配置创建内容 Provider。"""
    settings = get_settings()
    if settings.content_llm_mode == "mock":
        return MockContentLLMProvider()
    return OpenAICompatibleProvider(
        api_key=settings.content_llm_api_key,
        base_url=settings.content_llm_base_url,
        model=settings.content_llm_model,
    )


def run_content_step(
    *,
    role: str,
    source_prompt: str,
    upstream_artifacts: list[dict],
    project: dict | None = None,
    revision_note: str | None = None,
    provider: ContentLLMProvider | None = None,
) -> dict:
    """运行单个内容角色并返回经过 Schema 校验的数据。"""
    schema = ROLE_SCHEMAS.get(role)
    if schema is None:
        raise ValueError(f"unsupported content role: {role}")

    schema_json = json.dumps(
        schema.model_json_schema(),
        ensure_ascii=False,
    )
    system = (
        f"你是视频内容工作流中的 {role} Agent。"
        f"请仅返回符合 {schema.__name__} 的 JSON 对象，"
        "不要添加 Markdown 或解释。"
        f"\n必须严格遵守以下 JSON Schema：\n{schema_json}"
    )
    user = json.dumps(
        {
            "source_prompt": source_prompt,
            "upstream": {
                "project": project or {},
                "artifacts": upstream_artifacts,
            },
            "revision_note": revision_note,
        },
        ensure_ascii=False,
        default=str,
    )
    content_provider = provider or get_provider()
    validation_error: ValidationError | None = None
    for _ in range(2):
        raw_output = content_provider.generate_json(
            system=system,
            user=user,
            schema_name=role,
        )
        try:
            validated = schema.model_validate(raw_output)
        except ValidationError as exc:
            validation_error = exc
            continue
        return validated.model_dump(mode="json")

    raise ValueError(f"{role} Provider 输出未通过结构校验") from validation_error

