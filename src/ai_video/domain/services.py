import uuid
from dataclasses import dataclass
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Literal

from sqlalchemy import Select, delete, func, select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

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
from ai_video.domain.models import (
    Artifact,
    Asset,
    GenerationJob,
    IntakeSession,
    Project,
    ReferenceSlot,
    ReviewDecision,
    Shot,
    WorkflowEvent,
    WorkflowRun,
)
from ai_video.domain.schemas import (
    ArtifactRead,
    GenerationJobRead,
    ProgressRead,
    ShotRead,
    WorkflowEventRead,
    WorkflowRunRead,
)


ACTIVE_RUN_STATUSES = (
    WorkflowRunStatus.RUNNING,
    WorkflowRunStatus.AWAITING_REVIEW,
    WorkflowRunStatus.AWAITING_SHOT_REVIEW,
)

TERMINAL_RUN_STATUSES = (
    WorkflowRunStatus.CONTENT_APPROVED,
    WorkflowRunStatus.SHOT_APPROVED,
    WorkflowRunStatus.SHOTS_APPROVED,
    WorkflowRunStatus.PARTIAL_FAILED,
    WorkflowRunStatus.READY_FOR_COMPOSE,
    WorkflowRunStatus.COMPOSED,
    WorkflowRunStatus.FAILED,
)

FIRST_FRAME_SLOT_TYPE = "first_frame"

ROLE_TO_ARTIFACT_TYPE: dict[str, ArtifactType] = {
    "research": ArtifactType.RESEARCH,
    "script": ArtifactType.SCRIPT,
    "storyboard": ArtifactType.STORYBOARD,
}
ROLE_ORDER = [
    "research",
    "script",
    "storyboard",
]


class ActiveRunExistsError(RuntimeError):
    """项目已有尚未结束的工作流运行。"""


class PartialFailedBlocksNewRunError(RuntimeError):
    """项目仍是部分失败。新开运行会让失败镜头的 retry 绑错工作流。"""


class TerminalProjectBlocksNewRunError(RuntimeError):
    """项目已是 shots_approved 或 composed，禁止再开新运行。"""


class ComposeNotReadyError(RuntimeError):
    """齐套门槛未过。自动路径应静默跳过，POST 路径映射 409。"""


@dataclass
class ComposeAttempt:
    """一次合成尝试的结果。未齐套的自动路径只置 skipped_unready。"""

    performed: bool
    succeeded: bool
    skipped_unready: bool
    asset_id: uuid.UUID | None
    error: str | None


def create_project(
    session: Session,
    title: str,
    source_prompt: str,
    *,
    target_duration: int = 60,
    aspect_ratio: str = "16:9",
    resolution: str = "1920x1080",
    frame_rate: float = 30.0,
    language: str = "zh-CN",
) -> Project:
    project = Project(
        id=uuid.uuid4(),
        title=title,
        source_prompt=source_prompt,
        status=ProjectStatus.CREATED,
        target_duration=target_duration,
        aspect_ratio=aspect_ratio,
        resolution=resolution,
        frame_rate=frame_rate,
        language=language,
    )
    session.add(project)
    return project


def delete_project_tree(session: Session, project_id: uuid.UUID) -> list[str] | None:
    """删掉项目和挂在上面的对话。返回素材路径；项目不存在时返回 None。"""
    project = session.get(Project, project_id)
    if project is None:
        return None
    uris = list(
        session.scalars(select(Asset.storage_uri).where(Asset.project_id == project_id)).all()
    )
    session.execute(delete(IntakeSession).where(IntakeSession.project_id == project_id))
    session.execute(delete(WorkflowEvent).where(WorkflowEvent.project_id == project_id))
    session.execute(delete(ReviewDecision).where(ReviewDecision.project_id == project_id))
    session.execute(delete(ReferenceSlot).where(ReferenceSlot.project_id == project_id))
    session.execute(delete(Asset).where(Asset.project_id == project_id))
    session.execute(delete(GenerationJob).where(GenerationJob.project_id == project_id))
    session.execute(delete(Shot).where(Shot.project_id == project_id))
    session.execute(delete(Artifact).where(Artifact.project_id == project_id))
    session.execute(delete(WorkflowRun).where(WorkflowRun.project_id == project_id))
    session.delete(project)
    session.flush()
    return uris


def get_project(session: Session, project_id: uuid.UUID) -> Project | None:
    return session.get(Project, project_id)


def _active_run_query(project_id: uuid.UUID) -> Select[tuple[WorkflowRun]]:
    return (
        select(WorkflowRun)
        .where(
            WorkflowRun.project_id == project_id,
            WorkflowRun.status.in_(ACTIVE_RUN_STATUSES),
        )
        .order_by(WorkflowRun.started_at.desc(), WorkflowRun.id.desc())
        .limit(1)
    )


def get_active_run(
    session: Session, project_id: uuid.UUID
) -> WorkflowRun | None:
    session.flush()
    return session.scalar(_active_run_query(project_id))


