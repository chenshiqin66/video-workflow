"""视频提示词组装。默认确定性 mock，不调用真 LLM。"""


def build_video_prompt(
    *,
    shot: dict,
    first_frame_uri: str,
    storyboard_shot: dict,
    revision_note: str | None = None,
) -> dict:
    """返回 schema_version=1 的视频提示词对象。"""
    shot_number = shot.get("shot_number")
    visual = str(storyboard_shot.get("visual_description") or "").strip()
    lines = [
        f"镜头 {shot_number}",
        visual,
        f"首帧 {first_frame_uri}",
    ]
    if revision_note:
        lines.append(f"修改意见：{revision_note}")
    return {
        "schema_version": "1",
        "prompt": "\n".join(line for line in lines if line),
        "shot_number": shot_number,
        "first_frame_uri": first_frame_uri,
        "revision_note": revision_note,
    }
