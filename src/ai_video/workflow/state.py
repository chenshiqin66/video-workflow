from typing import NotRequired, TypedDict


class GraphState(TypedDict):
    project_id: str
    workflow_run_id: str
    brief_artifact_id: NotRequired[str]
    research_artifact_id: NotRequired[str]
    story_artifact_id: NotRequired[str]
    script_artifact_id: NotRequired[str]
    dialogue_artifact_id: NotRequired[str]
    storyboard_artifact_id: NotRequired[str]
    content_generations: NotRequired[dict[str, int]]
    revision_note: NotRequired[str | None]
    redo_from: NotRequired[str | None]
    shot_id: NotRequired[str]
    first_frame_slot_id: NotRequired[str]
    image_job_id: NotRequired[str]
    video_job_id: NotRequired[str]
    video_prompt_artifact_id: NotRequired[str]
    first_frame_asset_id: NotRequired[str]
    video_asset_id: NotRequired[str]
    media_generations: NotRequired[dict[str, int]]
    shot_revision_note: NotRequired[str | None]