def start_run(session: Session, project_id: uuid.UUID) -> WorkflowRun:
    """新开一条工作流运行。

    项目状态为 ``partial_failed`` 时拒绝。失败镜头的媒体任务和
    checkpoint 都在原运行上，此时再 ``start_run`` 会造出更新的无关运行，
    retry 无法安全绑定。须先 ``POST /shots/{id}/retry``，等项目离开
    ``partial_failed`` 之后才能新开。

    项目状态为 ``shots_approved`` 或 ``composed`` 时也拒绝，避免再开一轮
    覆盖已齐套镜头或已合成成片。
    """
    # 锁定项目行，使同一项目的并发启动请求串行检查活动运行。
    project = session.scalar(
        select(Project).where(Project.id == project_id).with_for_update()
    )
    if project is None:
        raise ValueError(f"项目不存在：{project_id}")
    if project.status == ProjectStatus.PARTIAL_FAILED:
        raise PartialFailedBlocksNewRunError(
            f"项目处于部分失败，不能新开运行：{project_id}"
        )
    if project.status in {
        ProjectStatus.SHOTS_APPROVED,
        ProjectStatus.COMPOSED,
    }:
        raise TerminalProjectBlocksNewRunError(
            f"项目已处于终态，不能新开运行：{project_id}"
        )
    if get_active_run(session, project_id) is not None:
        raise ActiveRunExistsError(f"项目已有活动运行：{project_id}")

    run_id = uuid.uuid4()
    run = WorkflowRun(
        id=run_id,
        project_id=project_id,
        thread_id=str(run_id),
        status=WorkflowRunStatus.RUNNING,
        current_stage="create_or_load_context",
    )
    project.status = ProjectStatus.RUNNING
    session.add(run)
    # 模型未声明 ORM relationship，先落库以满足事件的外键顺序。
    session.flush()
    append_event(
        session,
        project_id=project_id,
        workflow_run_id=run_id,
        event_type="run_started",
        payload_json={},
    )
    return run


def set_run_stage(
    session: Session,
    run: WorkflowRun,
    stage: str,
    status: WorkflowRunStatus,
) -> None:
    run.current_stage = stage
    run.status = status
    if status in TERMINAL_RUN_STATUSES:
        run.finished_at = datetime.now(timezone.utc)
    else:
        run.finished_at = None

    project = session.get(Project, run.project_id)
    if project is None:
        raise ValueError(f"项目不存在：{run.project_id}")
    project.status = ProjectStatus(status.value)


def mark_run_failed(
    session: Session,
    run: WorkflowRun,
    error: Exception,
    *,
    operation: str,
) -> None:
    """将图执行失败持久化为终态，并留下可诊断事件。"""
    error_message = str(error) or error.__class__.__name__
    run.last_error = error_message
    set_run_stage(
        session,
        run,
        run.current_stage,
        WorkflowRunStatus.FAILED,
    )
    append_event(
        session,
        project_id=run.project_id,
        workflow_run_id=run.id,
        event_type="run_failed",
        payload_json={
            "operation": operation,
            "error": error_message,
            "error_type": error.__class__.__name__,
        },
    )


def create_artifact(
    session: Session,
    *,
    project_id: uuid.UUID,
    artifact_type: ArtifactType,
    title: str,
    content_json: dict[str, Any],
    schema_version: str,
    status: ArtifactStatus = ArtifactStatus.DRAFT,
    created_by_task_id: str | None = None,
    version_number: int | None = None,
) -> Artifact:
    if version_number is None:
        session.flush()
        latest_version = session.scalar(
            select(func.max(Artifact.version_number)).where(
                Artifact.project_id == project_id,
                Artifact.artifact_type == artifact_type,
            )
        )
        version_number = (latest_version or 0) + 1

    artifact = Artifact(
        id=uuid.uuid4(),
        project_id=project_id,
        artifact_type=artifact_type,
        title=title,
        version_number=version_number,
        status=status,
        content_json=content_json,
        schema_version=schema_version,
        created_by_task_id=created_by_task_id,
    )
    try:
        # SAVEPOINT 只回滚竞争中失败的 INSERT，避免使调用方的整个事务失效。
        with session.begin_nested():
            session.add(artifact)
            session.flush()
    except IntegrityError:
        if created_by_task_id is None:
            raise
        existing = get_artifact_by_task_id(
            session,
            project_id,
            created_by_task_id,
        )
        if existing is None:
            raise
        return existing
    return artifact


def list_artifacts(
    session: Session, project_id: uuid.UUID
) -> list[Artifact]:
    session.flush()
    return list(
        session.scalars(
            select(Artifact)
            .where(Artifact.project_id == project_id)
            .order_by(Artifact.created_at, Artifact.id)
        )
    )


def get_artifact(
    session: Session, artifact_id: uuid.UUID
) -> Artifact | None:
    return session.get(Artifact, artifact_id)


def get_artifact_by_task_id(
    session: Session,
    project_id: uuid.UUID,
    task_id: str,
) -> Artifact | None:
    session.flush()
    return session.scalar(
        select(Artifact)
        .where(
            Artifact.project_id == project_id,
            Artifact.created_by_task_id == task_id,
        )
        .order_by(Artifact.created_at, Artifact.id)
        .limit(1)
    )


