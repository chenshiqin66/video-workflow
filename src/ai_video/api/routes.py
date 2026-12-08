import uuid
from typing import Annotated, Any

from fastapi import APIRouter, Depends, HTTPException, status
from langgraph.types import Command
from sqlalchemy import select
from sqlalchemy.orm import Session

from ai_video.api.deps import get_graph, get_session
from ai_video.domain.enums import (
    ArtifactStatus,
    ArtifactType,
    ShotStatus,
    WorkflowRunStatus,
)
from ai_video.domain.models import (
    GenerationJob,
    ReferenceSlot,
    WorkflowEvent,
    WorkflowRun,
)
from ai_video.domain.schemas import (
    ArtifactRead,
    AssetRead,
    GenerationJobRead,
    ProgressRead,
    ProjectCreate,
    ProjectRead,
    ReferenceSlotRead,
    ReviewCreate,
    ShotRead,
    ShotReviewCreate,
    WorkflowEventRead,
    WorkflowRunRead,
)
from ai_video.domain.services import (
    ActiveRunExistsError,
    build_progress,
    create_project,
    create_review,
    get_active_run,
    get_artifact,
    get_asset,
    get_project,
    get_shot,
    list_artifacts,
    list_shots_for_project,
    mark_run_failed,
    start_run,
)


router = APIRouter(prefix="/api/v1")
SessionDep = Annotated[Session, Depends(get_session)]
GraphDep = Annotated[Any, Depends(get_graph)]


def _project_or_404(session: Session, project_id: uuid.UUID):
    project = get_project(session, project_id)
    if project is None:
        raise HTTPException(status_code=404, detail="项目不存在")
    return project


def _persist_graph_failure(
    session: Session,
    run_id: uuid.UUID,
    error: Exception,
    *,
    operation: str,
) -> None:
    """回滚当前请求事务后，持久化图执行失败。"""
    session.rollback()
    run = session.get(WorkflowRun, run_id, populate_existing=True)
    if run is None:
        raise RuntimeError(f"工作流运行不存在：{run_id}") from error
    mark_run_failed(session, run, error, operation=operation)
    session.commit()


def _graph_failure_response(error: Exception) -> HTTPException:
    error_message = str(error) or error.__class__.__name__
    return HTTPException(
        status_code=status.HTTP_500_INTERNAL_SERVER_ERROR,
        detail={
            "message": "工作流执行失败",
            "error": error_message,
        },
    )


@router.post(
    "/projects",
    response_model=ProjectRead,
    status_code=status.HTTP_201_CREATED,
)
def post_project(payload: ProjectCreate, session: SessionDep):
    project = create_project(session, **payload.model_dump())
    session.flush()
    return project


@router.get("/projects/{project_id}", response_model=ProjectRead)
def read_project(project_id: uuid.UUID, session: SessionDep):
    return _project_or_404(session, project_id)


@router.get(
    "/projects/{project_id}/progress",
    response_model=ProgressRead,
)
def read_progress(project_id: uuid.UUID, session: SessionDep):
    _project_or_404(session, project_id)
    return build_progress(session, project_id)


@router.post(
    "/projects/{project_id}/runs",
    response_model=WorkflowRunRead,
    status_code=status.HTTP_201_CREATED,
)
def post_run(project_id: uuid.UUID, session: SessionDep, graph: GraphDep):
    _project_or_404(session, project_id)
    try:
        run = start_run(session, project_id)
        session.commit()
    except ActiveRunExistsError:
        session.rollback()
        active_run = get_active_run(session, project_id)
        raise HTTPException(
            status_code=status.HTTP_409_CONFLICT,
            detail={
                "message": "项目已有活动运行",
                "workflow_run_id": str(active_run.id) if active_run else None,
            },
        ) from None

    try:
        graph.invoke(
            {
                "project_id": str(project_id),
                "workflow_run_id": str(run.id),
            },
            config={"configurable": {"thread_id": run.thread_id}},
        )
    except Exception as error:
        _persist_graph_failure(
            session,
            run.id,
            error,
            operation="start",
        )
        raise _graph_failure_response(error) from error

    session.refresh(run)
    return run


@router.post("/projects/{project_id}/reviews")
def post_review(
    project_id: uuid.UUID,
    payload: ReviewCreate,
    session: SessionDep,
    graph: GraphDep,
):
    _project_or_404(session, project_id)
    run = get_active_run(session, project_id)
    if run is not None and run.status == WorkflowRunStatus.AWAITING_SHOT_REVIEW:
        raise HTTPException(
            status_code=status.HTTP_409_CONFLICT,
            detail="项目正处于镜头审核，请改用 shot-reviews",
        )
    if run is None or run.status != WorkflowRunStatus.AWAITING_REVIEW:
        raise HTTPException(
            status_code=status.HTTP_409_CONFLICT,
            detail="项目当前不处于等待审核状态",
        )

    artifacts = list_artifacts(session, project_id)
    target = next(
        (
            item
            for item in reversed(artifacts)
            if item.artifact_type == ArtifactType.STORYBOARD
            and item.status == ArtifactStatus.PENDING_REVIEW
        ),
        None,
    )
    if target is None:
        raise HTTPException(
            status_code=status.HTTP_409_CONFLICT,
            detail="没有可审核的内容成果",
        )

    try:
        graph.invoke(
            Command(
                resume={
                    "decision": payload.decision.value,
                    "comment": payload.comment,
                    "redo_from": payload.redo_from,
                }
            ),
            config={"configurable": {"thread_id": run.thread_id}},
        )
    except Exception as error:
        _persist_graph_failure(
            session,
            run.id,
            error,
            operation="review_resume",
        )
        raise _graph_failure_response(error) from error

    review = create_review(
        session,
        project_id=project_id,
        workflow_run_id=run.id,
        target_type="artifact",
        target_id=target.id,
        decision=payload.decision,
        comment=payload.comment,
    )
    session.commit()
    return _review_response(review, run.id)


