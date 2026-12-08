"""用于本地开发与测试的确定性 Agent fixture。"""

from typing import Any


def build_creative_brief(source_prompt: str) -> dict[str, Any]:
    """根据原始提示词构造创意简报。"""
    return {
        "schema_version": "1",
        "source_prompt": source_prompt,
        "title": f"创意视频：{source_prompt}",
        "constraints": {
            "format": "short_video",
            "language": "zh-CN",
        },
    }


def build_content_bundle(
    brief: dict[str, Any],
    revision_note: str | None = None,
) -> dict[str, Any]:
    """根据创意简报构造故事和脚本内容包。"""
    source_prompt = str(brief.get("source_prompt", ""))
    return {
        "schema_version": "1",
        "revision_note": revision_note,
        "story": {
            "title": brief.get("title", ""),
            "summary": source_prompt,
        },
        "script": {
            "scenes": [
                {
                    "scene_number": 1,
                    "visual": source_prompt,
                    "narration": source_prompt,
                }
            ]
        },
    }
