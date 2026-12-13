"""口播稿生成的进度句子和心跳。

页面靠 script_note 事件知道现在在整理资料还是在写第几段。
心跳逻辑与资料检索共用 WorkflowRun.heartbeat_at，不改 research_progress。
"""

from __future__ import annotations

import uuid
from collections.abc import Callable
from contextvars import ContextVar, Token
from datetime import datetime, timezone

from ai_video.db import SessionLocal
from ai_video.domain.enums import WorkflowRunStatus
from ai_video.domain.models import WorkflowRun
from ai_video.domain.services import append_event

_publisher: ContextVar[Callable[[str], None] | None] = ContextVar(
    "script_note_publisher",
    default=None,
)


def publish_script_note(text: str) -> None:
    writer = _publisher.get()
    if writer is None:
        return
    try:
        writer(text)
    except Exception:
        return


def bind_script_notes(project_id: uuid.UUID, run_id: uuid.UUID) -> Token:
    def write(text: str) -> None:
        _record(project_id, run_id, text)

    return _publisher.set(write)


def reset_script_notes(token: Token) -> None:
    _publisher.reset(token)


def touch_script_heartbeat(project_id: uuid.UUID, run_id: uuid.UUID) -> None:
    with SessionLocal() as session, session.begin():
        run = session.get(WorkflowRun, run_id)
        if run is None or run.project_id != project_id:
            return
        if run.status != WorkflowRunStatus.RUNNING:
            return
        run.heartbeat_at = datetime.now(timezone.utc)


def publish_script_segment(
    project_id: uuid.UUID,
    run_id: uuid.UUID,
    segment: dict,
) -> None:
    """每写出一段就记一条事件，页面可以一段一段显示。"""
    with SessionLocal() as session, session.begin():
        run = session.get(WorkflowRun, run_id)
        if run is None or run.project_id != project_id:
            return
        if run.status != WorkflowRunStatus.RUNNING:
            return
        run.heartbeat_at = datetime.now(timezone.utc)
        append_event(
            session,
            project_id=project_id,
            workflow_run_id=run_id,
            event_type="script_segment",
            payload_json={"segment": segment},
        )


def _record(project_id: uuid.UUID, run_id: uuid.UUID, text: str) -> None:
    with SessionLocal() as session, session.begin():
        run = session.get(WorkflowRun, run_id)
        if run is None or run.project_id != project_id:
            return
        if run.status != WorkflowRunStatus.RUNNING:
            return
        run.heartbeat_at = datetime.now(timezone.utc)
        append_event(
            session,
            project_id=project_id,
            workflow_run_id=run_id,
            event_type="script_note",
            payload_json={"text": text},
        )