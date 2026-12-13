"""用户没指定主题时，写脚本前根据已检索的材料定一个目的。"""

from __future__ import annotations

from pydantic import BaseModel, Field, ValidationError

DEFER_OBJECTIVE_LABEL = "不确定，后面根据参考材料自动策划"
DEFERRED_OBJECTIVE_LINE = "制作目标：待根据参考材料决定"
_BANNED = ("带走", "留下哪一句", "脑子里留下", "待根据参考材料决定", DEFER_OBJECTIVE_LABEL)


class _PurposeLine(BaseModel):
    purpose: str = Field(min_length=8, max_length=80, description="根据材料决定的这条片子的目的")


def resolve_script_source_prompt(
    source_prompt: str,
    research: dict | None,
    *,
    model=None,
) -> str:
    """用户已经写了目的就原样返回。标了待定才根据材料改写那一行。"""
    if DEFERRED_OBJECTIVE_LINE not in source_prompt:
        return source_prompt
    if not research:
        raise RuntimeError("还没有参考材料，不能定目的")
    purpose = decide_purpose_from_materials(
        topic=_topic_line(source_prompt),
        research=research,
        model=model,
    )
    return source_prompt.replace(DEFERRED_OBJECTIVE_LINE, f"制作目标：{purpose}", 1)


def decide_purpose_from_materials(*, topic: str, research: dict, model=None) -> str:
    """只根据已经检索到的材料定目的。材料是空的就停，不另编一句。"""
    from langchain_core.messages import HumanMessage, SystemMessage

    from ai_video.agents.llm import get_llm

    notes = _material_notes(research)
    if not notes:
        raise RuntimeError("没有参考材料，不能定目的")
    llm = model or get_llm()
    structured = llm.with_structured_output(_PurposeLine)
    last_error: Exception | None = None
    packet = (
        f"题材：{topic or '未命名'}\n参考材料：\n" + "\n".join(f"- {item}" for item in notes)
    )
    for _ in range(2):
        try:
            raw = structured.invoke(
                [
                    SystemMessage(
                        content=(
                            "用户没有指定这条短视频要表达的主题。"
                            "只根据下面已经检索到的参考材料，决定这条片子的一个目的。"
                            "必须能在材料里找到依据。材料里没有的不要写。"
                            "不要用「带走」「留下哪一句」。"
                            "不要输出「不确定，后面根据参考材料自动策划」。"
                            "20 到 40 个字。"
                        )
                    ),
                    HumanMessage(content=packet),
                ]
            )
            parsed = raw if isinstance(raw, _PurposeLine) else _PurposeLine.model_validate(raw)
        except (ValidationError, ValueError) as exc:
            last_error = exc
            continue
        purpose = parsed.purpose.strip()
        if _usable(purpose):
            return purpose
        last_error = RuntimeError("定出来的目的不能用")
    raise RuntimeError("没能从参考材料里定出目的") from last_error


def _topic_line(source_prompt: str) -> str:
    for line in source_prompt.splitlines():
        if line.startswith("主题："):
            return line.removeprefix("主题：").strip()
    return ""


def _material_notes(research: dict) -> list[str]:
    notes: list[str] = []
    seen: set[str] = set()

    def add(text: str) -> None:
        cleaned = " ".join(text.split()).strip()
        if len(cleaned) < 4 or cleaned in seen:
            return
        seen.add(cleaned)
        notes.append(cleaned[:180])

    for fact in research.get("facts") or []:
        add(str(fact))
    for point in research.get("key_points") or []:
        add(str(point))
    for source in research.get("sources") or []:
        if not isinstance(source, dict):
            continue
        title = str(source.get("title") or "").strip()
        snippet = str(source.get("snippet") or "").strip()
        add(f"{title}：{snippet}".strip("："))
    return notes[:12]


def _usable(purpose: str) -> bool:
    if not 8 <= len(purpose) <= 80:
        return False
    return not any(phrase in purpose for phrase in _BANNED)