def supersede_artifacts_from_role(
    session: Session,
    project_id: uuid.UUID,
    redo_from: str,
    artifact_ids: list[uuid.UUID],
) -> None:
    try:
        start_index = ROLE_ORDER.index(redo_from)
    except ValueError as error:
        raise ValueError(f"未知内容角色：{redo_from}") from error

    if not artifact_ids:
        return
    session.flush()
    affected_types = [
        ROLE_TO_ARTIFACT_TYPE[role] for role in ROLE_ORDER[start_index:]
    ]
    artifacts = session.scalars(
        select(Artifact).where(
            Artifact.project_id == project_id,
            Artifact.id.in_(artifact_ids),
            Artifact.artifact_type.in_(affected_types),
            Artifact.status != ArtifactStatus.SUPERSEDED,
        )
    )
    for artifact in artifacts:
        artifact.status = ArtifactStatus.SUPERSEDED


def _set_content_artifact_status(
    session: Session,
    project_id: uuid.UUID,
    artifact_ids: list[uuid.UUID],
    status: ArtifactStatus,
) -> None:
    if not artifact_ids:
        return
    session.flush()
    artifacts = session.scalars(
        select(Artifact).where(
            Artifact.project_id == project_id,
            Artifact.id.in_(artifact_ids),
        )
    )
    for artifact in artifacts:
        artifact.status = status


def mark_content_chain_pending_review(
    session: Session,
    project_id: uuid.UUID,
    artifact_ids: list[uuid.UUID],
) -> None:
    _set_content_artifact_status(
        session,
        project_id,
        artifact_ids,
        ArtifactStatus.PENDING_REVIEW,
    )


def approve_content_artifacts(
    session: Session,
    project_id: uuid.UUID,
    artifact_ids: list[uuid.UUID],
) -> None:
    _set_content_artifact_status(
        session,
        project_id,
        artifact_ids,
        ArtifactStatus.APPROVED,
    )


def task_id_for(
    role: str,
    workflow_run_id: uuid.UUID,
    generation: int,
) -> str:
    return f"{workflow_run_id}:{role}:gen{generation}"


def is_voiceover(artifact: Artifact) -> bool:
    """这份 SCRIPT 成果是不是「口播稿」（kind=voiceover，带 segments）。"""
    content = artifact.content_json or {}
    return (
        artifact.artifact_type == ArtifactType.SCRIPT
        and artifact.status != ArtifactStatus.SUPERSEDED
        and (content.get("kind") == "voiceover" or artifact.title == "口播稿")
        and isinstance(content.get("segments"), list)
    )


def latest_voiceover(session: Session, project_id: uuid.UUID) -> Artifact | None:
    rows = session.scalars(
        select(Artifact)
        .where(
            Artifact.project_id == project_id,
            Artifact.artifact_type == ArtifactType.SCRIPT,
            Artifact.status != ArtifactStatus.SUPERSEDED,
        )
        .order_by(Artifact.version_number.desc(), Artifact.created_at.desc())
    )
    for item in rows:
        if is_voiceover(item):
            return item
    return None


def latest_storyboard(session: Session, project_id: uuid.UUID) -> Artifact | None:
    return session.scalar(
        select(Artifact)
        .where(
            Artifact.project_id == project_id,
            Artifact.artifact_type == ArtifactType.STORYBOARD,
            Artifact.status != ArtifactStatus.SUPERSEDED,
        )
        .order_by(Artifact.version_number.desc(), Artifact.created_at.desc())
        .limit(1)
    )


def supersede_pending_content(
    session: Session, project_id: uuid.UUID
) -> int:
    artifacts = list(
        session.scalars(
            select(Artifact).where(
                Artifact.project_id == project_id,
                Artifact.artifact_type == ArtifactType.CONTENT_BUNDLE,
                Artifact.status == ArtifactStatus.PENDING_REVIEW,
            )
        )
    )
    for artifact in artifacts:
        artifact.status = ArtifactStatus.SUPERSEDED
    return len(artifacts)


def create_review(
    session: Session,
    *,
    project_id: uuid.UUID,
    workflow_run_id: uuid.UUID,
    target_type: str,
    target_id: uuid.UUID,
    decision: ReviewDecisionType,
    comment: str | None = None,
) -> ReviewDecision:
    review = ReviewDecision(
        id=uuid.uuid4(),
        project_id=project_id,
        workflow_run_id=workflow_run_id,
        target_type=target_type,
        target_id=target_id,
        decision=decision,
        comment=comment,
    )
    session.add(review)
    return review


def media_job_idempotency_key(
    workflow_run_id: uuid.UUID,
    shot_number: int,
    kind: Literal["image", "video"],
    generation: int,
) -> str:
    if kind not in ("image", "video"):
        raise ValueError(f"媒体任务类型必须是 image 或 video：{kind}")
    if shot_number < 1:
        raise ValueError(f"镜头序号必须从 1 开始：{shot_number}")
    return f"{workflow_run_id}:shot{shot_number}:{kind}:gen{generation}"


def speech_job_idempotency_key(
    workflow_run_id: uuid.UUID,
    shot_number: int,
    generation: int,
) -> str:
    return f"{workflow_run_id}:shot{shot_number}:speech:gen{generation}"


def compose_job_idempotency_key(
    workflow_run_id: uuid.UUID, generation: int
) -> str:
    return f"{workflow_run_id}:compose:gen{generation}"


