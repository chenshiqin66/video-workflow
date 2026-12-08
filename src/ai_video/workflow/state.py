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
