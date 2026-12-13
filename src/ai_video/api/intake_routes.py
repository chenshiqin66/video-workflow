"""新建项目的需求对话接口。"""

import json
import logging
import queue
import threading
import uuid
from datetime import datetime
from typing import Annotated, Any

from fastapi import APIRouter, BackgroundTasks, Depends, HTTPException
from fastapi.responses import Response, StreamingResponse
from pydantic import BaseModel, Field
from sqlalchemy import select
from sqlalchemy.orm import Session

from ai_video.agents.intake import (
    IntakeStopped,
    agent_turn,
    empty_collected,
    mock_turn,
    generate_project_name,
    opening_messages,
    project_naming_inputs,
    project_title_from,
    reopen_survey,
    source_prompt_from,
    strip_survey_messages,
)
from ai_video.agents.llm import get_llm
from ai_video.api.deps import get_session
from ai_video.config import get_settings
from ai_video.db import SessionLocal, get_engine
from ai_video.domain.models import (
    IntakeSession,
    Project,
    ReferenceSlot,
    Shot,
    ShotReference,
    WorkflowRun,
)
from ai_video.domain.services import create_project

router = APIRouter(prefix="/api/v1")
SessionDep = Annotated[Session, Depends(get_session)]
_busy_guard = threading.Lock()
_busy: set[uuid.UUID] = set()
_generation: dict[uuid.UUID, int] = {}
_cancelled: dict[uuid.UUID, int] = {}


class IntakeMessageIn(BaseModel):
    text: str = Field(min_length=1, max_length=4000)


class IntakeRead(BaseModel):
    id: uuid.UUID
    status: str
    messages: list[dict[str, Any]]
    ask: dict[str, Any] | None
    collected: dict[str, Any]
    project_id: uuid.UUID | None
    survey_done: bool = False


class ProjectListItem(BaseModel):
    id: uuid.UUID
    title: str
    status: str
    intake_id: uuid.UUID
    intake_status: str
    pending: bool
    pending_question: str | None = None
    duration_seconds: int | None
    updated_at: datetime
    # 最新一条工作流运行的阶段和状态；还没有工作流时为 null。
    current_stage: str | None = None
    run_status: str | None = None
    # 第 1 镜首帧图作封面；还没有首帧时为 null。
    cover_url: str | None = None


@router.post("/intakes", response_model=IntakeRead, status_code=201)
def post_intake(session: SessionDep):
    row = IntakeSession(
        id=uuid.uuid4(),
        messages=opening_messages(),
        collected=empty_collected(),
        pending_ask=None,
        expecting=None,
        status="collecting",
        project_id=None,
    )
    session.add(row)
    session.flush()
    return _read(row)


@router.get("/intakes/{intake_id}", response_model=IntakeRead)
def get_intake(intake_id: uuid.UUID, session: SessionDep):
    return _read(_row_or_404(session, intake_id))


@router.post("/intakes/{intake_id}/reopen", response_model=IntakeRead)
def post_reopen(intake_id: uuid.UUID, session: SessionDep):
    """继续沟通：把收口标记改成否，恢复输入。不调用模型。"""
    if not _try_begin(intake_id):
        raise HTTPException(status_code=409, detail="上一句还在处理，等这一问出现再发。")
    try:
        row = _row_or_404(session, intake_id)
        state = {
            "messages": list(row.messages),
            "collected": dict(row.collected),
            "pending_ask": row.pending_ask,
            "status": row.status,
            "expecting": row.expecting,
        }
        try:
            updated = reopen_survey(state)
        except ValueError as exc:
            raise HTTPException(status_code=409, detail=str(exc)) from exc
        row.messages = updated["messages"]
        row.collected = updated["collected"]
        row.pending_ask = updated["pending_ask"]
        row.status = updated["status"]
        row.expecting = updated.get("expecting")
        session.flush()
        return _read(row)
    finally:
        _end(intake_id)


@router.post("/intakes/{intake_id}/messages", response_model=IntakeRead)
def post_intake_message(
    intake_id: uuid.UUID,
    payload: IntakeMessageIn,
    session: SessionDep,
    background: BackgroundTasks,
):
    if not _try_begin(intake_id):
        raise HTTPException(status_code=409, detail="上一句还在处理，等这一问出现再发。")
    try:
        return _post_intake_message(intake_id, payload, session, background)
    finally:
        _end(intake_id)