def shots_ready_for_compose(shots: list[Shot]) -> bool:
    """空列表 False。每镜 approved + audio ready|skipped。"""
    if not shots:
        return False
    for shot in shots:
        status = (
            shot.status.value
            if isinstance(shot.status, ShotStatus)
            else str(shot.status)
        )
        if status != ShotStatus.APPROVED.value:
            return False
        if shot.approved_video_asset_id is None:
            return False
        audio = (
            shot.audio_status.value
            if isinstance(shot.audio_status, AudioStatus)
            else str(shot.audio_status)
        )
        if audio == AudioStatus.READY.value:
            if shot.audio_asset_id is None:
                return False
        elif audio != AudioStatus.SKIPPED.value:
            return False
    return True


def next_compose_generation(
    session: Session, workflow_run_id: uuid.UUID
) -> int:
    """已有 compose Job 的最大 gen+1，没有则为 0。"""
    session.flush()
    keys = session.scalars(
        select(GenerationJob.idempotency_key).where(
            GenerationJob.workflow_run_id == workflow_run_id,
        )
    )
    highest = -1
    for key in keys:
        text = str(key)
        if ":compose:" not in text:
            continue
        _head, separator, tail = text.rpartition(":gen")
        if separator and tail.isdigit():
            highest = max(highest, int(tail))
    return highest + 1


def _shots_for_compose(
    session: Session,
    project_id: uuid.UUID,
    shot_ids: list[uuid.UUID],
) -> list[Shot] | None:
    """按传入顺序取出本次物化镜。缺行或不属于项目则视为不齐套。"""
    shots: list[Shot] = []
    for shot_id in shot_ids:
        shot = session.get(Shot, shot_id)
        if shot is None or shot.project_id != project_id:
            return None
        shots.append(shot)
    return shots


def _compose_shot_payloads(session: Session, shots: list[Shot]) -> list[dict[str, Any]]:
    payloads: list[dict[str, Any]] = []
    for shot in shots:
        video = (
            session.get(Asset, shot.approved_video_asset_id)
            if shot.approved_video_asset_id is not None
            else None
        )
        audio = (
            shot.audio_status.value
            if isinstance(shot.audio_status, AudioStatus)
            else str(shot.audio_status)
        )
        skipped = audio != AudioStatus.READY.value
        audio_uri = None
        if not skipped and shot.audio_asset_id is not None:
            audio_asset = session.get(Asset, shot.audio_asset_id)
            audio_uri = audio_asset.storage_uri if audio_asset else None
        payloads.append(
            {
                "shot_number": shot.shot_number,
                "video_uri": video.storage_uri if video else None,
                "audio_uri": audio_uri,
                "duration_seconds": shot.duration_seconds,
                "audio_skipped": skipped,
            }
        )
    return payloads


def _keep_shots_approved(session: Session, run: WorkflowRun) -> None:
    if run.status != WorkflowRunStatus.SHOTS_APPROVED:
        set_run_stage(
            session, run, "shots_approved", WorkflowRunStatus.SHOTS_APPROVED
        )


def compose_if_ready(
    session: Session,
    *,
    project_id: uuid.UUID,
    workflow_run_id: uuid.UUID,
    shot_ids: list[uuid.UUID],
    storage_root: Path,
    require_ready: bool,
) -> ComposeAttempt:
    """门槛过则落 compose Job 并调合成器；自动路径未齐则静默跳过。"""
    from ai_video.compose.runtime import get_composer
    from ai_video.config import get_settings

    session.flush()
    shots = _shots_for_compose(session, project_id, shot_ids)
    ready = shots is not None and shots_ready_for_compose(shots)
    if not ready:
        if require_ready:
            raise ComposeNotReadyError("镜头尚未齐套，不能合成")
        return ComposeAttempt(
            performed=False,
            succeeded=False,
            skipped_unready=True,
            asset_id=None,
            error=None,
        )
    assert shots is not None

    run = session.get(WorkflowRun, workflow_run_id)
    if run is None or run.project_id != project_id:
        raise ValueError(f"工作流运行不存在或不属于项目：{workflow_run_id}")

    settings = get_settings()
    generation = next_compose_generation(session, workflow_run_id)
    job, _created = get_or_create_generation_job(
        session,
        project_id=project_id,
        workflow_run_id=workflow_run_id,
        job_type="compose",
        idempotency_key=compose_job_idempotency_key(workflow_run_id, generation),
        provider=settings.compose_mode,
    )
    session.flush()
    output_path = (
        Path(storage_root) / str(project_id) / "compose" / f"{job.id}.mp4"
    )
    payloads = _compose_shot_payloads(session, shots)
    silent_shots = [
        {
            "shot_id": str(shot.id),
            "shot_number": shot.shot_number,
            "duration_seconds": shot.duration_seconds,
        }
        for shot, payload in zip(shots, payloads)
        if payload["audio_skipped"]
    ]
    try:
        composer = get_composer()
        composer.compose(shots=payloads, output_path=output_path)
        if not output_path.is_file() or output_path.stat().st_size <= 0:
            raise RuntimeError("成片输出为空")
    except Exception as error:
        error_message = str(error) or error.__class__.__name__
        job.status = GenerationJobStatus.FAILED
        job.error_message = error_message
        _keep_shots_approved(session, run)
        append_event(
            session,
            project_id=project_id,
            workflow_run_id=workflow_run_id,
            event_type="compose_failed",
            payload_json={
                "error": error_message,
                "error_type": error.__class__.__name__,
                "job_id": str(job.id),
            },
        )
        return ComposeAttempt(
            performed=True,
            succeeded=False,
            skipped_unready=False,
            asset_id=None,
            error=error_message,
        )

    storage_uri = str(output_path)
    mark_job_succeeded(session, job, storage_uri)
    asset = create_asset(
        session,
        project_id=project_id,
        media_type=MediaType.COMPOSITION,
        storage_uri=storage_uri,
        mime_type="video/mp4",
        created_by_job_id=job.id,
    )
    session.flush()
    set_run_stage(session, run, "composed", WorkflowRunStatus.COMPOSED)
    append_event(
        session,
        project_id=project_id,
        workflow_run_id=workflow_run_id,
        event_type="compose_succeeded",
        payload_json={
            "asset_id": str(asset.id),
            "job_id": str(job.id),
            "generation": generation,
            "silent_shots": silent_shots,
        },
    )
    return ComposeAttempt(
        performed=True,
        succeeded=True,
        skipped_unready=False,
        asset_id=asset.id,
        error=None,
    )


