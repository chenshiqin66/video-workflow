import shutil
import threading
import uuid
from datetime import datetime, timezone
from pathlib import Path
from typing import Annotated, Any

from fastapi import APIRouter, Depends, HTTPException, Response, status
from fastapi.responses import FileResponse
from langgraph.graph import END
from langgraph.types import Command
from sqlalchemy import select
from sqlalchemy.orm import Session

from ai_video.api.deps import (
    get_audio_graph,
    get_graph,
    get_session,
    get_shot_branch,
)
from ai_video.config import get_settings
from ai_video.db import SessionLocal
from ai_video.domain.enums import (
    ArtifactStatus,
    ArtifactType,
    AudioStatus,
    MediaType,
    ReviewDecisionType,
    ShotStatus,
    WorkflowRunStatus,
)
from ai_video.domain.models import (
    Asset,
    GenerationJob,
    ReferenceSlot,
    Shot,
    WorkflowEvent,
    WorkflowRun,
)
from ai_video.workflow.nodes import WorkflowNodes
from ai_video.workflow.research_progress import reclaim_stale_run
from ai_video.domain.schemas import (
    ArtifactRead,
    AssetRead,
    ComposeResponse,
    GenerationJobRead,
    ProgressRead,
    ProjectCreate,
    ProjectRead,
    ReferenceSlotRead,
    ReviewCreate,
    ScriptSubmitCreate,
    ShotRead,
    ShotReviewCreate,
    WorkflowEventRead,
    WorkflowRunRead,
)
from ai_video.domain.services import (
    ActiveRunExistsError,
    ComposeNotReadyError,
    PartialFailedBlocksNewRunError,
    TerminalProjectBlocksNewRunError,
    TERMINAL_RUN_STATUSES,
    append_event,
    build_progress,
    compose_if_ready,
    create_project,
    create_review,
    delete_project_tree,
    get_active_run,
    get_artifact,
    get_asset,
    get_or_create_first_frame_slot,
    get_project,
    get_shot,
    latest_storyboard,
    latest_voiceover,
    list_artifacts,
    materialize_all_shots,
    list_shots_for_project,
    mark_run_failed,
    mark_shot_audio,
    mark_shot_status,
    preview_video_asset_id_for_shot,
    resolve_asset_file_path,
    serialize_shot,
    set_run_stage,
    start_run,
)


router = APIRouter(prefix="/api/v1")
SessionDep = Annotated[Session, Depends(get_session)]
GraphDep = Annotated[Any, Depends(get_graph)]
AudioGraphDep = Annotated[Any, Depends(get_audio_graph)]
ShotBranchDep = Annotated[Any, Depends(get_shot_branch)]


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


@router.post("/projects/{project_id}/trash", status_code=status.HTTP_204_NO_CONTENT)
def trash_project(project_id: uuid.UUID, session: SessionDep) -> Response:
    project = _project_or_404(session, project_id)
    if project.deleted_at is None:
        project.deleted_at = datetime.now(timezone.utc)
    return Response(status_code=status.HTTP_204_NO_CONTENT)


@router.post("/projects/{project_id}/restore", status_code=status.HTTP_204_NO_CONTENT)
def restore_project(project_id: uuid.UUID, session: SessionDep) -> Response:
    project = _project_or_404(session, project_id)
    project.deleted_at = None
    return Response(status_code=status.HTTP_204_NO_CONTENT)


@router.delete("/projects/{project_id}", status_code=status.HTTP_204_NO_CONTENT)
def delete_project(project_id: uuid.UUID, session: SessionDep) -> Response:
    uris = delete_project_tree(session, project_id)
    if uris is None:
        raise HTTPException(status_code=404, detail="项目不存在")
    _discard_project_files(get_settings().storage_root, project_id, uris)
    return Response(status_code=status.HTTP_204_NO_CONTENT)


def _discard_project_files(storage_root: str, project_id: uuid.UUID, uris: list[str]) -> None:
    root = Path(storage_root).resolve()
    folder = (root / str(project_id)).resolve()
    if folder.is_dir() and folder != root and folder.is_relative_to(root):
        shutil.rmtree(folder, ignore_errors=True)
    for uri in uris:
        path = resolve_asset_file_path(storage_root, uri)
        if path is not None and path.is_file():
            path.unlink(missing_ok=True)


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
    """新开运行。partial_failed / shots_approved / composed 时返回 409。"""
    _project_or_404(session, project_id)
    try:
        run = start_run(session, project_id)
        session.commit()
    except PartialFailedBlocksNewRunError:
        session.rollback()
        partial_run = session.scalar(
            select(WorkflowRun)
            .where(
                WorkflowRun.project_id == project_id,
                WorkflowRun.status == WorkflowRunStatus.PARTIAL_FAILED,
            )
            .order_by(WorkflowRun.started_at.desc(), WorkflowRun.id.desc())
            .limit(1)
        )
        raise HTTPException(
            status_code=status.HTTP_409_CONFLICT,
            detail={
                "message": "项目处于部分失败，请先重试失败镜头，不能新开运行",
                "workflow_run_id": str(partial_run.id) if partial_run else None,
            },
        ) from None
    except TerminalProjectBlocksNewRunError:
        session.rollback()
        terminal_run = session.scalar(
            select(WorkflowRun)
            .where(WorkflowRun.project_id == project_id)
            .order_by(WorkflowRun.started_at.desc(), WorkflowRun.id.desc())
            .limit(1)
        )
        raise HTTPException(
            status_code=status.HTTP_409_CONFLICT,
            detail={
                "message": "项目已处于终态，不能新开运行",
                "workflow_run_id": str(terminal_run.id) if terminal_run else None,
            },
        ) from None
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


