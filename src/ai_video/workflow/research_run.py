"""只做到资料检索就停。口播和分镜要等用户看完检索结果再做。"""

import threading
import uuid

from ai_video.config import get_settings
from ai_video.db import SessionLocal
from ai_video.domain.enums import WorkflowRunStatus
from ai_video.domain.models import WorkflowRun
from ai_video.domain.services import mark_run_failed, set_run_stage
from ai_video.workflow.nodes import WorkflowNodes
from ai_video.workflow.research_progress import (
    bind_research_notes,
    publish_research_note,
    reset_research_notes,
    touch_heartbeat,
)


def run_research_only(project_id: uuid.UUID, run_id: uuid.UUID) -> None:
    """后台跑内部简报和检索。写完检索结果后停住，不进入大纲、剧本、口播、分镜。"""
    settings = get_settings()
    nodes = WorkflowNodes(
        session_factory=SessionLocal,
        storage_root=settings.storage_root,
    )
    state = {
        "project_id": str(project_id),
        "workflow_run_id": str(run_id),
    }
    stop = threading.Event()

    def beat() -> None:
        while not stop.wait(5):
            touch_heartbeat(project_id, run_id)

    threading.Thread(target=beat, name="research-heartbeat", daemon=True).start()
    token = bind_research_notes(project_id, run_id)
    try:
        publish_research_note("正在检索资料")
        state.update(nodes.research(state))
        with SessionLocal() as session, session.begin():
            run = session.get(WorkflowRun, run_id)
            if run is None:
                return
            set_run_stage(
                session,
                run,
                "await_research_review",
                WorkflowRunStatus.AWAITING_REVIEW,
            )
    except Exception as exc:
        with SessionLocal() as session, session.begin():
            run = session.get(WorkflowRun, run_id)
            if run is None or run.status == WorkflowRunStatus.FAILED:
                return
            mark_run_failed(session, run, exc, operation="research")
    finally:
        stop.set()
        reset_research_notes(token)