def summarize_composition_status(
    session: Session,
    project_id: uuid.UUID,
    run: WorkflowRun | None,
) -> tuple[str, uuid.UUID | None]:
    """成片 progress：ready / failed / idle。不把 audio 事件当合成失败。"""
    session.flush()
    if run is None:
        return "idle", None

    jobs = list(
        session.scalars(
            select(GenerationJob)
            .where(
                GenerationJob.workflow_run_id == run.id,
                GenerationJob.job_type == "compose",
            )
            .order_by(
                GenerationJob.created_at.desc(), GenerationJob.id.desc()
            )
        )
    )
    succeeded_ids = {
        job.id
        for job in jobs
        if (
            job.status == GenerationJobStatus.SUCCEEDED
            or getattr(job.status, "value", job.status)
            == GenerationJobStatus.SUCCEEDED.value
        )
    }
    assets = list(
        session.scalars(
            select(Asset)
            .where(
                Asset.project_id == project_id,
                Asset.media_type == MediaType.COMPOSITION,
            )
            .order_by(Asset.created_at.desc(), Asset.id.desc())
        )
    )
    for asset in assets:
        if asset.created_by_job_id in succeeded_ids:
            return "ready", asset.id

    if jobs:
        latest = jobs[0]
        latest_status = (
            latest.status.value
            if isinstance(latest.status, GenerationJobStatus)
            else str(latest.status)
        )
        if latest_status == GenerationJobStatus.FAILED.value:
            return "failed", None

    latest_compose_event = session.scalar(
        select(WorkflowEvent)
        .where(
            WorkflowEvent.workflow_run_id == run.id,
            WorkflowEvent.event_type.in_(
                ("compose_failed", "compose_succeeded")
            ),
        )
        .order_by(WorkflowEvent.created_at.desc(), WorkflowEvent.id.desc())
        .limit(1)
    )
    if (
        latest_compose_event is not None
        and latest_compose_event.event_type == "compose_failed"
    ):
        return "failed", None
    return "idle", None


def resolve_shot_dialogue_text(
    dialogue_json: dict[str, Any],
    *,
    dialogue_ref: str | None,
    shot_number: int,
) -> str | None:
    """从当前对白 JSON 取出一镜文本；空串视为无对白。"""
    segments = dialogue_json.get("segments")
    if not isinstance(segments, list):
        return None

    hit: dict[str, Any] | None = None
    if dialogue_ref:
        for segment in segments:
            if not isinstance(segment, dict):
                continue
            if (
                segment.get("dialogue_ref") == dialogue_ref
                or segment.get("id") == dialogue_ref
            ):
                hit = segment
                break
    else:
        for segment in segments:
            if not isinstance(segment, dict):
                continue
            if segment.get("shot_number") == shot_number:
                hit = segment
                break
    if hit is None:
        return None

    raw = hit.get("text")
    if raw is None:
        raw = hit.get("content")
    if raw is None:
        return None
    text = str(raw).strip()
    return text or None


def summarize_audio_status(shots: list[Shot]) -> str:
    """按镜声音状态汇总到 progress.audio_status。"""
    if not shots:
        return AudioStatus.PENDING.value
    values = [
        item.audio_status.value
        if isinstance(item.audio_status, AudioStatus)
        else str(item.audio_status)
        for item in shots
    ]
    if any(value == AudioStatus.FAILED.value for value in values):
        return "partial_failed"
    if any(value == AudioStatus.GENERATING.value for value in values):
        return AudioStatus.GENERATING.value
    if any(value == AudioStatus.PENDING.value for value in values):
        return AudioStatus.PENDING.value
    return AudioStatus.READY.value


