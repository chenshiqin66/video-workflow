import uuid
from datetime import datetime, timezone
from typing import Any

from sqlalchemy import (
    JSON,
    Boolean,
    DateTime,
    Enum,
    Float,
    ForeignKey,
    Integer,
    String,
    Text,
    UniqueConstraint,
    Uuid,
)
from sqlalchemy.orm import Mapped, mapped_column

from ai_video.db import Base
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


def utc_now() -> datetime:
    return datetime.now(timezone.utc)


def enum_values(enum_class):
    return [member.value for member in enum_class]


class Project(Base):
    __tablename__ = "projects"

    id: Mapped[uuid.UUID] = mapped_column(Uuid, primary_key=True, default=uuid.uuid4)
    title: Mapped[str] = mapped_column(String(255))
    source_prompt: Mapped[str] = mapped_column(Text)
    status: Mapped[ProjectStatus] = mapped_column(
        Enum(
            ProjectStatus,
            values_callable=enum_values,
            native_enum=False,
            length=32,
        ),
        default=ProjectStatus.CREATED,
    )
    target_duration: Mapped[int] = mapped_column(Integer, default=60)
    aspect_ratio: Mapped[str] = mapped_column(String(32), default="16:9")
    resolution: Mapped[str] = mapped_column(String(32), default="1920x1080")
    frame_rate: Mapped[float] = mapped_column(Float, default=30.0)
    language: Mapped[str] = mapped_column(String(32), default="zh-CN")
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), default=utc_now
    )
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), default=utc_now, onupdate=utc_now
    )
    deleted_at: Mapped[datetime | None] = mapped_column(
        DateTime(timezone=True), nullable=True, default=None
    )


class WorkflowRun(Base):
    __tablename__ = "workflow_runs"

    id: Mapped[uuid.UUID] = mapped_column(Uuid, primary_key=True, default=uuid.uuid4)
    project_id: Mapped[uuid.UUID] = mapped_column(
        ForeignKey("projects.id"), index=True
    )
    thread_id: Mapped[str] = mapped_column(String(255), unique=True)
    status: Mapped[WorkflowRunStatus] = mapped_column(
        Enum(
            WorkflowRunStatus,
            values_callable=enum_values,
            native_enum=False,
            length=32,
        ),
        default=WorkflowRunStatus.RUNNING,
    )
    current_stage: Mapped[str] = mapped_column(String(100))
    started_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), default=utc_now
    )
    finished_at: Mapped[datetime | None] = mapped_column(
        DateTime(timezone=True), nullable=True
    )
    last_error: Mapped[str | None] = mapped_column(Text, nullable=True)
    heartbeat_at: Mapped[datetime | None] = mapped_column(
        DateTime(timezone=True), nullable=True
    )


class Artifact(Base):
    __tablename__ = "artifacts"
    __table_args__ = (
        UniqueConstraint(
            "created_by_task_id",
            name="uq_artifacts_created_by_task_id",
        ),
    )

    id: Mapped[uuid.UUID] = mapped_column(Uuid, primary_key=True, default=uuid.uuid4)
    project_id: Mapped[uuid.UUID] = mapped_column(
        ForeignKey("projects.id"), index=True
    )
    artifact_type: Mapped[ArtifactType] = mapped_column(
        Enum(ArtifactType, values_callable=enum_values, native_enum=False)
    )
    title: Mapped[str] = mapped_column(String(255))
    version_number: Mapped[int] = mapped_column(Integer)
    status: Mapped[ArtifactStatus] = mapped_column(
        Enum(ArtifactStatus, values_callable=enum_values, native_enum=False),
        default=ArtifactStatus.DRAFT,
    )
    content_json: Mapped[dict[str, Any]] = mapped_column(JSON)
    schema_version: Mapped[str] = mapped_column(String(50))
    created_by_task_id: Mapped[str | None] = mapped_column(
        String(255), nullable=True
    )
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), default=utc_now
    )


class GenerationJob(Base):
    __tablename__ = "generation_jobs"

    id: Mapped[uuid.UUID] = mapped_column(Uuid, primary_key=True, default=uuid.uuid4)
    project_id: Mapped[uuid.UUID] = mapped_column(
        ForeignKey("projects.id"), index=True
    )
    workflow_run_id: Mapped[uuid.UUID] = mapped_column(
        ForeignKey("workflow_runs.id"), index=True
    )
    job_type: Mapped[str] = mapped_column(String(100))
    status: Mapped[GenerationJobStatus] = mapped_column(
        Enum(GenerationJobStatus, values_callable=enum_values, native_enum=False),
        default=GenerationJobStatus.CREATED,
    )
    idempotency_key: Mapped[str] = mapped_column(String(255), unique=True)
    provider: Mapped[str | None] = mapped_column(String(100), nullable=True)
    provider_task_id: Mapped[str | None] = mapped_column(
        String(255), nullable=True
    )
    request_summary: Mapped[str | None] = mapped_column(Text, nullable=True)
    result_uri: Mapped[str | None] = mapped_column(Text, nullable=True)
    error_message: Mapped[str | None] = mapped_column(Text, nullable=True)
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), default=utc_now
    )
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), default=utc_now, onupdate=utc_now
    )