@router.post("/intakes/{intake_id}/stop", status_code=204)
def stop_intake_message(intake_id: uuid.UUID) -> Response:
    """停掉正在生成的这一句。模型那一头会自己结束，结果不写入对话。"""
    _request_cancel(intake_id)
    return Response(status_code=204)


@router.post("/intakes/{intake_id}/messages/stream")
def post_intake_message_stream(
    intake_id: uuid.UUID,
    payload: IntakeMessageIn,
):
    """真流式：一边生成一边推 SSE。原来的 JSON 接口保留不动。"""
    generation = _try_begin(intake_id)
    if generation is None:
        raise HTTPException(status_code=409, detail="上一句还在处理，等这一问出现再发。")
    text = payload.text.strip()
    if not text:
        _end(intake_id)
        raise HTTPException(status_code=422, detail="请先说一句话")

    def event_stream():
        get_engine()
        session = SessionLocal()
        events: queue.Queue[tuple[str, Any] | None] = queue.Queue()

        def emit(kind: str, data: Any) -> None:
            events.put((kind, data))

        def worker() -> None:
            try:
                row = _row_or_404(session, intake_id)
                state = {
                    "messages": list(row.messages),
                    "collected": dict(row.collected),
                    "pending_ask": row.pending_ask,
                    "status": row.status,
                    "expecting": row.expecting,
                }

                def on_piece(piece: str) -> None:
                    if _is_cancelled(intake_id, generation):
                        raise IntakeStopped()
                    emit("delta", {"text": piece})

                updated = _advance_stream(
                    state,
                    text,
                    on_piece,
                    should_stop=lambda: _is_cancelled(intake_id, generation),
                )
                if _is_cancelled(intake_id, generation):
                    session.rollback()
                    emit("stopped", {})
                    return
                row.messages = updated["messages"]
                row.collected = _keep_naming_fields(session, row, updated["collected"])
                row.pending_ask = updated["pending_ask"]
                row.status = updated["status"]
                row.expecting = updated.get("expecting")
                if _spoken(row):
                    _sync_project(session, row)
                session.commit()
                body = _read(row).model_dump(mode="json")
                emit("done", body)
                _end(intake_id)  # 回复已经写完，放开忙碌锁，起名期间用户可以继续发
                # 起名放在 done 之后：回复和选项先出现，名字随后用 title 事件补上。
                named = _name_project(intake_id, session)
                if named:
                    emit("title", {"project_name": named})
            except IntakeStopped:
                session.rollback()
                emit("stopped", {})
            except HTTPException as exc:
                session.rollback()
                detail = exc.detail
                emit("error", {"detail": detail if isinstance(detail, str) else str(detail)})
            except ValueError as exc:
                session.rollback()
                emit("error", {"detail": str(exc)})
            except Exception as exc:
                session.rollback()
                emit(
                    "error",
                    {"detail": f"文本模型没有答上：{exc.__class__.__name__}"},
                )
            finally:
                session.close()
                _end(intake_id)
                events.put(None)

        threading.Thread(target=worker, daemon=True).start()
        try:
            while True:
                item = events.get()
                if item is None:
                    break
                kind, data = item
                yield f"event: {kind}\ndata: {json.dumps(data, ensure_ascii=False)}\n\n"
        finally:
            _request_cancel(intake_id, generation)

    return StreamingResponse(
        event_stream(),
        media_type="text/event-stream",
        headers={
            "Cache-Control": "no-cache, no-transform",
            "Connection": "keep-alive",
            "X-Accel-Buffering": "no",
        },
    )