@router.post(
    "/projects/{project_id}/research",
    status_code=status.HTTP_202_ACCEPTED,
)
def post_project_research(
    project_id: uuid.UUID, session: SessionDep, graph: GraphDep
):
    """只开始资料检索。请求马上返回，页面去检索页等结果。"""
    _project_or_404(session, project_id)
    artifacts = list_artifacts(session, project_id)
    active = get_active_run(session, project_id)
    if active is not None and reclaim_stale_run(session, active):
        session.commit()
        active = None
    if any(item.artifact_type == ArtifactType.RESEARCH for item in artifacts):
        return {
            "status": "ready",
            "workflow_run_id": None if active is None else active.id,
        }
    if active is not None:
        return {"status": "running", "workflow_run_id": active.id}
    try:
        run = start_run(session, project_id)
        session.commit()
    except PartialFailedBlocksNewRunError as exc:
        session.rollback()
        raise HTTPException(status_code=status.HTTP_409_CONFLICT, detail=str(exc)) from exc
    except TerminalProjectBlocksNewRunError as exc:
        session.rollback()
        raise HTTPException(status_code=status.HTTP_409_CONFLICT, detail=str(exc)) from exc
    except ActiveRunExistsError as exc:
        session.rollback()
        raise HTTPException(status_code=status.HTTP_409_CONFLICT, detail=str(exc)) from exc
    thread_id = run.thread_id
    run_id = run.id
    threading.Thread(
        target=_invoke_graph_bg,
        args=(graph, {"project_id": str(project_id), "workflow_run_id": str(run_id)},
              thread_id, run_id, "research"),
        daemon=True,
    ).start()
    return {"status": "started", "workflow_run_id": run_id}



@router.post(
    "/projects/{project_id}/script",
    status_code=status.HTTP_202_ACCEPTED,
)
def post_project_script(
    project_id: uuid.UUID,
    payload: ScriptSubmitCreate,
    session: SessionDep,
    graph: GraphDep,
):
    """用勾选资料写口播稿。请求马上返回，页面去口播稿页等结果。"""
    _project_or_404(session, project_id)
    selected = [item.model_dump() for item in payload.selected_sources]
    if not selected:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="请先勾选至少一条资料",
        )

    artifacts = list_artifacts(session, project_id)
    research = next(
        (
            item
            for item in reversed(artifacts)
            if item.artifact_type == ArtifactType.RESEARCH
            and item.status != ArtifactStatus.SUPERSEDED
        ),
        None,
    )
    if research is None:
        raise HTTPException(
            status_code=status.HTTP_409_CONFLICT,
            detail="还没有资料检索结果",
        )

    run = get_active_run(session, project_id)
    if run is not None and reclaim_stale_run(session, run):
        session.commit()
        run = get_active_run(session, project_id)

    if run is None:
        raise HTTPException(
            status_code=status.HTTP_409_CONFLICT,
            detail="没有可继续的工作流运行",
        )
    if run.status == WorkflowRunStatus.RUNNING:
        stage = run.current_stage or ""
        if stage in {"script", "story"}:
            return {"status": "running", "workflow_run_id": run.id}
        raise HTTPException(
            status_code=status.HTTP_409_CONFLICT,
            detail="项目正在执行其他步骤，请稍后再提交",
        )

    allowed_stages = {"await_research_review", "await_script_review", "script"}
    if run.status == WorkflowRunStatus.FAILED and (run.current_stage or "") in {
        "script",
        "await_script_review",
        "await_research_review",
    }:
        pass
    elif run.status == WorkflowRunStatus.AWAITING_REVIEW and (
        run.current_stage or ""
    ) in allowed_stages:
        pass
    else:
        raise HTTPException(
            status_code=status.HTTP_409_CONFLICT,
            detail="当前不能开始写口播稿",
        )

    existing_scripts = [
        item
        for item in artifacts
        if item.artifact_type == ArtifactType.SCRIPT
        and item.status != ArtifactStatus.SUPERSEDED
    ]

    match = _matching_kind_interrupt(graph, run.thread_id, "research_review")
    if match is None:
        raise HTTPException(
            status_code=status.HTTP_409_CONFLICT,
            detail="资料还在检索，没有可确认的资料",
        )
    graph.invoke(
        Command(
            resume={
                match.id: {
                    "selected_sources": selected,
                    "revision_note": payload.revision_note,
                }
            }
        ),
        config=_graph_config(run.thread_id),
    )
    return {
        "status": "started" if not existing_scripts else "regenerating",
        "workflow_run_id": run.id,
        "selected_count": len(selected),
    }

@router.post(
    "/projects/{project_id}/storyboard",
    status_code=status.HTTP_202_ACCEPTED,
)
def post_project_storyboard(
    project_id: uuid.UUID,
    session: SessionDep,
    graph: GraphDep,
):
    """口播稿确认后，按段落生成分镜。请求马上返回，页面去分镜设计页等结果。"""
    _project_or_404(session, project_id)
    voiceover = latest_voiceover(session, project_id)
    if voiceover is None:
        raise HTTPException(
            status_code=status.HTTP_409_CONFLICT,
            detail="还没有口播稿，不能生成分镜",
        )

    run = get_active_run(session, project_id)
    if run is not None and reclaim_stale_run(session, run):
        session.commit()
        run = get_active_run(session, project_id)
    if run is None:
        # 上一次分镜失败时运行已是终态，允许从这条运行接着重试分镜
        latest = _latest_run(session, project_id)
        if (
            latest is not None
            and latest.status == WorkflowRunStatus.FAILED
            and (latest.current_stage or "") in {"storyboard", "await_storyboard_review"}
        ):
            run = latest
    if run is None:
        raise HTTPException(
            status_code=status.HTTP_409_CONFLICT,
            detail="没有可继续的工作流运行",
        )

    stage = run.current_stage or ""
    if run.status == WorkflowRunStatus.RUNNING:
        if stage == "storyboard":
            return {"status": "running", "workflow_run_id": run.id}
        raise HTTPException(
            status_code=status.HTTP_409_CONFLICT,
            detail="项目正在执行其他步骤，请稍后再提交",
        )

    storyboard = latest_storyboard(session, project_id)
    if (
        storyboard is not None
        and run.status == WorkflowRunStatus.AWAITING_REVIEW
        and stage == "await_storyboard_review"
    ):
        return {
            "status": "ready",
            "workflow_run_id": run.id,
            "storyboard_artifact_id": storyboard.id,
        }

    allowed = (
        run.status == WorkflowRunStatus.AWAITING_REVIEW
        and stage in {"await_script_review", "script", "await_storyboard_review"}
    ) or (
        run.status == WorkflowRunStatus.FAILED
        and stage in {"storyboard", "await_storyboard_review", "await_script_review"}
    )
    if not allowed:
        raise HTTPException(
            status_code=status.HTTP_409_CONFLICT,
            detail="当前不能开始生成分镜",
        )

    match = _matching_kind_interrupt(graph, run.thread_id, "script_review")
    if match is None:
        raise HTTPException(
            status_code=status.HTTP_409_CONFLICT,
            detail="口播稿还没有写完，不能生成分镜",
        )
    graph.invoke(
        Command(resume={match.id: {"decision": "approve"}}),
        config=_graph_config(run.thread_id),
    )
    return {"status": "started", "workflow_run_id": run.id}


