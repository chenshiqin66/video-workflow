from typing import NotRequired, TypedDict


class GraphState(TypedDict):
    project_id: str
    workflow_run_id: str
    brief_artifact_id: NotRequired[str]
    content_artifact_id: NotRequired[str]
    media_job_id: NotRequired[str]
    revision_note: NotRequired[str | None]
