import uuid
from datetime import datetime
from typing import Any

from pydantic import BaseModel, ConfigDict, Field, model_validator

from ai_video.domain.enums import (
    ArtifactStatus,
    ArtifactType,
    AudioStatus,
    GenerationJobStatus,
    MediaType,
    ProjectStatus,
    ReferenceSlotStatus,
    ReviewDecisionType,
    ShotStatus,
    WorkflowRunStatus,
)


class OrmSchema(BaseModel):
    model_config = ConfigDict(from_attributes=True)


class ProjectCreate(BaseModel):
    title: str
    source_prompt: str
    target_duration: int = Field(default=60, gt=0)
    aspect_ratio: str = "16:9"
    resolution: str = "1920x1080"
    frame_rate: float = Field(default=30.0, gt=0)
    language: str = "zh-CN"


class ProjectRead(OrmSchema):
    id: uuid.UUID
    title: str
    source_prompt: str
    status: ProjectStatus
    # 对应的需求会话 id（可能为空，例如由旧接口直接建的项目）。
    intake_id: uuid.UUID | None = None
    target_duration: int
    aspect_ratio: str
    resolution: str
    frame_rate: float
    language: str
    created_at: datetime
    updated_at: datetime


class WorkflowRunRead(OrmSchema):
    id: uuid.UUID
    project_id: uuid.UUID
    thread_id: str
    status: WorkflowRunStatus
    current_stage: str
    started_at: datetime
    finished_at: datetime | None
    last_error: str | None
    heartbeat_at: datetime | None = None


class ArtifactRead(OrmSchema):
    id: uuid.UUID
    project_id: uuid.UUID
    artifact_type: ArtifactType
    title: str
    version_number: int
    status: ArtifactStatus
    content_json: dict[str, Any]
    schema_version: str
    created_by_task_id: str | None
    created_at: datetime


class GenerationJobRead(OrmSchema):
    id: uuid.UUID
    project_id: uuid.UUID
    workflow_run_id: uuid.UUID
    job_type: str
    status: GenerationJobStatus
    idempotency_key: str
    provider: str | None
    provider_task_id: str | None
    request_summary: str | None
    result_uri: str | None
    error_message: str | None
    created_at: datetime
    updated_at: datetime


class WorkflowEventRead(OrmSchema):
    id: uuid.UUID
    project_id: uuid.UUID
    workflow_run_id: uuid.UUID
    event_type: str
    payload_json: dict[str, Any]
    created_at: datetime


class ShotRead(OrmSchema):
    id: uuid.UUID
    project_id: uuid.UUID
    shot_number: int
    duration_seconds: float | None
    visual_description: str | None
    dialogue_ref: str | None
    status: ShotStatus
    approved_video_asset_id: uuid.UUID | None
    preview_video_asset_id: uuid.UUID | None = None
    audio_status: AudioStatus = AudioStatus.PENDING
    audio_asset_id: uuid.UUID | None = None
    sort_order: int
    created_at: datetime
    updated_at: datetime


class ProgressRead(BaseModel):
    project_id: uuid.UUID
    status: ProjectStatus
    current_stage: str | None = None
    workflow_run: WorkflowRunRead | None = None
    artifacts: list[ArtifactRead] = Field(default_factory=list)
    generation_jobs: list[GenerationJobRead] = Field(default_factory=list)
    events: list[WorkflowEventRead] = Field(default_factory=list)
    shots: list[ShotRead] = Field(default_factory=list)
    audio_status: str = "pending"
    composition_status: str = "idle"
    composition_asset_id: uuid.UUID | None = None
    collected: dict[str, Any] = Field(default_factory=dict)



class ScriptSourceItem(BaseModel):
    index: int = Field(ge=1)
    title: str = Field(min_length=1, max_length=200)
    snippet: str = ""
    url: str = ""


class ScriptSubmitCreate(BaseModel):
    """资料检索页提交勾选资料，开始写口播稿。"""

    selected_sources: list[ScriptSourceItem] = Field(default_factory=list)
    revision_note: str | None = None

class ReviewCreate(BaseModel):
    decision: ReviewDecisionType
    comment: str | None = None
    redo_from: str | None = None

    @model_validator(mode="after")
    def validate_redo_from(self) -> "ReviewCreate":
        allowed_stages = {
            "research",
            "script",
            "storyboard",
        }
        if self.redo_from is not None and self.redo_from not in allowed_stages:
            raise ValueError(f"redo_from must be one of {sorted(allowed_stages)}")
        if self.decision == ReviewDecisionType.REJECT and self.redo_from is None:
            raise ValueError("redo_from is required when decision is reject")
        return self


class ReferenceSlotRead(OrmSchema):
    id: uuid.UUID
    project_id: uuid.UUID
    shot_id: uuid.UUID
    slot_type: str
    required: bool
    status: ReferenceSlotStatus
    selected_asset_id: uuid.UUID | None
    generation_prompt_artifact_id: uuid.UUID | None
    created_at: datetime
    updated_at: datetime


class AssetRead(OrmSchema):
    id: uuid.UUID
    project_id: uuid.UUID
    media_type: MediaType
    storage_uri: str
    mime_type: str | None
    width: int | None
    height: int | None
    duration_seconds: float | None
    created_by_job_id: uuid.UUID | None
    created_at: datetime


class ComposeResponse(BaseModel):
    """POST /compose 的成功或业务失败体。空字段不序列化。"""

    model_config = ConfigDict(exclude_none=True)

    run_status: str
    composition_asset_id: uuid.UUID | None = None
    status: str | None = None
    error: str | None = None


class ShotReviewCreate(BaseModel):
    shot_id: uuid.UUID
    decision: ReviewDecisionType
    comment: str | None = None
    redo_from: str | None = None

    @model_validator(mode="after")
    def validate_redo_from(self) -> "ShotReviewCreate":
        allowed = {"first_frame", "video"}
        if self.redo_from is not None and self.redo_from not in allowed:
            raise ValueError("redo_from must be one of first_frame, video")
        if self.decision == ReviewDecisionType.REJECT and self.redo_from is None:
            raise ValueError("redo_from is required when decision is reject")
        return self
