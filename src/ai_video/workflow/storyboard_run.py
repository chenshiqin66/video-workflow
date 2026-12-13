"""口播稿确认后，按段落生成分镜，然后停住等用户看分镜。"""

from __future__ import annotations

import threading
import uuid
from datetime import datetime, timezone

from sqlalchemy import select

from ai_video.agents.storyboard_from_voiceover import generate_storyboard_from_voiceover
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
from ai_video.workflow.script_progress import touch_script_heartbeat

STORYBOARD_TITLE = "分镜设计"


def is_voiceover(artifact: Artifact) -> bool:
    content = artifact.content_json or {}
    return (
        artifact.artifact_type == ArtifactType.SCRIPT
        and artifact.status != ArtifactStatus.SUPERSEDED
        and (content.get("kind") == "voiceover" or artifact.title == "口播稿")
        and isinstance(content.get("segments"), list)
    )


def latest_voiceover(session, project_id: uuid.UUID) -> Artifact | None:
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


def latest_storyboard(session, project_id: uuid.UUID) -> Artifact | None:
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


def run_storyboard_from_voiceover(
    project_id: uuid.UUID,
    run_id: uuid.UUID,
    voiceover_artifact_id: uuid.UUID,
    *,
    generation: int = 0,
) -> None:
    """后台生成分镜。输入是口播稿，写完停在 await_storyboard_review。"""
    stop = threading.Event()

    def beat() -> None:
        while not stop.wait(5):
            touch_script_heartbeat(project_id, run_id)

    threading.Thread(target=beat, name="storyboard-heartbeat", daemon=True).start()
    try:
        with SessionLocal() as session, session.begin():
            project = session.get(Project, project_id)
            voiceover = session.get(Artifact, voiceover_artifact_id)
            if project is None or voiceover is None:
                raise RuntimeError("口播稿不存在，不能生成分镜")
            source_prompt = project.source_prompt
            voiceover_content = dict(voiceover.content_json or {})
            append_event(
                session,
                project_id=project_id,
                workflow_run_id=run_id,
                event_type="storyboard_note",
                payload_json={"text": "已确认口播稿，正在按段落生成分镜"},
            )

        storyboard = generate_storyboard_from_voiceover(
            source_prompt=source_prompt,
            voiceover=voiceover_content,
        )

        with SessionLocal() as session, session.begin():
            run = session.get(WorkflowRun, run_id)
            if run is None:
                return
            _supersede_storyboards(session, project_id)
            artifact = create_artifact(
                session,
                project_id=project_id,
                artifact_type=ArtifactType.STORYBOARD,
                title=STORYBOARD_TITLE,
                content_json=storyboard,
                schema_version=str(storyboard.get("schema_version") or "1"),
                status=ArtifactStatus.PENDING_REVIEW,
                created_by_task_id=task_id_for("storyboard", run_id, generation),
            )
            session.flush()
            set_run_stage(
                session,
                run,
                "await_storyboard_review",
                WorkflowRunStatus.AWAITING_REVIEW,
            )
            append_event(
                session,
                project_id=project_id,
                workflow_run_id=run_id,
                event_type="storyboard_created",
                payload_json={
                    "artifact_id": str(artifact.id),
                    "voiceover_artifact_id": str(voiceover_artifact_id),
                    "shot_count": len(storyboard.get("shots") or []),
                    "generation": generation,
                },
            )
    except Exception as exc:
        with SessionLocal() as session, session.begin():
            run = session.get(WorkflowRun, run_id)
            if run is None or run.status == WorkflowRunStatus.FAILED:
                return
            mark_run_failed(session, run, exc, operation="storyboard")
    finally:
        stop.set()


def _supersede_storyboards(session, project_id: uuid.UUID) -> None:
    rows = session.scalars(
        select(Artifact).where(
            Artifact.project_id == project_id,
            Artifact.artifact_type == ArtifactType.STORYBOARD,
            Artifact.status != ArtifactStatus.SUPERSEDED,
        )
    )
    for item in rows:
        item.status = ArtifactStatus.SUPERSEDED