def _review_response(review, workflow_run_id: uuid.UUID) -> dict[str, str | None]:
    return {
        "id": str(review.id),
        "workflow_run_id": str(workflow_run_id),
        "decision": review.decision.value,
        "comment": review.comment,
    }


@router.get(
    "/projects/{project_id}/shots",
    response_model=list[ShotRead],
)
def read_project_shots(project_id: uuid.UUID, session: SessionDep):
    _project_or_404(session, project_id)
    return list_shots_for_project(session, project_id)


@router.get("/shots/{shot_id}", response_model=ShotRead)
def read_shot(shot_id: uuid.UUID, session: SessionDep):
    shot = get_shot(session, shot_id)
    if shot is None:
        raise HTTPException(status_code=404, detail="镜头不存在")
    return shot


@router.get(
    "/shots/{shot_id}/reference-slots",
    response_model=list[ReferenceSlotRead],
)
def read_shot_reference_slots(shot_id: uuid.UUID, session: SessionDep):
    shot = get_shot(session, shot_id)
    if shot is None:
        raise HTTPException(status_code=404, detail="镜头不存在")
    return list(
        session.scalars(
            select(ReferenceSlot)
            .where(ReferenceSlot.shot_id == shot.id)
            .order_by(ReferenceSlot.created_at, ReferenceSlot.id)
        )
    )


@router.get("/assets/{asset_id}", response_model=AssetRead)
def read_asset(asset_id: uuid.UUID, session: SessionDep):
    asset = get_asset(session, asset_id)
    if asset is None:
        raise HTTPException(status_code=404, detail="素材不存在")
    return asset


@router.post("/projects/{project_id}/shot-reviews")
def post_shot_review(
    project_id: uuid.UUID,
    payload: ShotReviewCreate,
    session: SessionDep,
    graph: GraphDep,
):
    """仅在镜头审关口恢复图，并记下 target_type=shot 的审核决定。"""
    _project_or_404(session, project_id)
    run = get_active_run(session, project_id)
    if run is None or run.status != WorkflowRunStatus.AWAITING_SHOT_REVIEW:
        raise HTTPException(
            status_code=status.HTTP_409_CONFLICT,
            detail="项目当前不处于等待镜头审核状态",
        )

    shot = next(
        (
            item
            for item in list_shots_for_project(session, project_id)
            if item.status == ShotStatus.AWAITING_REVIEW
        ),
        None,
    )
    if shot is None:
        raise HTTPException(
            status_code=status.HTTP_409_CONFLICT,
            detail="没有可审核的镜头",
        )

    try:
        graph.invoke(
            Command(
                resume={
                    "decision": payload.decision.value,
                    "comment": payload.comment,
                    "redo_from": payload.redo_from,
                }
            ),
            config={"configurable": {"thread_id": run.thread_id}},
        )
    except Exception as error:
        _persist_graph_failure(
            session,
            run.id,
            error,
            operation="shot_review_resume",
        )
        raise _graph_failure_response(error) from error

    review = create_review(
        session,
        project_id=project_id,
        workflow_run_id=run.id,
        target_type="shot",
        target_id=shot.id,
        decision=payload.decision,
        comment=payload.comment,
    )
    session.commit()
    return _review_response(review, run.id)


@router.get(
    "/projects/{project_id}/artifacts",
    response_model=list[ArtifactRead],
)
def read_artifacts(project_id: uuid.UUID, session: SessionDep):
    _project_or_404(session, project_id)
    return list_artifacts(session, project_id)


@router.get("/artifacts/{artifact_id}", response_model=ArtifactRead)
def read_artifact(artifact_id: uuid.UUID, session: SessionDep):
    artifact = get_artifact(session, artifact_id)
    if artifact is None:
        raise HTTPException(status_code=404, detail="成果不存在")
    return artifact


@router.get(
    "/generation-jobs/{job_id}",
    response_model=GenerationJobRead,
)
def read_generation_job(job_id: uuid.UUID, session: SessionDep):
    job = session.get(GenerationJob, job_id)
    if job is None:
        raise HTTPException(status_code=404, detail="生成任务不存在")
    return job


@router.get(
    "/projects/{project_id}/events",
    response_model=list[WorkflowEventRead],
)
def read_events(project_id: uuid.UUID, session: SessionDep):
    _project_or_404(session, project_id)
    return list(
        session.scalars(
            select(WorkflowEvent)
            .where(WorkflowEvent.project_id == project_id)
            .order_by(WorkflowEvent.created_at, WorkflowEvent.id)
        )
    )