def _advance_stream(
    state: dict[str, Any],
    text: str,
    on_delta,
    should_stop=None,
) -> dict[str, Any]:
    settings = get_settings()
    if settings.intake_llm_mode == "mock" or not (
        settings.qwen_api_key or settings.content_llm_api_key
    ):
        if should_stop is not None and should_stop():
            raise IntakeStopped()
        return mock_turn(state, text)
    try:
        return agent_turn(
            state,
            text,
            get_llm(streaming=True),
            on_delta=on_delta,
            should_stop=should_stop,
        )
    except IntakeStopped:
        raise
    except HTTPException:
        raise
    except Exception as exc:
        raise HTTPException(
            status_code=502, detail=f"文本模型没有答上：{exc.__class__.__name__}"
        ) from exc


def _post_intake_message(
    intake_id: uuid.UUID,
    payload: IntakeMessageIn,
    session: Session,
    background: BackgroundTasks,
):
    row = _row_or_404(session, intake_id)
    state = {
        "messages": list(row.messages),
        "collected": dict(row.collected),
        "pending_ask": row.pending_ask,
        "status": row.status,
        "expecting": row.expecting,
    }
    try:
        updated = _advance(state, payload.text.strip())
    except ValueError as exc:
        raise HTTPException(status_code=422, detail=str(exc)) from exc
    row.messages = updated["messages"]
    row.collected = _keep_naming_fields(session, row, updated["collected"])
    row.pending_ask = updated["pending_ask"]
    row.status = updated["status"]
    row.expecting = updated.get("expecting")
    if _spoken(row):
        _sync_project(session, row)
    session.flush()
    session.commit()
    background.add_task(_name_project, intake_id)
    return _read(row)


@router.get("/projects", response_model=list[ProjectListItem])
def list_projects(session: SessionDep, trashed: bool = False):
    """工作台列表。trashed 为真时只列回收站。打开时把漏挂的项目补上。"""
    _attach_spoken_projects(session)
    session.flush()
    return _project_cards(session, trashed=trashed)


def _advance(state: dict[str, Any], text: str) -> dict[str, Any]:
    settings = get_settings()
    if settings.intake_llm_mode == "mock" or not (
        settings.qwen_api_key or settings.content_llm_api_key
    ):
        return mock_turn(state, text)
    try:
        return agent_turn(state, text, get_llm())
    except Exception as exc:
        raise HTTPException(status_code=502, detail=f"文本模型没有答上：{exc.__class__.__name__}") from exc


def _try_begin(intake_id: uuid.UUID) -> int | None:
    with _busy_guard:
        if intake_id in _busy:
            return None
        _busy.add(intake_id)
        generation = _generation.get(intake_id, 0) + 1
        _generation[intake_id] = generation
        return generation


def _end(intake_id: uuid.UUID) -> None:
    with _busy_guard:
        _busy.discard(intake_id)


def _request_cancel(intake_id: uuid.UUID, generation: int | None = None) -> None:
    with _busy_guard:
        current = _generation.get(intake_id)
        if current is None:
            return
        if generation is not None and generation != current:
            return
        _cancelled[intake_id] = current if generation is None else generation


def _is_cancelled(intake_id: uuid.UUID, generation: int) -> bool:
    with _busy_guard:
        return _cancelled.get(intake_id) == generation


logger = logging.getLogger(__name__)


def _lock_intake(session: Session, intake_id: uuid.UUID) -> IntakeSession | None:
    return session.scalar(
        select(IntakeSession)
        .where(IntakeSession.id == intake_id)
        .with_for_update()
        .execution_options(populate_existing=True)
    )


def _keep_naming_fields(session: Session, row: IntakeSession, incoming: dict[str, Any]) -> dict[str, Any]:
    """这一轮开始时读到的 collected 可能没有后来写进去的项目名。锁住这一行重读，把名字留住。"""
    # 先把这一轮改过的消息、状态写下去，再锁行重读，否则重读会把这些改动冲掉。
    session.flush()
    locked = _lock_intake(session, row.id)
    existing = dict((locked if locked is not None else row).collected or {})
    merged = dict(incoming)
    for key in ("project_name", "project_name_attempted"):
        if existing.get(key) and not merged.get(key):
            merged[key] = existing[key]
    return merged


def _naming_model():
    return get_llm().model_copy(update={"request_timeout": 30, "max_retries": 0})