class ReviewDecision(Base):
    __tablename__ = "review_decisions"

    id: Mapped[uuid.UUID] = mapped_column(Uuid, primary_key=True, default=uuid.uuid4)
    project_id: Mapped[uuid.UUID] = mapped_column(
        ForeignKey("projects.id"), index=True
    )
    workflow_run_id: Mapped[uuid.UUID] = mapped_column(
        ForeignKey("workflow_runs.id"), index=True
    )
    target_type: Mapped[str] = mapped_column(String(100))
    target_id: Mapped[uuid.UUID] = mapped_column(Uuid)
    decision: Mapped[ReviewDecisionType] = mapped_column(
        Enum(ReviewDecisionType, values_callable=enum_values, native_enum=False)
    )
    comment: Mapped[str | None] = mapped_column(Text, nullable=True)
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), default=utc_now
    )


class Shot(Base):
    __tablename__ = "shots"
    __table_args__ = (
        UniqueConstraint(
            "project_id",
            "shot_number",
            name="uq_shots_project_id_shot_number",
        ),
    )

    id: Mapped[uuid.UUID] = mapped_column(Uuid, primary_key=True, default=uuid.uuid4)
    project_id: Mapped[uuid.UUID] = mapped_column(
        ForeignKey("projects.id"), index=True
    )
    shot_number: Mapped[int] = mapped_column(Integer)
    duration_seconds: Mapped[float | None] = mapped_column(Float, nullable=True)
    visual_description: Mapped[str | None] = mapped_column(Text, nullable=True)
    dialogue_ref: Mapped[str | None] = mapped_column(String(255), nullable=True)
    status: Mapped[ShotStatus] = mapped_column(
        Enum(ShotStatus, values_callable=enum_values, native_enum=False),
        default=ShotStatus.PENDING,
    )
    approved_video_asset_id: Mapped[uuid.UUID | None] = mapped_column(
        Uuid, nullable=True
    )
    audio_status: Mapped[AudioStatus] = mapped_column(
        Enum(AudioStatus, values_callable=enum_values, native_enum=False),
        default=AudioStatus.PENDING,
    )
    audio_asset_id: Mapped[uuid.UUID | None] = mapped_column(Uuid, nullable=True)
    sort_order: Mapped[int] = mapped_column(Integer)
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), default=utc_now
    )
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), default=utc_now, onupdate=utc_now
    )


class ReferenceSlot(Base):
    __tablename__ = "reference_slots"
    __table_args__ = (
        UniqueConstraint(
            "shot_id",
            "slot_type",
            name="uq_reference_slots_shot_id_slot_type",
        ),
    )

    id: Mapped[uuid.UUID] = mapped_column(Uuid, primary_key=True, default=uuid.uuid4)
    project_id: Mapped[uuid.UUID] = mapped_column(
        ForeignKey("projects.id"), index=True
    )
    shot_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("shots.id"), index=True)
    slot_type: Mapped[str] = mapped_column(String(64))
    required: Mapped[bool] = mapped_column(Boolean, default=True)
    status: Mapped[ReferenceSlotStatus] = mapped_column(
        Enum(ReferenceSlotStatus, values_callable=enum_values, native_enum=False),
        default=ReferenceSlotStatus.MISSING,
    )
    selected_asset_id: Mapped[uuid.UUID | None] = mapped_column(Uuid, nullable=True)
    generation_prompt_artifact_id: Mapped[uuid.UUID | None] = mapped_column(
        Uuid, nullable=True
    )
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), default=utc_now
    )
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), default=utc_now, onupdate=utc_now
    )


class Asset(Base):
    __tablename__ = "assets"

    id: Mapped[uuid.UUID] = mapped_column(Uuid, primary_key=True, default=uuid.uuid4)
    project_id: Mapped[uuid.UUID] = mapped_column(
        ForeignKey("projects.id"), index=True
    )
    media_type: Mapped[MediaType] = mapped_column(
        Enum(
            MediaType,
            values_callable=enum_values,
            native_enum=False,
            length=32,
        )
    )
    storage_uri: Mapped[str] = mapped_column(Text)
    mime_type: Mapped[str | None] = mapped_column(String(100), nullable=True)
    width: Mapped[int | None] = mapped_column(Integer, nullable=True)
    height: Mapped[int | None] = mapped_column(Integer, nullable=True)
    duration_seconds: Mapped[float | None] = mapped_column(Float, nullable=True)
    created_by_job_id: Mapped[uuid.UUID | None] = mapped_column(
        ForeignKey("generation_jobs.id"), nullable=True
    )
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), default=utc_now
    )