def get_or_create_generation_job(
    session: Session,
    *,
    project_id: uuid.UUID,
    workflow_run_id: uuid.UUID,
    job_type: str,
    idempotency_key: str,
    provider: str,
) -> tuple[GenerationJob, bool]:
    session.flush()
    existing = session.scalar(
        select(GenerationJob).where(
            GenerationJob.idempotency_key == idempotency_key
        )
    )
    if existing is not None:
        return existing, False

    job = GenerationJob(
        id=uuid.uuid4(),
        project_id=project_id,
        workflow_run_id=workflow_run_id,
        job_type=job_type,
        status=GenerationJobStatus.SUBMITTED,
        idempotency_key=idempotency_key,
        provider=provider,
    )
    try:
        # 唯一键处理跨会话并发；保存点避免破坏调用者的整个事务。
        with session.begin_nested():
            session.add(job)
            session.flush()
    except IntegrityError:
        existing = session.scalar(
            select(GenerationJob).where(
                GenerationJob.idempotency_key == idempotency_key
            )
        )
        if existing is None:
            raise
        return existing, False
    return job, True


def get_or_create_mock_media_job(
    session: Session,
    *,
    project_id: uuid.UUID,
    workflow_run_id: uuid.UUID,
    idempotency_key: str,
) -> tuple[GenerationJob, bool]:
    job, created = get_or_create_generation_job(
        session,
        project_id=project_id,
        workflow_run_id=workflow_run_id,
        job_type="mock_video",
        idempotency_key=idempotency_key,
        provider="mock",
    )
    if created and not job.provider_task_id:
        job.provider_task_id = f"mock-{uuid.uuid4()}"
    return job, created


def create_shot(
    session: Session,
    *,
    project_id: uuid.UUID,
    shot_number: int,
    sort_order: int | None = None,
    duration_seconds: float | None = None,
    visual_description: str | None = None,
    dialogue_ref: str | None = None,
    status: ShotStatus = ShotStatus.PENDING,
) -> Shot:
    shot = Shot(
        id=uuid.uuid4(),
        project_id=project_id,
        shot_number=shot_number,
        duration_seconds=duration_seconds,
        visual_description=visual_description,
        dialogue_ref=dialogue_ref,
        status=status,
        sort_order=shot_number if sort_order is None else sort_order,
    )
    session.add(shot)
    return shot


def get_shot(session: Session, shot_id: uuid.UUID) -> Shot | None:
    return session.get(Shot, shot_id)


def list_shots_for_project(
    session: Session, project_id: uuid.UUID
) -> list[Shot]:
    session.flush()
    return list(
        session.scalars(
            select(Shot)
            .where(Shot.project_id == project_id)
            .order_by(Shot.sort_order, Shot.shot_number, Shot.id)
        )
    )


def preview_video_asset_id_for_shot(
    session: Session, shot: Shot
) -> uuid.UUID | None:
    if shot.approved_video_asset_id is not None:
        return shot.approved_video_asset_id
    marker = f":shot{shot.shot_number}:video:"
    job = session.scalar(
        select(GenerationJob)
        .where(
            GenerationJob.project_id == shot.project_id,
            GenerationJob.job_type == "video",
            GenerationJob.status == GenerationJobStatus.SUCCEEDED,
            GenerationJob.idempotency_key.contains(marker),
        )
        .order_by(GenerationJob.created_at.desc(), GenerationJob.id.desc())
        .limit(1)
    )
    if job is None:
        return None
    asset = session.scalar(
        select(Asset)
        .where(
            Asset.created_by_job_id == job.id,
            Asset.media_type == MediaType.VIDEO,
        )
        .order_by(Asset.created_at.desc(), Asset.id.desc())
        .limit(1)
    )
    return None if asset is None else asset.id


def serialize_shot(session: Session, shot: Shot) -> ShotRead:
    data = ShotRead.model_validate(shot)
    return data.model_copy(
        update={
            "preview_video_asset_id": preview_video_asset_id_for_shot(
                session, shot
            )
        }
    )


@dataclass(frozen=True)
class CappedStoryboardShots:
    """按列表顺序保留的分镜条目。shot_number 已重写为 1..N。"""

    shots: list[dict[str, Any]]
    original_count: int

    @property
    def kept_count(self) -> int:
        return len(self.shots)

    @property
    def truncated(self) -> bool:
        return self.original_count > self.kept_count


@dataclass(frozen=True)
class MaterializedShots:
    """物化结果。截断时由调用方写 shots_truncated，本函数不写事件。"""

    shot_ids: list[uuid.UUID]
    original_count: int
    kept_count: int

    @property
    def truncated(self) -> bool:
        return self.original_count > self.kept_count


def _optional_text(value: Any) -> str | None:
    if value is None:
        return None
    return str(value)


def _shot_fields(raw: dict[str, Any]) -> dict[str, Any]:
    duration = raw.get("duration_seconds")
    return {
        "duration_seconds": None if duration is None else float(duration),
        "visual_description": _optional_text(raw.get("visual_description")),
        "dialogue_ref": _optional_text(raw.get("dialogue_ref")),
    }