def _claim_naming(intake_id: uuid.UUID) -> dict[str, Any] | None:
    """两问都答过且没起过名：先记下「已尝试」，保证只调一次模型。"""
    get_engine()
    with SessionLocal() as session:
        row = _lock_intake(session, intake_id)
        if row is None:
            return None
        inputs = project_naming_inputs(dict(row.collected or {}), list(row.messages or []))
        if inputs is None:
            return None
        collected = dict(row.collected or {})
        collected["project_name_attempted"] = True
        row.collected = collected
        session.commit()
        return inputs


def _store_project_name(intake_id: uuid.UUID, name: str) -> str | None:
    with SessionLocal() as session:
        row = _lock_intake(session, intake_id)
        if row is None:
            return None
        collected = dict(row.collected or {})
        if str(collected.get("project_name") or "").strip():
            return str(collected["project_name"])
        collected["project_name"] = name
        row.collected = collected
        if row.project_id is not None:
            project = session.get(Project, row.project_id)
            if project is not None:
                project.title = name
        elif _spoken(row):
            _sync_project(session, row)
        session.commit()
        return name


def _name_project(intake_id: uuid.UUID, turn_session: Session | None = None) -> str | None:
    """回答完前两问后自动起名，只调一次模型。任何失败都不影响对话。"""
    try:
        if turn_session is not None:
            # 流式这一轮的会话已经提交，结束掉它的事务，免得一直占着行锁等起名。
            turn_session.rollback()
        settings = get_settings()
        if settings.intake_llm_mode == "mock" or not (
            settings.qwen_api_key or settings.content_llm_api_key
        ):
            return None
        inputs = _claim_naming(intake_id)
        if inputs is None:
            return None
        name = generate_project_name(inputs, _naming_model())
        if not name:
            return None
        return _store_project_name(intake_id, name)
    except Exception as exc:
        logger.warning("项目起名没有成功：%s", exc.__class__.__name__)
        return None




def _row_or_404(session: Session, intake_id: uuid.UUID) -> IntakeSession:
    row = session.get(IntakeSession, intake_id)
    if row is None:
        raise HTTPException(status_code=404, detail="需求对话不存在")
    return row


def _user_text(item: dict[str, Any]) -> str:
    if item.get("role") != "user":
        return ""
    return str(item.get("content") or "").strip()


def _spoken(row: IntakeSession) -> bool:
    return any(_user_text(item) for item in row.messages or [])


def _card_title(row: IntakeSession) -> str:
    title = project_title_from(row.collected or {})
    if title != "未命名项目":
        return title
    for item in row.messages or []:
        text = _user_text(item)
        if text:
            return text[:255]
    return title


def _sync_project(session: Session, row: IntakeSession) -> None:
    collected = row.collected
    title = _card_title(row)
    if row.project_id is None:
        project = create_project(
            session,
            title,
            source_prompt_from(collected),
            target_duration=int(collected.get("duration_seconds") or 60),
        )
        session.flush()
        row.project_id = project.id
        return
    started = session.scalar(
        select(WorkflowRun.id).where(WorkflowRun.project_id == row.project_id).limit(1)
    )
    if started is not None:
        return
    project = session.get(Project, row.project_id)
    if project is None:
        return
    project.title = title
    project.source_prompt = source_prompt_from(collected)
    project.target_duration = int(collected.get("duration_seconds") or 60)


def _attach_spoken_projects(session: Session) -> None:
    rows = session.scalars(
        select(IntakeSession).where(IntakeSession.project_id.is_(None))
    ).all()
    for row in rows:
        if _spoken(row):
            _sync_project(session, row)


def _latest_runs(
    session: Session, project_ids: list[uuid.UUID]
) -> dict[uuid.UUID, WorkflowRun]:
    """一次查询取出每个项目最新的一条工作流运行。"""
    if not project_ids:
        return {}
    runs = session.scalars(
        select(WorkflowRun)
        .where(WorkflowRun.project_id.in_(project_ids))
        .order_by(
            WorkflowRun.project_id,
            WorkflowRun.started_at.desc(),
            WorkflowRun.id.desc(),
        )
        .distinct(WorkflowRun.project_id)
    ).all()
    return {run.project_id: run for run in runs}


