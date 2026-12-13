"""视频提示词组装。默认确定性 mock，不调用真 LLM。"""


def _text(value) -> str:
    return str(value or "").strip()


def _seconds(value) -> str:
    if value is None or value == "":
        return ""
    try:
        number = float(value)
    except (TypeError, ValueError):
        return _text(value)
    if number <= 0:
        return ""
    return f"{number:g}秒"


def build_video_prompt(
    *,
    shot: dict,
    first_frame_uri: str,
    storyboard_shot: dict,
    revision_note: str | None = None,
) -> dict:
    """返回 schema_version=1 的视频提示词对象。

    prompt 里依次写：镜头序号、画面、运镜、运动、台词（旁白）、时长、首帧。
    分镜里没有的项不写。
    """
    shot_number = shot.get("shot_number")

    def field(key: str) -> str:
        return _text(storyboard_shot.get(key)) or _text(shot.get(key))

    visual = field("visual_description")
    camera = field("camera_movement")
    motion = field("motion")
    narration = field("narration")
    duration = _seconds(
        storyboard_shot.get("duration_seconds")
        if storyboard_shot.get("duration_seconds") is not None
        else shot.get("duration_seconds")
    )
    lines = [f"镜头 {shot_number}"]
    if camera or motion or narration or duration:
        lines.append(f"画面：{visual}" if visual else "")
        if camera:
            lines.append(f"运镜：{camera}")
        if motion:
            lines.append(f"运动：{motion}")
        if narration:
            lines.append(f"台词（旁白）：{narration}")
        if duration:
            lines.append(f"时长：{duration}")
    else:
        # 旧分镜只有画面描述，保持原来的写法
        lines.append(visual)
    lines.append(f"首帧 {first_frame_uri}")
    if revision_note:
        lines.append(f"修改意见：{revision_note}")
    return {
        "schema_version": "1",
        "prompt": "\n".join(line for line in lines if line),
        "shot_number": shot_number,
        "first_frame_uri": first_frame_uri,
        "revision_note": revision_note,
    }