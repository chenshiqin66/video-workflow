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


def build_for_role(
    role: str,
    *,
    source_prompt: str,
    upstream: dict[str, Any],
    revision_note: str | None,
) -> dict[str, Any]:
    """为内容角色构造可重复、可校验的 mock 输出。"""
    project_context = upstream.get("project", {})
    if not isinstance(project_context, dict):
        project_context = {}
    target_duration = project_context.get("target_duration", 60)
    common = {
        "schema_version": "1",
        "source_prompt": source_prompt,
        "revision_note": revision_note,
    }
    fixtures: dict[str, dict[str, Any]] = {
        "brief": {
            **common,
            "title": f"创意视频：{source_prompt}",
            "objective": f"围绕“{source_prompt}”制作清晰、有吸引力的短视频。",
            "constraints": {
                "format": "short_video",
                "target_duration": target_duration,
                "aspect_ratio": project_context.get("aspect_ratio", "16:9"),
                "language": project_context.get("language", "zh-CN"),
                "resolution": project_context.get(
                    "resolution",
                    "1920x1080",
                ),
                "frame_rate": project_context.get("frame_rate", 30.0),
            },
        },
        "research": {
            **common,
            "key_points": [f"{source_prompt}的核心背景", f"{source_prompt}的受众价值"],
            "sources": [
                {
                    "title": "Mock 来源：待核验",
                    "url": "https://example.invalid/mock-source",
                    "placeholder": True,
                }
            ],
            "facts": [f"待核验事实：{source_prompt}是本次内容主题。"],
            "inferences": [f"推断：观众会关注{source_prompt}的故事性。"],
        },
        "story": {
            **common,
            "title": f"{source_prompt}：一次改变",
            "premise": f"主角因{source_prompt}踏上一段旅程。",
            "conflict": "主角必须在时间耗尽前克服意外阻碍。",
            "beats": ["建立目标", "遭遇阻碍", "做出选择", "完成转变"],
            "emotional_arc": "好奇—受挫—坚定—释然",
        },
        "script": {
            **common,
            "scenes": [
                {
                    "scene_number": 1,
                    "setting": "开场",
                    "action": f"用特写引出{source_prompt}。",
                    "narration": f"故事从{source_prompt}开始。",
                },
                {
                    "scene_number": 2,
                    "setting": "转折与结尾",
                    "action": "主角跨越阻碍，完成转变。",
                    "narration": "每一次出发，都会带来新的答案。",
                },
            ],
        },
        "dialogue": {
            **common,
            "segments": [
                {
                    "dialogue_ref": "dialogue-1",
                    "speaker": "旁白",
                    "text": f"故事从{source_prompt}开始。",
                    "kind": "narration",
                },
                {
                    "dialogue_ref": "dialogue-2",
                    "speaker": "主角",
                    "text": "我已经准备好继续向前。",
                    "kind": "dialogue",
                },
            ],
        },
        "storyboard": {
            **common,
            "shots": [
                {
                    "shot_number": 1,
                    "duration_seconds": 5.0,
                    "visual_description": f"特写镜头展示{source_prompt}。",
                    "dialogue_ref": "dialogue-1",
                },
                {
                    "shot_number": 2,
                    "duration_seconds": 7.0,
                    "visual_description": "镜头拉远，主角坚定地走向远方。",
                    "dialogue_ref": "dialogue-2",
                },
            ],
        },
    }
    if role not in fixtures:
        raise ValueError(f"unsupported role: {role}")

    return fixtures[role]