def _covers_for_first_shots(
    session: Session, project_ids: list[uuid.UUID]
) -> dict[uuid.UUID, str]:
    """每个项目第 1 镜的首帧封面 URL。工作流首帧优先，其次手动坑位图。"""
    if not project_ids:
        return {}
    covers: dict[uuid.UUID, str] = {}
    shots = session.scalars(
        select(Shot).where(
            Shot.project_id.in_(project_ids), Shot.shot_number == 1
        )
    ).all()
    shot_ids = [shot.id for shot in shots]
    if shot_ids:
        rows = session.execute(
            select(ReferenceSlot.project_id, ReferenceSlot.selected_asset_id)
            .where(
                ReferenceSlot.shot_id.in_(shot_ids),
                ReferenceSlot.slot_type == "first_frame",
                ReferenceSlot.selected_asset_id.is_not(None),
            )
            .order_by(ReferenceSlot.updated_at.desc())
        ).all()
        for project_id, asset_id in rows:
            covers.setdefault(project_id, f"/api/v1/assets/{asset_id}/file")
    missing = [pid for pid in project_ids if pid not in covers]
    if missing:
        manual = session.scalars(
            select(ShotReference)
            .where(
                ShotReference.project_id.in_(missing),
                ShotReference.shot_number == 1,
                ShotReference.slot == "first_frame",
            )
            .order_by(ShotReference.updated_at.desc())
        ).all()
        for item in manual:
            covers.setdefault(
                item.project_id,
                f"/api/v1/projects/{item.project_id}/shots/1/references/first_frame/file",
            )
    return covers


def _project_cards(session: Session, trashed: bool = False) -> list[ProjectListItem]:
    rows = session.scalars(
        select(IntakeSession)
        .where(IntakeSession.project_id.is_not(None))
        .order_by(IntakeSession.updated_at.desc())
    ).all()
    seen: set[uuid.UUID] = set()
    picked: list[tuple[Project, IntakeSession]] = []
    for row in rows:
        if row.project_id in seen or row.project_id is None:
            continue
        project = session.get(Project, row.project_id)
        if project is None:
            continue
        if (project.deleted_at is not None) != trashed:
            continue
        seen.add(row.project_id)
        picked.append((project, row))
    if trashed:
        picked.sort(key=lambda pair: pair[0].deleted_at or pair[1].updated_at, reverse=True)
    latest_runs = _latest_runs(session, [project.id for project, _ in picked])
    covers = _covers_for_first_shots(session, [project.id for project, _ in picked])
    items: list[ProjectListItem] = []
    for project, row in picked:
        seconds = (row.collected or {}).get("duration_seconds")
        run = latest_runs.get(project.id)
        status = project.status.value if hasattr(project.status, "value") else str(project.status)
        question = ""
        if isinstance(row.pending_ask, dict):
            question = str(row.pending_ask.get("question") or "").strip()
        items.append(
            ProjectListItem(
                id=project.id,
                title=project.title,
                status=status,
                intake_id=row.id,
                intake_status=row.status,
                pending=row.pending_ask is not None,
                pending_question=question[:80] or None,
                duration_seconds=int(seconds) if seconds else None,
                updated_at=row.updated_at,
                current_stage=(run.current_stage or None) if run else None,
                run_status=(
                    run.status.value if hasattr(run.status, "value") else str(run.status)
                )
                if run
                else None,
                cover_url=covers.get(project.id),
            )
        )
    return items


def _repair_survey_line(row: IntakeSession) -> None:
    """已经写进气泡的字段句子删掉。这个值只留在运行时。"""
    messages = list(row.messages or [])
    stripped = strip_survey_messages(messages)
    if [(item.get("role"), item.get("content")) for item in stripped] != [
        (item.get("role"), item.get("content")) for item in messages
    ]:
        row.messages = stripped


def _read(row: IntakeSession) -> IntakeRead:
    _repair_survey_line(row)
    collected = dict(row.collected or {})
    survey_done = bool(collected.get("survey_done")) or row.status == "ready"
    return IntakeRead(
        id=row.id,
        status=row.status,
        messages=list(row.messages),
        ask=row.pending_ask,
        collected=collected,
        project_id=row.project_id,
        survey_done=survey_done,
    )