class IntakeSession(Base):
    """需求对话。用户说出第一句就挂到项目上，没答完的提问也留在这里。"""

    __tablename__ = "intake_sessions"

    id: Mapped[uuid.UUID] = mapped_column(Uuid, primary_key=True, default=uuid.uuid4)
    messages: Mapped[list[dict[str, Any]]] = mapped_column(JSON)
    collected: Mapped[dict[str, Any]] = mapped_column(JSON)
    pending_ask: Mapped[dict[str, Any] | None] = mapped_column(JSON, nullable=True)
    expecting: Mapped[str | None] = mapped_column(String(32), nullable=True)
    status: Mapped[str] = mapped_column(String(32), default="collecting")
    project_id: Mapped[uuid.UUID | None] = mapped_column(
        ForeignKey("projects.id"), nullable=True
    )
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), default=utc_now
    )
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), default=utc_now, onupdate=utc_now
    )


class LibraryFolder(Base):
    """素材库文件夹。内置分类 builtin=True，不可删除。"""

    __tablename__ = "library_folders"

    id: Mapped[uuid.UUID] = mapped_column(Uuid, primary_key=True, default=uuid.uuid4)
    name: Mapped[str] = mapped_column(String(64), unique=True)
    builtin: Mapped[bool] = mapped_column(Boolean, default=False)
    sort_order: Mapped[int] = mapped_column(Integer, default=0)
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), default=utc_now
    )


class LibraryItem(Base):
    """用户上传到素材库的图片，文件落在 STORAGE_ROOT/_library/ 下。"""

    __tablename__ = "library_items"

    id: Mapped[uuid.UUID] = mapped_column(Uuid, primary_key=True, default=uuid.uuid4)
    folder_id: Mapped[uuid.UUID] = mapped_column(
        ForeignKey("library_folders.id"), index=True
    )
    filename: Mapped[str] = mapped_column(String(255))
    mime_type: Mapped[str] = mapped_column(String(100))
    storage_uri: Mapped[str] = mapped_column(Text)
    size_bytes: Mapped[int] = mapped_column(Integer, default=0)
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), default=utc_now
    )


class ShotReference(Base):
    """分镜页参考图坑位。每镜每坑位最多一张，文件按 项目/镜号 目录归档。

    slot 是固定坑位标识，将来作为参数送进生视频接口：
    three_view / first_frame / last_frame / key_frame / prop。
    """

    __tablename__ = "shot_references"
    __table_args__ = (
        UniqueConstraint(
            "project_id", "shot_number", "slot", name="uq_shot_references_slot"
        ),
    )

    id: Mapped[uuid.UUID] = mapped_column(Uuid, primary_key=True, default=uuid.uuid4)
    project_id: Mapped[uuid.UUID] = mapped_column(
        ForeignKey("projects.id"), index=True
    )
    shot_number: Mapped[int] = mapped_column(Integer)
    # 固定坑位：three_view / first_frame / last_frame / key_frame / prop
    slot: Mapped[str] = mapped_column(String(32))
    filename: Mapped[str] = mapped_column(String(255))
    mime_type: Mapped[str] = mapped_column(String(100))
    storage_uri: Mapped[str] = mapped_column(Text)
    size_bytes: Mapped[int] = mapped_column(Integer, default=0)
    # upload=电脑上传；library=从素材库导入
    source: Mapped[str] = mapped_column(String(16), default="upload")
    library_item_id: Mapped[uuid.UUID | None] = mapped_column(Uuid, nullable=True)
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), default=utc_now
    )
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), default=utc_now, onupdate=utc_now
    )


class WorkflowEvent(Base):
    __tablename__ = "workflow_events"

    id: Mapped[uuid.UUID] = mapped_column(Uuid, primary_key=True, default=uuid.uuid4)
    project_id: Mapped[uuid.UUID] = mapped_column(
        ForeignKey("projects.id"), index=True
    )
    workflow_run_id: Mapped[uuid.UUID] = mapped_column(
        ForeignKey("workflow_runs.id"), index=True
    )
    event_type: Mapped[str] = mapped_column(String(100))
    payload_json: Mapped[dict[str, Any]] = mapped_column(JSON)
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), default=utc_now
    )
