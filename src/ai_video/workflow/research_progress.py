"""资料检索的进度和心跳。

页面靠这些句子知道现在在整理需求还是在联网搜。
心跳过期，或进程重新起来时仍标着进行中，都算这次检索已经断了。
"""

from __future__ import annotations

import uuid
from collections.abc import Callable
from contextvars import ContextVar, Token
from datetime import datetime, timedelta, timezone

from sqlalchemy import select

from ai_video.db import SessionLocal
from ai_video.domain.enums import WorkflowRunStatus
from ai_video.domain.models import WorkflowRun
from ai_video.domain.services import append_event, mark_run_failed

INTERRUPTED = "检索进程已中断"
STALE_AFTER = timedelta(seconds=30)
_publisher: ContextVar[Callable[[str], None] | None] = ContextVar(
    "research_note_publisher",
    default=None,
)


def publish_research_note(text: str, preview: list[dict] | None = None) -> None:
    """当前检索线程里登记一句给页面看的话。写失败不打断检索。

    preview 是到目前为止合并好的资料，页面可以先显示这些，
    等检索全部结束再用定稿替换，用户不用干等。
    """
    writer = _publisher.get()
    if writer is None:
        return
    try:
        writer(text, preview)
    except TypeError:
        # 旧式单参 writer（测试桩等）仍可只用 text。
        try:
            writer(text)
        except Exception:
            return
    except Exception:
        return


def bind_research_notes(project_id: uuid.UUID, run_id: uuid.UUID) -> Token:
    def write(text: str, preview: list[dict] | None = None) -> None:
        _record(project_id, run_id, text, preview)

    return _publisher.set(write)


def reset_research_notes(token: Token) -> None:
    _publisher.reset(token)


def touch_heartbeat(project_id: uuid.UUID, run_id: uuid.UUID) -> None:
    with SessionLocal() as session, session.begin():
        run = session.get(WorkflowRun, run_id)
        if run is None or run.project_id != project_id:
            return
        if run.status != WorkflowRunStatus.RUNNING:
            return
        run.heartbeat_at = datetime.now(timezone.utc)


def fail_interrupted_runs() -> int:
    """进程刚起来时，上次没跑完的进行中运行都已经没有线程了。"""
    now = datetime.now(timezone.utc)
    with SessionLocal() as session, session.begin():
        runs = list(
            session.scalars(
                select(WorkflowRun).where(WorkflowRun.status == WorkflowRunStatus.RUNNING)
            )
        )
        for run in runs:
            run.heartbeat_at = run.heartbeat_at or now
            mark_run_failed(
                session,
                run,
                RuntimeError(INTERRUPTED),
                operation="startup",
            )
        return len(runs)


def reclaim_stale_run(session, run: WorkflowRun) -> bool:
    """线程已经不在跳心跳时，把这条进行中的运行标成中断，好让下一次能重开。"""
    if run.status != WorkflowRunStatus.RUNNING or not _is_stale(run):
        return False
    mark_run_failed(session, run, RuntimeError(INTERRUPTED), operation="research")
    return True


def _is_stale(run: WorkflowRun) -> bool:
    beat = run.heartbeat_at or run.started_at
    if beat.tzinfo is None:
        beat = beat.replace(tzinfo=timezone.utc)
    return datetime.now(timezone.utc) - beat > STALE_AFTER


def _record(
    project_id: uuid.UUID,
    run_id: uuid.UUID,
    text: str,
    preview: list[dict] | None = None,
) -> None:
    with SessionLocal() as session, session.begin():
        run = session.get(WorkflowRun, run_id)
        if run is None or run.project_id != project_id:
            return
        if run.status != WorkflowRunStatus.RUNNING:
            return
        run.heartbeat_at = datetime.now(timezone.utc)
        payload: dict = {"text": text}
        if preview is not None:
            payload["preview"] = preview
        append_event(
            session,
            project_id=project_id,
            workflow_run_id=run_id,
            event_type="research_note",
            payload_json=payload,
        )
