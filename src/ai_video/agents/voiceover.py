"""根据用户勾选的资料写口播稿分段。"""

from __future__ import annotations

from typing import Literal

from langchain_core.messages import HumanMessage, SystemMessage
from pydantic import BaseModel, Field, ValidationError

from ai_video.agents.llm import get_llm

SYSTEM = """你在为一条短视频写口播稿。只根据用户勾选的参考资料来写，不要编资料里没有的事实。
输出若干段旁白。每一段都要：
1. 能直接对着镜头念；
2. 标明大约几秒（3 到 20）；
3. 指出主要依据是第几条资料，以及资料标题里的关键词。
总时长尽量贴近需求里的时长。段落不要超过 6 段。不要写 Markdown。"""


class VoiceoverSegment(BaseModel):
    duration_seconds: int = Field(ge=3, le=20)
    text: str = Field(min_length=8, max_length=200)
    cite_index: int = Field(ge=1, description="对应勾选资料里的编号")
    cite_title: str = Field(min_length=1, max_length=40)


class VoiceoverOut(BaseModel):
    schema_version: Literal["1"] = "1"
    segments: list[VoiceoverSegment] = Field(min_length=1, max_length=6)


def generate_voiceover(
    *,
    source_prompt: str,
    selected_sources: list[dict],
    revision_note: str | None = None,
) -> dict:
    """调用模型生成口播稿分段，返回可写入 SCRIPT Artifact 的 content_json。"""
    if not selected_sources:
        raise RuntimeError("没有勾选资料，不能写口播稿")

    lines: list[str] = []
    for item in selected_sources:
        index = int(item.get("index") or 0)
        title = str(item.get("title") or "未命名").strip()
        snippet = str(item.get("snippet") or "").strip()
        url = str(item.get("url") or "").strip()
        lines.append(f"资料{index}：{title}\n详细内容：{snippet}\n来源：{url}")

    note = f"\n修改意见：{revision_note}" if revision_note else ""
    user = (
        f"需求：\n{source_prompt}\n\n"
        f"用户勾选的参考资料（只能用这些）：\n"
        + "\n\n".join(lines)
        + note
    )

    structured = get_llm().with_structured_output(VoiceoverOut)
    last_error: Exception | None = None
    parsed: VoiceoverOut | None = None
    for _ in range(2):
        try:
            raw = structured.invoke(
                [SystemMessage(content=SYSTEM), HumanMessage(content=user)]
            )
            parsed = raw if isinstance(raw, VoiceoverOut) else VoiceoverOut.model_validate(raw)
            break
        except (ValidationError, ValueError) as exc:
            last_error = exc
    if parsed is None:
        raise RuntimeError("口播稿模型输出未通过结构校验") from last_error

    allowed = {int(item.get("index") or 0) for item in selected_sources}
    title_by_index = {
        int(item.get("index") or 0): str(item.get("title") or "未命名").strip()
        for item in selected_sources
    }
    segments: list[dict] = []
    for offset, segment in enumerate(parsed.segments, start=1):
        cite_index = segment.cite_index if segment.cite_index in allowed else next(iter(sorted(allowed)))
        cite_title = segment.cite_title.strip() or title_by_index.get(cite_index, "未命名")
        # 标题过长时截短，页面上显示「依据：材料N：《…》」
        short = cite_title
        if short.startswith("资料") and "：" in short:
            short = short.split("：", 1)[1]
        if len(short) > 24:
            short = short[:24]
        segments.append(
            {
                "index": offset,
                "duration_seconds": segment.duration_seconds,
                "text": segment.text.strip(),
                "cite_index": cite_index,
                "cite_title": short,
            }
        )

    scenes = [
        {
            "scene_number": item["index"],
            "setting": f"第{item['index']}段",
            "action": f"旁白，依据材料{item['cite_index']}",
            "narration": item["text"],
        }
        for item in segments
    ]
    return {
        "schema_version": "1",
        "source_prompt": source_prompt,
        "revision_note": revision_note,
        "kind": "voiceover",
        "selected_count": len(selected_sources),
        "segments": segments,
        "scenes": scenes,
    }