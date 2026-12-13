"""资料检索确认后，用勾选资料写口播稿，然后停住等用户看。"""

from __future__ import annotations

import threading
import time
import uuid
from datetime import datetime, timezone

from sqlalchemy import select

from ai_video.agents.voiceover import generate_voiceover
from ai_video.config import get_settings
from ai_video.db import SessionLocal
from ai_video.domain.enums import ArtifactStatus, ArtifactType, WorkflowRunStatus
from ai_video.domain.models import Artifact, Project, WorkflowRun
from ai_video.domain.services import (
    append_event,
    create_artifact,
    mark_run_failed,
    set_run_stage,
    task_id_for,
)
from ai_video.workflow.script_progress import (
    bind_script_notes,
    publish_script_note,
    publish_script_segment,
    reset_script_notes,
    touch_script_heartbeat,
)


def run_script_from_selection(
    project_id: uuid.UUID,
    run_id: uuid.UUID,
    selected_sources: list[dict],
    *,
    revision_note: str | None = None,
    generation: int = 0,
) -> None:
    """后台写口播稿。只用勾选资料，写完停在 await_script_review。"""
    stop = threading.Event()

    def beat() -> None:
        while not stop.wait(5):
            touch_script_heartbeat(project_id, run_id)

    threading.Thread(target=beat, name="script-heartbeat", daemon=True).start()
    token = bind_script_notes(project_id, run_id)
    try:
        with SessionLocal() as session, session.begin():
            project = session.get(Project, project_id)
            run = session.get(WorkflowRun, run_id)
            if project is None or run is None:
                return
            research = _latest_research(session, project_id)
            if research is None:
                raise RuntimeError("还没有资料检索结果")
            content = dict(research.content_json or {})
            content["selected_sources"] = selected_sources
            content["selected_at"] = datetime.now(timezone.utc).isoformat()
            research.content_json = content
            set_run_stage(session, run, "script", WorkflowRunStatus.RUNNING)
            run.last_error = None
            run.heartbeat_at = datetime.now(timezone.utc)
            append_event(
                session,
                project_id=project_id,
                workflow_run_id=run_id,
                event_type="script_started",
                payload_json={
                    "selected_count": len(selected_sources),
                    "generation": generation,
                },
            )
            source_prompt = project.source_prompt
            research_id = research.id

        publish_script_note(f"已采用 {len(selected_sources)} 条资料，开始写口播稿")
        publish_script_note("正在整理资料")
        time.sleep(0.2)
        publish_script_note("正在写口播稿")

        voiceover = generate_voiceover(
            source_prompt=source_prompt,
            selected_sources=selected_sources,
            revision_note=revision_note,
        )

        for segment in voiceover.get("segments") or []:
            publish_script_note(f"正在写第{segment.get('index')}段")
            publish_script_segment(project_id, run_id, segment)
            time.sleep(0.35)

        publish_script_note("口播稿已写好")
        with SessionLocal() as session, session.begin():
            run = session.get(WorkflowRun, run_id)
            project = session.get(Project, project_id)
            if run is None or project is None:
                return
            _supersede_scripts(session, project_id)
            artifact = create_artifact(
                session,
                project_id=project_id,
                artifact_type=ArtifactType.SCRIPT,
                title="口播稿",
                content_json=voiceover,
                schema_version=str(voiceover.get("schema_version") or "1"),
                status=ArtifactStatus.PENDING_REVIEW,
                created_by_task_id=task_id_for("script", run_id, generation),
            )
            session.flush()
            set_run_stage(
                session,
                run,
                "await_script_review",
                WorkflowRunStatus.AWAITING_REVIEW,
            )
            append_event(
                session,
                project_id=project_id,
                workflow_run_id=run_id,
                event_type="script_created",
                payload_json={
                    "artifact_id": str(artifact.id),
                    "research_artifact_id": str(research_id),
                    "selected_count": len(selected_sources),
                    "segment_count": len(voiceover.get("segments") or []),
                    "generation": generation,
                },
            )
    except Exception as exc:
        with SessionLocal() as session, session.begin():
            run = session.get(WorkflowRun, run_id)
            if run is None or run.status == WorkflowRunStatus.FAILED:
                return
            mark_run_failed(session, run, exc, operation="script")
    finally:
        stop.set()
        reset_script_notes(token)


def _latest_research(session, project_id: uuid.UUID) -> Artifact | None:
    return session.scalar(
        select(Artifact)
        .where(
            Artifact.project_id == project_id,
            Artifact.artifact_type == ArtifactType.RESEARCH,
            Artifact.status != ArtifactStatus.SUPERSEDED,
        )
        .order_by(Artifact.version_number.desc(), Artifact.created_at.desc())
        .limit(1)
    )


def _supersede_scripts(session, project_id: uuid.UUID) -> None:
    scripts = list(
        session.scalars(
            select(Artifact).where(
                Artifact.project_id == project_id,
                Artifact.artifact_type == ArtifactType.SCRIPT,
                Artifact.status != ArtifactStatus.SUPERSEDED,
            )
        )
    )
    for item in scripts:
        item.status = ArtifactStatus.SUPERSEDED