def list_storyboard_shots_capped(
    content_json: dict[str, Any],
    *,
    limit: int,
) -> CappedStoryboardShots:
    """按数组顺序取前 limit 条，并自行分配 shot_number=1..N。

    不信任 JSON 里的 shot_number，重复或乱序编号都会被丢掉。
    """
    if limit < 1:
        raise ValueError(f"镜头上限必须 >= 1：{limit}")
    raw_shots = content_json.get("shots") or []
    if not isinstance(raw_shots, list):
        raise ValueError("分镜 shots 必须是列表")
    kept: list[dict[str, Any]] = []
    for offset, raw in enumerate(raw_shots[:limit]):
        if not isinstance(raw, dict):
            raise ValueError(f"分镜条目必须是对象：第 {offset + 1} 条")
        kept.append({"shot_number": offset + 1, **_shot_fields(raw)})
    return CappedStoryboardShots(shots=kept, original_count=len(raw_shots))


def _find_project_shot(
    session: Session, project_id: uuid.UUID, shot_number: int
) -> Shot | None:
    session.flush()
    return session.scalar(
        select(Shot).where(
            Shot.project_id == project_id,
            Shot.shot_number == shot_number,
        )
    )


# 上一轮已经收束的镜头。同一次运行里的 pending / generating / awaiting_review
# 不在此列，重复物化必须保持幂等。
_PRIOR_ROUND_SHOT_STATUSES = frozenset(
    {
        ShotStatus.APPROVED,
        ShotStatus.FAILED,
        ShotStatus.REJECTED,
    }
)


def _refresh_prior_round_shot(shot: Shot, raw: dict[str, Any]) -> None:
    """新开一轮时把终态镜头打回 pending，并采用当前分镜。

    不重置进行中的镜头。rejected 在同一次运行的重做窗口里也会出现，
    但物化只发生在媒体 fan-out 之前，此时还没有镜内重做。
    """
    if shot.status not in _PRIOR_ROUND_SHOT_STATUSES:
        return
    fields = _shot_fields(raw)
    shot.status = ShotStatus.PENDING
    shot.approved_video_asset_id = None
    shot.audio_status = AudioStatus.PENDING
    shot.audio_asset_id = None
    shot.duration_seconds = fields["duration_seconds"]
    shot.visual_description = fields["visual_description"]
    shot.dialogue_ref = fields["dialogue_ref"]


def get_or_create_shots(
    session: Session,
    *,
    project_id: uuid.UUID,
    shots: list[dict[str, Any]],
) -> list[uuid.UUID]:
    """按 shot_number 创建缺失镜头。

    上一轮 approved / failed / rejected 会回到 pending，清掉
    approved_video_asset_id，并用当前分镜刷新画面字段。
    pending / generating / awaiting_review 只复用 id。
    """
    ids: list[uuid.UUID] = []
    for raw in shots:
        if not isinstance(raw, dict):
            raise ValueError("镜头条目必须是对象")
        shot_number = int(raw["shot_number"])
        if shot_number < 1:
            raise ValueError(f"镜头序号必须从 1 开始：{shot_number}")
        existing = _find_project_shot(session, project_id, shot_number)
        if existing is not None:
            _refresh_prior_round_shot(existing, raw)
            ids.append(existing.id)
            continue
        fields = _shot_fields(raw)
        try:
            with session.begin_nested():
                shot = create_shot(
                    session,
                    project_id=project_id,
                    shot_number=shot_number,
                    duration_seconds=fields["duration_seconds"],
                    visual_description=fields["visual_description"],
                    dialogue_ref=fields["dialogue_ref"],
                    status=ShotStatus.PENDING,
                )
                session.flush()
        except IntegrityError:
            existing = _find_project_shot(session, project_id, shot_number)
            if existing is None:
                raise
            _refresh_prior_round_shot(existing, raw)
            ids.append(existing.id)
            continue
        ids.append(shot.id)
    return ids


def materialize_all_shots(
    session: Session,
    *,
    project_id: uuid.UUID,
    content_json: dict[str, Any],
    limit: int,
) -> MaterializedShots:
    """截断分镜并物化 Shot 行。不写 shots_truncated，调用方按 truncated 决定。

    复用上一轮终态镜头时重置为 pending，同一次运行中的进行中镜头保持原状。
    """
    capped = list_storyboard_shots_capped(content_json, limit=limit)
    shot_ids = get_or_create_shots(
        session, project_id=project_id, shots=capped.shots
    )
    return MaterializedShots(
        shot_ids=shot_ids,
        original_count=capped.original_count,
        kept_count=capped.kept_count,
    )


def get_or_create_first_frame_slot(
    session: Session,
    *,
    project_id: uuid.UUID,
    shot_id: uuid.UUID,
) -> tuple[ReferenceSlot, bool]:
    session.flush()
    existing = session.scalar(
        select(ReferenceSlot).where(
            ReferenceSlot.shot_id == shot_id,
            ReferenceSlot.slot_type == FIRST_FRAME_SLOT_TYPE,
        )
    )
    if existing is not None:
        return existing, False

    slot = ReferenceSlot(
        id=uuid.uuid4(),
        project_id=project_id,
        shot_id=shot_id,
        slot_type=FIRST_FRAME_SLOT_TYPE,
        required=True,
        status=ReferenceSlotStatus.MISSING,
    )
    try:
        with session.begin_nested():
            session.add(slot)
            session.flush()
    except IntegrityError:
        existing = session.scalar(
            select(ReferenceSlot).where(
                ReferenceSlot.shot_id == shot_id,
                ReferenceSlot.slot_type == FIRST_FRAME_SLOT_TYPE,
            )
        )
        if existing is None:
            raise
        return existing, False
    return slot, True