@router.post("/projects/{project_id}/storyboard/confirm")
def post_confirm_storyboard(
    project_id: uuid.UUID,
    session: SessionDep,
    graph: GraphDep,
    shot_branch: ShotBranchDep,
    audio_graph: AudioGraphDep,
):
    """确认分镜：恢复图里的内容审核（content_review），随后图自动物化镜头、
    建首帧坑位、扇出到镜头/声音子图（首帧图与语音自动生成，视频停在闸门等点）。"""
    _project_or_404(session, project_id)
    storyboard = latest_storyboard(session, project_id)
    if storyboard is None:
        raise HTTPException(
            status_code=status.HTTP_409_CONFLICT,
            detail="还没有分镜，不能确认",
        )
    run = get_active_run(session, project_id)
    if run is None:
        existing = list_shots_for_project(session, project_id)
        if existing:
            return {"status": "already", "shot_count": len(existing)}
        raise HTTPException(
            status_code=status.HTTP_409_CONFLICT,
            detail="项目当前没有可恢复的运行",
        )

    match = _matching_kind_interrupt(graph, run.thread_id, "content_review")
    if match is None:
        existing = list_shots_for_project(session, project_id)
        if existing:
            return {"status": "already", "shot_count": len(existing)}
        raise HTTPException(
            status_code=status.HTTP_409_CONFLICT,
            detail="分镜当前不在待确认状态",
        )

    graph.invoke(
        Command(resume={match.id: {"decision": "approve", "comment": None,
                                   "redo_from": None}}),
        config=_graph_config(run.thread_id),
    )
    session.refresh(run)

    # 物化完成后由接口层把每个镜头派到自己的独立线程：
    # 首帧图与语音自动生成，视频停在 video_trigger 闸门等用户点击。
    shots = list_shots_for_project(session, project_id)
    _dispatch_all_shots(
        session, run, shots, shot_branch=shot_branch, audio_graph=audio_graph
    )
    session.refresh(run)
    return {
        "status": "confirmed",
        "shot_count": len(shots),
        "workflow_run_id": str(run.id),
    }


