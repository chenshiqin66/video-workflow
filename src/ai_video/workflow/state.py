import operator
from typing import Annotated, NotRequired, TypedDict


class GraphState(TypedDict):
    project_id: str
    workflow_run_id: str
    research_artifact_id: NotRequired[str]
    story_artifact_id: NotRequired[str]
    script_artifact_id: NotRequired[str]
    dialogue_artifact_id: NotRequired[str]
    storyboard_artifact_id: NotRequired[str]
    content_generations: NotRequired[dict[str, int]]
    revision_note: NotRequired[str | None]
    redo_from: NotRequired[str | None]
    # 资料检索停靠点勾选的来源，传给 voiceover 节点写口播稿。
    selected_sources: NotRequired[list[dict]]
    # 内容审 reject 后重做：同一次 invoke 内不再重复停在口播稿审，直接续跑到分镜审。
    skip_script_review: NotRequired[bool]
    # 父图只保留物化结果。分支局部字段由镜头子图持有，避免并行 LastValue 冲突。
    shot_ids: NotRequired[list[str]]
    shot_results: NotRequired[Annotated[list[dict[str, str]], operator.add]]
    audio_results: NotRequired[Annotated[list[dict[str, str]], operator.add]]
    # 分支局部：经 Send 注入子图，不回写父图。
    shot_id: NotRequired[str]
    shot_number: NotRequired[int]
    first_frame_slot_id: NotRequired[str]
    image_job_id: NotRequired[str]
    video_job_id: NotRequired[str]
    video_prompt_artifact_id: NotRequired[str]
    first_frame_asset_id: NotRequired[str]
    video_asset_id: NotRequired[str]
    media_generations: NotRequired[dict[str, int]]
    shot_revision_note: NotRequired[str | None]
    shot_failed: NotRequired[bool]
    shot_failure_reason: NotRequired[str]
    speech_job_id: NotRequired[str]
    audio_asset_id: NotRequired[str]
    audio_generation: NotRequired[int]
    audio_failed: NotRequired[bool]
    audio_failure_reason: NotRequired[str]
    dialogue_text: NotRequired[str]
    # 父图重试入口。只在 prepare_shot_retry 使用，避免和分支局部字段抢通道。
    retry_shot_id: NotRequired[str]
    # 单镜重试视频时复用已就绪的首帧图，不再提交生图任务。
    reuse_first_frame: NotRequired[bool]
    # 抢救"视频已生成但审核中断丢失"的镜头：直接进 await_shot_review。
    reconnect_review: NotRequired[bool]
    # 一次要恢复审核入口的全部镜头（必须一次派完，避免互相覆盖）。
    reconnect_shots: NotRequired[list[dict]]
    retry_shot_number: NotRequired[int]
    retry_media_generation: NotRequired[int]
    retry_audio_shot_id: NotRequired[str]
    retry_audio_shot_number: NotRequired[int]
    retry_audio_generation: NotRequired[int]


class ShotBranchOutput(TypedDict):
    """子图回写父图的唯一通道。必须带 reducer，多镜才能在同一步汇合。"""

    shot_results: Annotated[list[dict[str, str]], operator.add]


class AudioBranchOutput(TypedDict):
    """声音子图只回写 audio_results，禁止把 shot_id / shot_failed 泄漏到父图。"""

    audio_results: Annotated[list[dict[str, str]], operator.add]