def create_asset(
    session: Session,
    *,
    project_id: uuid.UUID,
    media_type: MediaType,
    storage_uri: str,
    mime_type: str | None = None,
    width: int | None = None,
    height: int | None = None,
    duration_seconds: float | None = None,
    created_by_job_id: uuid.UUID | None = None,
) -> Asset:
    asset = Asset(
        id=uuid.uuid4(),
        project_id=project_id,
        media_type=media_type,
        storage_uri=storage_uri,
        mime_type=mime_type,
        width=width,
        height=height,
        duration_seconds=duration_seconds,
        created_by_job_id=created_by_job_id,
    )
    session.add(asset)
    return asset


def get_asset(session: Session, asset_id: uuid.UUID) -> Asset | None:
    return session.get(Asset, asset_id)


def resolve_asset_file_path(storage_root: str, storage_uri: str) -> Path | None:
    """把素材 URI 解析成 STORAGE_ROOT 内的真实文件。

    写入侧常存 `str(output_path)`：可能是绝对路径，也可能是相对
    cwd 的 `storage/...`。后者不能再拼一次 root，否则会翻倍 404。
    """
    root = Path(storage_root).resolve()
    raw = Path(storage_uri)
    candidates = [raw] if raw.is_absolute() else [root / raw, raw]
    for candidate in candidates:
        try:
            resolved = candidate.resolve()
        except OSError:
            continue
        if not resolved.is_relative_to(root):
            continue
        if resolved.is_file():
            return resolved
    return None


def bind_slot_asset(
    session: Session, slot: ReferenceSlot, asset_id: uuid.UUID
) -> None:
    slot.selected_asset_id = asset_id
    slot.status = ReferenceSlotStatus.READY
    session.flush()


def mark_shot_status(
    session: Session,
    shot: Shot,
    status: ShotStatus,
    *,
    approved_video_asset_id: uuid.UUID | None = None,
) -> None:
    shot.status = status
    if approved_video_asset_id is not None:
        shot.approved_video_asset_id = approved_video_asset_id
    session.flush()


def mark_shot_audio(
    session: Session,
    shot: Shot,
    status: AudioStatus,
    *,
    audio_asset_id: uuid.UUID | None = None,
) -> None:
    shot.audio_status = status
    if audio_asset_id is not None:
        shot.audio_asset_id = audio_asset_id
    session.flush()


def mark_job_succeeded(
    session: Session, job: GenerationJob, result_uri: str
) -> None:
    job.status = GenerationJobStatus.SUCCEEDED
    job.result_uri = result_uri
    job.error_message = None


def append_event(
    session: Session,
    *,
    project_id: uuid.UUID,
    workflow_run_id: uuid.UUID,
    event_type: str,
    payload_json: dict[str, Any] | None = None,
) -> WorkflowEvent:
    event = WorkflowEvent(
        id=uuid.uuid4(),
        project_id=project_id,
        workflow_run_id=workflow_run_id,
        event_type=event_type,
        payload_json=payload_json or {},
    )
    session.add(event)
    return event


def build_progress(session: Session, project_id: uuid.UUID) -> ProgressRead:
    session.flush()
    project = session.get(Project, project_id)
    if project is None:
        raise ValueError(f"项目不存在：{project_id}")

    run = session.scalar(
        select(WorkflowRun)
        .where(WorkflowRun.project_id == project_id)
        .order_by(WorkflowRun.started_at.desc(), WorkflowRun.id.desc())
        .limit(1)
    )
    artifacts = list_artifacts(session, project_id)
    jobs = list(
        session.scalars(
            select(GenerationJob)
            .where(GenerationJob.project_id == project_id)
            .order_by(GenerationJob.created_at, GenerationJob.id)
        )
    )
    events = list(
        session.scalars(
            select(WorkflowEvent)
            .where(WorkflowEvent.project_id == project_id)
            .order_by(WorkflowEvent.created_at, WorkflowEvent.id)
        )
    )
    shots = list_shots_for_project(session, project_id)
    composition_status, composition_asset_id = summarize_composition_status(
        session, project_id, run
    )
    intake = session.scalar(
        select(IntakeSession)
        .where(IntakeSession.project_id == project_id)
        .order_by(IntakeSession.updated_at.desc(), IntakeSession.id.desc())
        .limit(1)
    )
    collected = dict(intake.collected or {}) if intake is not None else {}
    return ProgressRead(
        project_id=project.id,
        status=project.status,
        current_stage=run.current_stage if run else None,
        workflow_run=WorkflowRunRead.model_validate(run) if run else None,
        artifacts=[ArtifactRead.model_validate(item) for item in artifacts],
        generation_jobs=[
            GenerationJobRead.model_validate(item) for item in jobs
        ],
        events=[WorkflowEventRead.model_validate(item) for item in events],
        shots=[serialize_shot(session, item) for item in shots],
        audio_status=summarize_audio_status(shots),
        composition_status=composition_status,
        composition_asset_id=composition_asset_id,
        collected=collected,
    )