@router.post("/projects/{project_id}/reviews")
def post_review(
    project_id: uuid.UUID,
    payload: ReviewCreate,
    session: SessionDep,
    graph: GraphDep,
    shot_branch: ShotBranchDep,
    audio_graph: AudioGraphDep,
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

    if payload.decision.value == "approve":
        # 分镜通过后父图已物化镜头并结束，这里逐个派到独立线程。
        session.refresh(run)
        _dispatch_all_shots(
            session,
            run,
            list_shots_for_project(session, project_id),
            shot_branch=shot_branch,
            audio_graph=audio_graph,
        )
        session.refresh(run)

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


def _graph_config(thread_id: str) -> dict[str, Any]:
    return {"configurable": {"thread_id": thread_id}}


def _same_shot_id(raw: object, shot_id: uuid.UUID) -> bool:
    """interrupt 里的 shot_id 可能是带横线或不带横线的字符串。"""
    if isinstance(raw, uuid.UUID):
        return raw == shot_id
    if not isinstance(raw, str):
        return False
    text = raw.strip()
    if not text:
        return False
    try:
        return uuid.UUID(text) == shot_id
    except ValueError:
        return False


def _dedupe_interrupts(items) -> tuple:
    seen: set[str] = set()
    unique = []
    for item in items:
        item_id = str(getattr(item, "id", "") or "")
        if not item_id or item_id in seen:
            continue
        seen.add(item_id)
        unique.append(item)
    return tuple(unique)


def _task_interrupts(task) -> tuple:
    found = list(getattr(task, "interrupts", ()) or ())
    nested = getattr(task, "state", None)
    nested_tasks = tuple(getattr(nested, "tasks", ()) or ())
    if nested_tasks:
        for child in nested_tasks:
            if getattr(child, "result", None) is not None:
                continue
            found.extend(_task_interrupts(child))
    elif nested is not None:
        found.extend(tuple(getattr(nested, "interrupts", ()) or ()))
    return tuple(found)


def _pending_interrupts(snapshot) -> tuple:
    """仍待回答的 interrupt。

    已完成任务的 interrupt 在旧版本里会留在 snapshot.interrupts。
    以 result is None 的 task 为准；父任务没带上子图 interrupt 时再看 snapshot。
    """
    tasks = tuple(getattr(snapshot, "tasks", ()) or ())
    if tasks:
        pending = tuple(
            item
            for task in tasks
            if getattr(task, "result", None) is None
            for item in _task_interrupts(task)
        )
        if pending:
            return _dedupe_interrupts(pending)
    return _dedupe_interrupts(tuple(getattr(snapshot, "interrupts", ()) or ()))


def _matching_kind_interrupt(graph, thread_id: str, kind: str):
    """按 interrupt 的 kind 找待恢复的那一条（如 research_review / script_review）。"""
    snapshot = graph.get_state(_graph_config(thread_id), subgraphs=True)
    for item in _pending_interrupts(snapshot):
        value = getattr(item, "value", None)
        if isinstance(value, dict) and value.get("kind") == kind:
            return item
    return None


def _invoke_graph_bg(graph, initial_state: dict, thread_id: str, run_id, operation: str) -> None:
    """后台线程：从 START 跑主图。失败时把运行标成 failed，页面能读到原因。"""
    from ai_video.db import SessionLocal

    try:
        graph.invoke(initial_state, config=_graph_config(thread_id))
    except Exception as error:  # noqa: BLE001
        with SessionLocal() as session, session.begin():
            run = session.get(WorkflowRun, run_id)
            if run is not None:
                mark_run_failed(session, run, error, operation=operation)


def _shot_thread_id(run: WorkflowRun, shot_number: int) -> str:
    """单镜独立 checkpoint 线程。重试一镜只覆盖该线程，不碰其他镜。"""
    return f"{run.thread_id}:shot{shot_number}"


def _shot_thread_config(run: WorkflowRun, shot_number: int) -> dict[str, Any]:
    return {"configurable": {"thread_id": _shot_thread_id(run, shot_number)}}


def _dispatch_shot_branch(
    session: Session,
    run: WorkflowRun,
    shot: Shot,
    *,
    shot_branch: Any,
    media_generation: int = 0,
    reuse_first_frame: bool = False,
    reconnect_review: bool = False,
    video_asset_id: str | None = None,
) -> None:
    """在镜头独立线程里跑一次单镜子图。

    子图停在 await_shot_review / video_trigger 时，凭证就落在该线程的
    checkpoint 里，与其它镜互不影响。
    """
    shot_branch.invoke(
        {
            "project_id": str(shot.project_id),
            "workflow_run_id": str(run.id),
            "storyboard_artifact_id": "",
            "shot_id": str(shot.id),
            "shot_number": shot.shot_number,
            "media_generations": {
                "first_frame": media_generation,
                "video": media_generation,
            },
            "reuse_first_frame": reuse_first_frame,
            "reconnect_review": reconnect_review,
            "video_asset_id": video_asset_id,
        },
        config=_shot_thread_config(run, shot.shot_number),
    )


def _dispatch_audio_branch(
    run: WorkflowRun,
    shot: Shot,
    *,
    audio_graph: Any,
    audio_generation: int = 0,
) -> None:
    """在镜头独立线程里跑语音子图（与视觉线程分开，互不干扰）。"""
    thread_id = run.thread_id + ":shot" + str(shot.shot_number) + ":audio"
    audio_graph.invoke(
        {
            "project_id": str(shot.project_id),
            "workflow_run_id": str(run.id),
            "shot_id": str(shot.id),
            "shot_number": shot.shot_number,
            "audio_generation": audio_generation,
        },
        config={"configurable": {"thread_id": thread_id}},
        version="v2",
    )


def _dispatch_all_shots(
    session: Session,
    run: WorkflowRun,
    shots: list[Shot],
    *,
    shot_branch: Any,
    audio_graph: Any,
) -> None:
    """把每个镜头派到独立的视觉线程与语音线程。单镜失败不阻断其他镜。"""
    for shot in shots:
        try:
            _dispatch_shot_branch(session, run, shot, shot_branch=shot_branch)
        except Exception as error:
            logger.exception("镜头 %s 视觉派发失败", shot.shot_number)
            _persist_graph_failure(
                session, run.id, error, operation="dispatch_shot_branch"
            )
        try:
            _dispatch_audio_branch(run, shot, audio_graph=audio_graph)
        except Exception as error:
            logger.exception("镜头 %s 语音派发失败", shot.shot_number)
            _persist_graph_failure(
                session, run.id, error, operation="dispatch_audio_branch"
            )


def _join_shots_by_db(project_id: uuid.UUID, run_id: uuid.UUID) -> None:
    """单镜检查后按库汇总：全部终结就落 shots_approved / partial_failed。"""
    nodes = WorkflowNodes(
        session_factory=SessionLocal,
        storage_root=get_settings().storage_root,
    )
    nodes.join_shots(
        {"project_id": str(project_id), "workflow_run_id": str(run_id)}
    )


def _matching_shot_interrupt(graph, thread_id: str, shot_id: uuid.UUID):
    snapshot = graph.get_state(_graph_config(thread_id), subgraphs=True)
    for item in _pending_interrupts(snapshot):
        value = getattr(item, "value", None)
        if isinstance(value, dict) and _same_shot_id(value.get("shot_id"), shot_id):
            return item
    return None


def _shot_review_payload(payload: ShotReviewCreate) -> dict[str, Any]:
    return {
        "decision": payload.decision.value,
        "comment": payload.comment,
        "redo_from": payload.redo_from,
    }


def _latest_run(session: Session, project_id: uuid.UUID) -> WorkflowRun | None:
    return session.scalar(
        select(WorkflowRun)
        .where(WorkflowRun.project_id == project_id)
        .order_by(WorkflowRun.started_at.desc(), WorkflowRun.id.desc())
        .limit(1)
    )


# 失败镜头可重试的运行状态。
# - partial_failed：正常汇合后的终态
# - awaiting_shot_review：其它镜仍停在镜头审时汇合，运行没被判失败
# - failed：历史版本里单镜重试汇合会误判失败，保留兼容，避免已有项目无法重试
_RETRYABLE_RUN_STATUSES = (
    WorkflowRunStatus.PARTIAL_FAILED,
    WorkflowRunStatus.AWAITING_SHOT_REVIEW,
    WorkflowRunStatus.FAILED,
)


def _shot_retry_run(session: Session, shot: Shot) -> WorkflowRun | None:
    """绑定失败镜头媒体所属的运行，而不是盲目取最新运行。

    幂等键含 ``:shot{n}:`` 时，只接受这些任务所在、且仍可重试的运行。
    还没有媒体任务时，退回该项目最新可重试的运行。
    """
    marker = f":shot{shot.shot_number}:"
    media_run_ids = list(
        session.scalars(
            select(GenerationJob.workflow_run_id).where(
                GenerationJob.project_id == shot.project_id,
                GenerationJob.idempotency_key.contains(marker),
            )
        )
    )
    query = select(WorkflowRun).where(
        WorkflowRun.status.in_(_RETRYABLE_RUN_STATUSES),
    )
    if media_run_ids:
        query = query.where(WorkflowRun.id.in_(set(media_run_ids)))
    else:
        query = query.where(WorkflowRun.project_id == shot.project_id)
    return session.scalar(
        query.order_by(WorkflowRun.started_at.desc(), WorkflowRun.id.desc()).limit(1)
    )


def _reset_shot_retry_checkpoint(graph: Any, config: dict[str, Any]) -> None:
    """清掉 prepare_shot_retry 写下、但 invoke 没跑完的 fork。

    update_state 成功后图的下一步是 shot_branch。invoke 若中途失败，
    数据库可以回到 partial_failed，checkpoint 仍挂着这支待执行任务。
    下次 retry 会在脏 fork 上再写一层，第二轮进不了待审。
    values=None 且 as_node=END 只清除待执行任务，不新开媒体分支。
    """
    graph.update_state(config, None, as_node=END)


def _restore_shot_retry_failure(
    session: Session,
    run_id: uuid.UUID,
    shot_id: uuid.UUID,
    error: Exception,
) -> None:
    """invoke 失败后收回本次提交，让镜头保持 failed、运行回到 partial_failed。"""
    session.rollback()
    run = session.get(WorkflowRun, run_id, populate_existing=True)
    shot = session.get(Shot, shot_id, populate_existing=True)
    if run is None or shot is None:
        raise RuntimeError(f"重试回滚时找不到镜头或运行：{shot_id}") from error
    error_message = str(error) or error.__class__.__name__
    mark_shot_status(session, shot, ShotStatus.FAILED)
    run.last_error = error_message
    set_run_stage(
        session,
        run,
        "partial_failed",
        WorkflowRunStatus.PARTIAL_FAILED,
    )
    append_event(
        session,
        project_id=run.project_id,
        workflow_run_id=run.id,
        event_type="shot_retry_failed",
        payload_json={
            "shot_id": str(shot_id),
            "operation": "shot_retry",
            "error": error_message,
            "error_type": error.__class__.__name__,
        },
    )
    session.commit()


def _shot_speech_run(session: Session, shot: Shot) -> WorkflowRun | None:
    """绑定失败镜头 speech 任务所属运行；没有任务时退回项目最新运行。"""
    marker = f":shot{shot.shot_number}:speech:"
    speech_run_ids = list(
        session.scalars(
            select(GenerationJob.workflow_run_id).where(
                GenerationJob.project_id == shot.project_id,
                GenerationJob.job_type == "speech",
                GenerationJob.idempotency_key.contains(marker),
            )
        )
    )
    if speech_run_ids:
        return session.scalar(
            select(WorkflowRun)
            .where(WorkflowRun.id.in_(set(speech_run_ids)))
            .order_by(WorkflowRun.started_at.desc(), WorkflowRun.id.desc())
            .limit(1)
        )
    return _latest_run(session, shot.project_id)


def _next_speech_generation(
    session: Session, run_id: uuid.UUID, shot_number: int
) -> int:
    marker = f":shot{shot_number}:speech:"
    highest = -1
    keys = session.scalars(
        select(GenerationJob.idempotency_key).where(
            GenerationJob.workflow_run_id == run_id,
            GenerationJob.job_type == "speech",
        )
    )
    for key in keys:
        text = str(key)
        if marker not in text:
            continue
        _head, separator, tail = text.rpartition(":gen")
        if separator and tail.isdigit():
            highest = max(highest, int(tail))
    return highest + 1


def _parent_dialogue_artifact_id(graph: Any, thread_id: str) -> str | None:
    snapshot = graph.get_state(_graph_config(thread_id))
    values = getattr(snapshot, "values", None) or {}
    if not isinstance(values, dict):
        return None
    text = str(values.get("dialogue_artifact_id") or "").strip()
    return text or None


def _restore_audio_retry_failure(
    session: Session,
    shot_id: uuid.UUID,
    error: Exception,
) -> None:
    """invoke 失败后收回 audio_status=failed，不改视觉 Run 状态。"""
    session.rollback()
    shot = session.get(Shot, shot_id, populate_existing=True)
    if shot is None:
        raise RuntimeError(f"声音重试回滚时找不到镜头：{shot_id}") from error
    mark_shot_audio(session, shot, AudioStatus.FAILED)
    session.commit()


def _restore_compose_uncaught(
    session: Session,
    run_id: uuid.UUID,
    error: Exception,
) -> None:
    """未捕获异常后尽量保持 shots_approved，并记下 compose_failed。"""
    session.rollback()
    run = session.get(WorkflowRun, run_id, populate_existing=True)
    if run is None:
        return
    error_message = str(error) or error.__class__.__name__
    if run.status != WorkflowRunStatus.SHOTS_APPROVED:
        set_run_stage(
            session,
            run,
            "shots_approved",
            WorkflowRunStatus.SHOTS_APPROVED,
        )
    append_event(
        session,
        project_id=run.project_id,
        workflow_run_id=run.id,
        event_type="compose_failed",
        payload_json={
            "error": error_message,
            "error_type": error.__class__.__name__,
            "operation": "compose",
        },
    )
    session.commit()


def _next_media_generation(
    session: Session, run_id: uuid.UUID, shot_number: int
) -> int:
    marker = f":shot{shot_number}:"
    highest = -1
    keys = session.scalars(
        select(GenerationJob.idempotency_key).where(
            GenerationJob.workflow_run_id == run_id
        )
    )
    for key in keys:
        text = str(key)
        if marker not in text:
            continue
        _head, separator, tail = text.rpartition(":gen")
        if separator and tail.isdigit():
            highest = max(highest, int(tail))
    return highest + 1


@router.get(
    "/projects/{project_id}/shots",
    response_model=list[ShotRead],
)
def read_project_shots(project_id: uuid.UUID, session: SessionDep):
    _project_or_404(session, project_id)
    return [
        serialize_shot(session, item)
        for item in list_shots_for_project(session, project_id)
    ]


@router.get("/shots/{shot_id}", response_model=ShotRead)
def read_shot(shot_id: uuid.UUID, session: SessionDep):
    shot = get_shot(session, shot_id)
    if shot is None:
        raise HTTPException(status_code=404, detail="镜头不存在")
    return serialize_shot(session, shot)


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


def _asset_file_media_type(asset: Asset) -> str:
    if asset.mime_type:
        return asset.mime_type
    if asset.media_type in (MediaType.VIDEO, MediaType.COMPOSITION):
        return "video/mp4"
    if asset.media_type == MediaType.AUDIO:
        return "audio/wav"
    if asset.media_type == MediaType.IMAGE:
        return "image/png"
    return "application/octet-stream"


def _asset_file_extension(media_type: str) -> str:
    if media_type == "audio/wav":
        return "wav"
    if media_type == "image/png":
        return "png"
    return "mp4"


@router.get("/assets/{asset_id}", response_model=AssetRead)
def read_asset(asset_id: uuid.UUID, session: SessionDep):
    asset = get_asset(session, asset_id)
    if asset is None:
        raise HTTPException(status_code=404, detail="素材不存在")
    return asset


@router.get("/assets/{asset_id}/file")
def read_asset_file(
    asset_id: uuid.UUID,
    download: int = 0,
):
    """手动管 session：响应发出前释放连接，避免 FileResponse 流式期间挂住。"""
    with SessionLocal() as session:
        asset = get_asset(session, asset_id)
        if asset is None:
            raise HTTPException(status_code=404, detail="素材不存在")
        path = resolve_asset_file_path(
            get_settings().storage_root, asset.storage_uri
        )
        media_type = _asset_file_media_type(asset)
    if path is None:
        raise HTTPException(status_code=404, detail="素材文件不存在")
    headers: dict[str, str] = {}
    if download == 1:
        filename = f"{asset_id}.{_asset_file_extension(media_type)}"
        headers["Content-Disposition"] = f'attachment; filename="{filename}"'
    return FileResponse(path, media_type=media_type, headers=headers)


@router.post("/projects/{project_id}/shot-reviews")
def post_shot_review(
    project_id: uuid.UUID,
    payload: ShotReviewCreate,
    session: SessionDep,
    graph: GraphDep,
    shot_branch: ShotBranchDep,
):
    """按 shot_id 恢复对应 interrupt，并记下 target_id 就是这支镜头。

    关口看镜头行，而不是只看 run.status。并行分支可能已经把镜头写成
    awaiting_review，运行行却还停在 running。
    """
    _project_or_404(session, project_id)
    shot = get_shot(session, payload.shot_id)
    if (
        shot is None
        or shot.project_id != project_id
        or shot.status != ShotStatus.AWAITING_REVIEW
    ):
        raise HTTPException(
            status_code=status.HTTP_409_CONFLICT,
            detail="没有可审核的镜头",
        )

    run = get_active_run(session, project_id)
    if run is None or run.status in TERMINAL_RUN_STATUSES:
        raise HTTPException(
            status_code=status.HTTP_409_CONFLICT,
            detail="项目当前不处于可恢复的镜头审核",
        )

    thread_config = _shot_thread_config(run, shot.shot_number)
    match = _matching_shot_interrupt(
        shot_branch, thread_config["configurable"]["thread_id"], shot.id
    )
    if match is None:
        raise HTTPException(
            status_code=status.HTTP_409_CONFLICT,
            detail="没有与该镜头匹配的待恢复中断",
        )

    try:
        shot_branch.invoke(
            Command(resume={match.id: _shot_review_payload(payload)}),
            config=thread_config,
        )
        # 单镜结束（通过或驳回）后按库汇总，够条件就落 shots_approved。
        _join_shots_by_db(project_id, run.id)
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


@router.post("/projects/{project_id}/reconnect-shot-reviews")
def post_reconnect_shot_reviews(
    project_id: uuid.UUID,
    session: SessionDep,
    graph: GraphDep,
    shot_branch: ShotBranchDep,
):
    """抢救：给"视频已生成但审核中断丢失"的镜头重建独立线程并停回审核。

    每镜一条独立 checkpoint，互不影响；已有中断的镜直接跳过。
    """
    _project_or_404(session, project_id)
    run = get_active_run(session, project_id)
    if run is None or run.status in TERMINAL_RUN_STATUSES:
        raise HTTPException(
            status_code=status.HTTP_409_CONFLICT,
            detail="项目当前没有可恢复的运行",
        )

    restored: list[int] = []
    already_ready: list[int] = []
    for shot in list_shots_for_project(session, project_id):
        if shot.status != ShotStatus.AWAITING_REVIEW:
            continue
        thread_id = _shot_thread_id(run, shot.shot_number)
        if _matching_shot_interrupt(shot_branch, thread_id, shot.id) is not None:
            already_ready.append(shot.shot_number)
            continue  # 该镜已有中断
        video_asset_id = preview_video_asset_id_for_shot(session, shot)
        if video_asset_id is None:
            continue
        generation = _next_media_generation(session, run.id, shot.shot_number)
        try:
            _dispatch_shot_branch(
                session,
                run,
                shot,
                shot_branch=shot_branch,
                media_generation=generation,
                reuse_first_frame=True,
                reconnect_review=True,
                video_asset_id=str(video_asset_id),
            )
        except Exception as error:
            logger.exception("镜头 %s 恢复审核失败", shot.shot_number)
            _persist_graph_failure(
                session, run.id, error, operation="reconnect_shot_reviews"
            )
            continue
        if _matching_shot_interrupt(shot_branch, thread_id, shot.id) is not None:
            restored.append(shot.shot_number)

    ready = sorted(set(restored) | set(already_ready))
    if not ready:
        return {"status": "nothing_to_reconnect", "count": 0}
    return {
        "status": "reconnected" if restored else "already_ready",
        "shots": ready,
        "reconnected": restored,
    }


@router.post("/projects/{project_id}/shots/{shot_id}/trigger-video")
def post_trigger_video(
    project_id: uuid.UUID,
    shot_id: uuid.UUID,
    session: SessionDep,
    graph: GraphDep,
    shot_branch: ShotBranchDep,
):
    """放行手动视频闸门：恢复该镜 video_trigger 的 interrupt，提交生视频。

    仅当镜头停在闸门（首帧已就绪、还没提交生视频）时可用。派欧云按次扣费，
    必须由用户点「生成镜头」触发，内容审通过不再自动生视频。
    """
    _project_or_404(session, project_id)
    shot = get_shot(session, shot_id)
    if shot is None or shot.project_id != project_id:
        raise HTTPException(status_code=404, detail="镜头不存在")

    run = get_active_run(session, project_id)
    if run is None or run.status in TERMINAL_RUN_STATUSES:
        raise HTTPException(
            status_code=status.HTTP_409_CONFLICT,
            detail="项目当前没有可恢复的运行",
        )
    thread_id = _shot_thread_id(run, shot.shot_number)

    # 失败镜头没有闸门中断，先在自己的线程里重跑一遍回到闸门。
    if shot.status == ShotStatus.FAILED:
        generation = _next_media_generation(session, run.id, shot.shot_number)
        mark_shot_status(session, shot, ShotStatus.PENDING)
        append_event(
            session,
            project_id=project_id,
            workflow_run_id=run.id,
            event_type="shot_retry_started",
            payload_json={
                "shot_id": str(shot.id),
                "media_generation": generation,
            },
        )
        session.commit()
        try:
            _dispatch_shot_branch(
                session,
                graph,
                run,
                shot,
                shot_branch=shot_branch,
                media_generation=generation,
                reuse_first_frame=True,
            )
        except Exception as error:
            _restore_shot_retry_failure(session, run.id, shot.id, error)
            raise _graph_failure_response(error) from error

    match = _matching_video_trigger_interrupt(shot_branch, thread_id, shot.id)
    if match is None:
        raise HTTPException(
            status_code=status.HTTP_409_CONFLICT,
            detail="该镜头没有待触发的视频生成中断",
        )

    try:
        shot_branch.invoke(
            Command(resume={match.id: {"decision": "generate"}}),
            config=_shot_thread_config(run, shot.shot_number),
        )
    except Exception as error:
        _persist_graph_failure(
            session,
            run.id,
            error,
            operation="video_trigger_resume",
        )
        raise _graph_failure_response(error) from error

    session.commit()
    session.refresh(run)
    return {
        "status": "generating",
        "workflow_run_id": str(run.id),
        "shot_id": str(shot.id),
    }


def _matching_video_trigger_interrupt(graph, thread_id: str, shot_id: uuid.UUID):
    """只匹配 kind=video_trigger 的中断，别误命中镜头审的 shot_review。"""
    snapshot = graph.get_state(_graph_config(thread_id), subgraphs=True)
    for item in _pending_interrupts(snapshot):
        value = getattr(item, "value", None)
        if (
            isinstance(value, dict)
            and value.get("kind") == "video_trigger"
            and _same_shot_id(value.get("shot_id"), shot_id)
        ):
            return item
    return None


def _run_shot_retry(
    session: Session,
    graph: Any,
    shot: Shot,
    run: WorkflowRun,
    *,
    shot_branch: Any,
) -> None:
    """把一镜失败镜头重新推进到视频闸门。

    镜头有自己的独立 checkpoint 线程，重跑只覆盖该线程，
    不会清掉其他镜停在 interrupt 的凭证。
    """
    shot_id = shot.id
    generation = _next_media_generation(session, run.id, shot.shot_number)
    run_id = run.id
    project_id = shot.project_id

    mark_shot_status(session, shot, ShotStatus.PENDING)
    set_run_stage(
        session,
        run,
        "ensure_first_frame_slot",
        WorkflowRunStatus.RUNNING,
    )
    append_event(
        session,
        project_id=project_id,
        workflow_run_id=run_id,
        event_type="shot_retry_started",
        payload_json={
            "shot_id": str(shot_id),
            "media_generation": generation,
        },
    )
    session.commit()

    try:
        _dispatch_shot_branch(
            session,
            run,
            shot,
            shot_branch=shot_branch,
            media_generation=generation,
            reuse_first_frame=True,
        )
    except Exception as error:
        _restore_shot_retry_failure(session, run_id, shot_id, error)
        raise _graph_failure_response(error) from error


@router.post("/shots/{shot_id}/retry")
def post_shot_retry(
    shot_id: uuid.UUID,
    session: SessionDep,
    graph: GraphDep,
    shot_branch: ShotBranchDep,
):
    """只重试已汇合的 failed 镜。

    父图在 partial_failed 时停在 END。直接 Send 子图会在 checkpoint
    落盘前 interrupt，恢复时找不到这支镜头。这里先把运行改回 running，
    再用 update_state 落到 prepare_shot_retry，由它只 Send 这一镜。

    运行必须是该镜媒体任务所属的 partial_failed 运行。若项目已有更新的
    无关运行，返回 409，避免把 retry 打进错误的 thread。
    """
    shot = get_shot(session, shot_id)
    if shot is None:
        raise HTTPException(status_code=404, detail="镜头不存在")
    if shot.status != ShotStatus.FAILED:
        raise HTTPException(
            status_code=status.HTTP_409_CONFLICT,
            detail="只有失败镜头可以重试",
        )

    run = _shot_retry_run(session, shot)
    if run is None:
        raise HTTPException(
            status_code=status.HTTP_409_CONFLICT,
            detail="失败镜头尚未汇合为部分失败，不能重试",
        )
    latest = _latest_run(session, shot.project_id)
    if latest is None or latest.id != run.id:
        raise HTTPException(
            status_code=status.HTTP_409_CONFLICT,
            detail={
                "message": (
                    "项目存在更新的运行，与失败镜头所属的部分失败运行不一致，不能重试"
                ),
                "workflow_run_id": str(run.id),
                "latest_workflow_run_id": str(latest.id) if latest else None,
            },
        )

    _run_shot_retry(session, graph, shot, run, shot_branch=shot_branch)

    session.expire_all()
    shot = get_shot(session, shot_id)
    run = session.get(WorkflowRun, run_id)
    if shot is None or run is None:
        raise HTTPException(status_code=404, detail="镜头不存在")
    return {
        "shot_id": str(shot.id),
        "workflow_run_id": str(run.id),
        "shot_status": shot.status.value,
        "run_status": run.status.value,
    }


@router.post("/shots/{shot_id}/audio-retry")
def post_shot_audio_retry(
    shot_id: uuid.UUID,
    session: SessionDep,
    graph: GraphDep,
    audio_graph: AudioGraphDep,
):
    """只重试 audio_status=failed 的镜头声音。独立 thread_id invoke 子图。

    不走 prepare_shot_retry / update_state，避免碰到父图镜头 interrupt。
    失败时只收回该镜 audio_status，不改视觉 Run 状态。
    """
    shot = get_shot(session, shot_id)
    if shot is None:
        raise HTTPException(status_code=404, detail="镜头不存在")
    if shot.audio_status != AudioStatus.FAILED:
        raise HTTPException(
            status_code=status.HTTP_409_CONFLICT,
            detail="只有失败的声音可以重试",
        )

    run = _shot_speech_run(session, shot)
    latest = _latest_run(session, shot.project_id)
    if run is None or latest is None or latest.id != run.id:
        raise HTTPException(
            status_code=status.HTTP_409_CONFLICT,
            detail={
                "message": (
                    "项目存在更新的运行，与失败镜头所属的运行不一致，不能重试声音"
                ),
                "workflow_run_id": str(run.id) if run else None,
                "latest_workflow_run_id": str(latest.id) if latest else None,
            },
        )

    dialogue_id = _parent_dialogue_artifact_id(graph, run.thread_id)
    if not dialogue_id:
        raise HTTPException(
            status_code=status.HTTP_409_CONFLICT,
            detail="缺少对白成果，不能重试声音",
        )

    generation = _next_speech_generation(session, run.id, shot.shot_number)
    run_id = run.id
    project_id = shot.project_id
    shot_number = shot.shot_number
    thread_id = run.thread_id

    shot.audio_asset_id = None
    mark_shot_audio(session, shot, AudioStatus.GENERATING)
    session.commit()

    retry_config = {
        "configurable": {
            "thread_id": f"{thread_id}:audio-retry:{shot_id}:{generation}"
        }
    }
    try:
        audio_graph.invoke(
            {
                "project_id": str(project_id),
                "workflow_run_id": str(run_id),
                "dialogue_artifact_id": str(dialogue_id),
                "shot_id": str(shot_id),
                "shot_number": shot_number,
                "audio_generation": generation,
            },
            config=retry_config,
            version="v2",
        )
    except Exception as error:
        _restore_audio_retry_failure(session, shot_id, error)
        raise _graph_failure_response(error) from error

    session.expire_all()
    shot = get_shot(session, shot_id)
    run = session.get(WorkflowRun, run_id)
    if shot is None or run is None:
        raise HTTPException(status_code=404, detail="镜头不存在")
    audio_status = shot.audio_status
    return {
        "shot_id": str(shot.id),
        "workflow_run_id": str(run.id),
        "audio_status": (
            audio_status.value
            if isinstance(audio_status, AudioStatus)
            else str(audio_status)
        ),
        "run_status": run.status.value,
    }


@router.post(
    "/projects/{project_id}/compose",
    response_model=ComposeResponse,
    response_model_exclude_none=True,
)
def post_compose(project_id: uuid.UUID, session: SessionDep):
    """补跑成片。不 invoke 主图；与 join_shots 共用 compose_if_ready。"""
    _project_or_404(session, project_id)
    run = _latest_run(session, project_id)
    if run is None or run.status != WorkflowRunStatus.SHOTS_APPROVED:
        raise HTTPException(
            status_code=status.HTTP_409_CONFLICT,
            detail="当前运行不是 shots_approved，不能合成",
        )

    run_id = run.id
    shot_ids = [shot.id for shot in list_shots_for_project(session, project_id)]
    try:
        attempt = compose_if_ready(
            session,
            project_id=project_id,
            workflow_run_id=run_id,
            shot_ids=shot_ids,
            storage_root=Path(get_settings().storage_root),
            require_ready=True,
        )
        session.commit()
    except ComposeNotReadyError as error:
        session.rollback()
        raise HTTPException(
            status_code=status.HTTP_409_CONFLICT,
            detail=str(error) or "镜头尚未齐套，不能合成",
        ) from error
    except Exception as error:
        try:
            _restore_compose_uncaught(session, run_id, error)
        except Exception:
            session.rollback()
        error_message = str(error) or error.__class__.__name__
        raise HTTPException(
            status_code=status.HTTP_500_INTERNAL_SERVER_ERROR,
            detail={
                "message": "合成执行失败",
                "error": error_message,
            },
        ) from error

    session.refresh(run)
    if attempt.succeeded:
        return ComposeResponse(
            composition_asset_id=attempt.asset_id,
            run_status=run.status.value,
        )
    return ComposeResponse(
        status="failed",
        run_status=run.status.value,
        error=attempt.error,
    )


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
