"""内容 Agent 的 Provider 无关运行时。"""

import json

from pydantic import BaseModel, ValidationError

from ai_video.agents.providers.base import ContentLLMProvider
from ai_video.agents.providers.mock import MockContentLLMProvider
from ai_video.agents.providers.openai_compatible import OpenAICompatibleProvider
from ai_video.agents.schemas import (
    DialogueOut,
    ResearchOut,
    ScriptOut,
    StoryboardOut,
    StoryOutlineOut,
)
from ai_video.config import get_settings

ROLE_SCHEMAS: dict[str, type[BaseModel]] = {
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

    settings = get_settings()
    if role == "research" and provider is None and _uses_web_research():
        from ai_video.agents.web_research import research_topic

        return research_topic(source_prompt=source_prompt, revision_note=revision_note)
    if provider is None and settings.content_llm_mode == "real":
        return _run_with_chat_model(
            role=role,
            schema=schema,
            source_prompt=source_prompt,
            upstream_artifacts=upstream_artifacts,
            project=project,
            revision_note=revision_note,
        )

    schema_json = json.dumps(
        schema.model_json_schema(),
        ensure_ascii=False,
    )
    system = _role_system(role, schema.__name__) + f"\n必须严格遵守以下 JSON Schema：\n{schema_json}"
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


STORYBOARD_RULES = (
    "\n分镜的输入是已经写好的口播稿，口播稿由若干段旁白组成。"
    "口播稿一段对应一个镜头：镜头数量必须等于口播稿的段数，顺序一致，"
    "shot_number 等于对应段落的 index。"
    "每个镜头都要写：\n"
    "1. visual_description（画面）：这一镜画面里看到什么；\n"
    "2. camera_movement（运镜）：镜头怎么拍、怎么动，例如「中景固定，缓慢推进人物」；\n"
    "3. motion（运动）：画面里的人物、物体怎么动，例如「船缓缓靠岸，韩愈抬头望向岸边，衣袖被江风轻轻吹动」；\n"
    "4. narration（台词）：逐字照抄对应那一段口播稿的旁白原文，不要改写成角色对白，不要增删字句；\n"
    "5. duration_seconds（时长）：沿用对应口播稿段落的时长。"
)


def _role_system(role: str, schema_name: str) -> str:
    text = (
        f"你是视频内容工作流中的 {role} Agent。"
        f"只返回符合 {schema_name} 的结构，不要写 Markdown。"
    )
    if role == "script":
        text += "需求里的「制作目标」是这条片子的目的。剧本只围绕这个目的写，不要另起一个目的。"
    if role == "storyboard":
        text += STORYBOARD_RULES
    return text


def _uses_web_research() -> bool:
    settings = get_settings()
    return settings.research_mode == "qwen" and bool(settings.qwen_api_key)


def _run_with_chat_model(
    *,
    role: str,
    schema: type[BaseModel],
    source_prompt: str,
    upstream_artifacts: list[dict],
    project: dict | None,
    revision_note: str | None,
) -> dict:
    """内容步骤走 LangChain ChatOpenAI 的结构化输出，不再手写 JSON 请求。"""
    from langchain_core.messages import HumanMessage, SystemMessage

    from ai_video.agents.llm import get_llm

    user = json.dumps(
        {
            "source_prompt": source_prompt,
            "upstream": {"project": project or {}, "artifacts": upstream_artifacts},
            "revision_note": revision_note,
        },
        ensure_ascii=False,
        default=str,
    )
    system = _role_system(role, schema.__name__)
    structured = get_llm().with_structured_output(schema)
    last_error: Exception | None = None
    for _ in range(2):
        try:
            raw = structured.invoke(
                [SystemMessage(content=system), HumanMessage(content=user)]
            )
            validated = raw if isinstance(raw, schema) else schema.model_validate(raw)
            return validated.model_dump(mode="json")
        except (ValidationError, ValueError) as exc:
            last_error = exc
    raise ValueError(f"{role} 模型输出未通过结构校验") from last_error

