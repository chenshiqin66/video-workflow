"""按口播稿的段落，为每段生成一个分镜镜头（一段一镜）。

页面这条线是：需求 → 资料检索 → 口播稿 → 分镜设计。
分镜的输入是已写好的口播稿（成果类型 script，kind: voiceover），不经过故事大纲、结构化剧本、对白。
镜头的「台词」固定为对应段落的旁白原文，由这里写入，不让模型改写。
"""

from __future__ import annotations

from typing import Any

from ai_video.agents.runtime import run_content_step
from ai_video.agents.schemas import StoryboardOut


def voiceover_segments(voiceover: dict[str, Any]) -> list[dict[str, Any]]:
    segments = voiceover.get("segments")
    if not isinstance(segments, list):
        return []
    return [item for item in segments if isinstance(item, dict) and str(item.get("text") or "").strip()]


def _model_shots(output: dict[str, Any]) -> list[dict[str, Any]]:
    shots = output.get("shots")
    if not isinstance(shots, list):
        return []
    return [item for item in shots if isinstance(item, dict)]


def _pick_model_shot(shots: list[dict[str, Any]], number: int, offset: int) -> dict[str, Any]:
    for shot in shots:
        try:
            if int(shot.get("shot_number")) == number:
                return shot
        except (TypeError, ValueError):
            continue
    if offset < len(shots):
        return shots[offset]
    return {}


def _text(value: Any) -> str:
    return str(value or "").strip()


def align_shots_to_segments(
    model_output: dict[str, Any],
    segments: list[dict[str, Any]],
) -> list[dict[str, Any]]:
    """一段口播稿对应一个镜头。台词、时长取自口播稿段落；画面、运镜、运动取自分镜 agent。"""
    shots = _model_shots(model_output)
    aligned: list[dict[str, Any]] = []
    for offset, segment in enumerate(segments):
        number = offset + 1
        try:
            segment_index = int(segment.get("index") or number)
        except (TypeError, ValueError):
            segment_index = number
        source = _pick_model_shot(shots, number, offset)
        duration = segment.get("duration_seconds")
        if duration is None:
            duration = source.get("duration_seconds")
        try:
            duration_value = float(duration)
        except (TypeError, ValueError):
            duration_value = 5.0
        if duration_value <= 0:
            duration_value = 5.0
        narration = _text(segment.get("text"))
        visual = _text(source.get("visual_description")) or narration
        aligned.append(
            {
                "shot_number": number,
                "voiceover_index": segment_index,
                "duration_seconds": duration_value,
                "visual_description": visual,
                "camera_movement": _text(source.get("camera_movement")),
                "motion": _text(source.get("motion")),
                "narration": narration,
                "dialogue_ref": f"voiceover-{segment_index}",
            }
        )
    return aligned


def generate_storyboard_from_voiceover(
    *,
    source_prompt: str,
    voiceover: dict[str, Any],
    revision_note: str | None = None,
) -> dict[str, Any]:
    """调用分镜 agent，再按口播稿段落对齐成一段一镜。"""
    segments = voiceover_segments(voiceover)
    if not segments:
        raise RuntimeError("口播稿里没有段落，不能生成分镜")

    upstream = {
        "kind": "voiceover",
        "title": "口播稿",
        "instruction": (
            f"口播稿共 {len(segments)} 段。请为每一段设计一个镜头，"
            "镜头数量和顺序与口播稿段落一致，shot_number 等于段落的 index。"
            "每个镜头写清画面 visual_description、运镜 camera_movement、运动 motion。"
            "台词 narration 逐字照抄这一段旁白原文。"
        ),
        "segments": [
            {
                "index": segment.get("index") or offset,
                "duration_seconds": segment.get("duration_seconds"),
                "text": segment.get("text"),
            }
            for offset, segment in enumerate(segments, start=1)
        ],
    }
    output = run_content_step(
        role="storyboard",
        source_prompt=source_prompt,
        upstream_artifacts=[upstream],
        revision_note=revision_note,
    )
    shots = align_shots_to_segments(output, segments)
    content = {
        "schema_version": "1",
        "source_prompt": source_prompt,
        "revision_note": revision_note,
        "kind": "voiceover_storyboard",
        "split_rule": "one_segment_one_shot",
        "shots": shots,
    }
    StoryboardOut.model_validate(content)
    return content