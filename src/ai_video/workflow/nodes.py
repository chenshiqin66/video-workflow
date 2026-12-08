import uuid
from collections.abc import Callable
from pathlib import Path
from typing import Literal

from langchain_core.runnables import RunnableConfig
from langgraph.types import Command, interrupt
from sqlalchemy import func, select
from sqlalchemy.orm import Session

from ai_video.agents.mock_runtime import (
    build_content_bundle,
    build_creative_brief,
)
from ai_video.domain.enums import (
    ArtifactStatus,
    ArtifactType,
    GenerationJobStatus,
    WorkflowRunStatus,
)
from ai_video.domain.models import Artifact, GenerationJob, Project, WorkflowRun
from ai_video.domain.services import (
    append_event,
    create_artifact,
    get_artifact,
    get_or_create_mock_media_job,
    mark_job_succeeded,
    set_run_stage,
    supersede_pending_content,
)
from ai_video.workflow.state import GraphState


ReviewCommand = Command[
    Literal["produce_content_bundle", "submit_mock_media_job"]
]


class WorkflowNodes:
    """持有节点运行依赖，并保证每个节点使用独立短事务。"""

    def __init__(
        self,
        *,
        session_factory: Callable[[], Session],
        storage_root: str | Path,
    ) -> None:
        self.session_factory = session_factory
        self.storage_root = Path(storage_root)

    @staticmethod
    def _ids(state: GraphState) -> tuple[uuid.UUID, uuid.UUID]:
        return (
            uuid.UUID(state["project_id"]),
            uuid.UUID(state["workflow_run_id"]),
        )

    @staticmethod
    def _load_context(
        session: Session,
        project_id: uuid.UUID,
        run_id: uuid.UUID,
    ) -> tuple[Project, WorkflowRun]:
        project = session.get(Project, project_id)
        if project is None:
            raise ValueError(f"项目不存在：{project_id}")
        run = session.get(WorkflowRun, run_id)
        if run is None or run.project_id != project_id:
            raise ValueError(f"工作流运行不存在或不属于项目：{run_id}")
        if run.thread_id != str(run.id):
            raise ValueError(f"工作流 thread_id 非法：{run.thread_id}")
        return project, run

    def create_or_load_context(
        self,
        state: GraphState,
        config: RunnableConfig,
    ) -> dict:
        project_id, run_id = self._ids(state)
        configured_thread_id = config.get("configurable", {}).get("thread_id")
        expected_thread_id = str(run_id)
        if configured_thread_id != expected_thread_id:
            raise ValueError(
                "LangGraph configurable.thread_id 与 workflow_run_id 不匹配："
                f"期望 {expected_thread_id}，实际 {configured_thread_id!r}"
            )
        with self.session_factory() as session, session.begin():
            _, run = self._load_context(session, project_id, run_id)
            set_run_stage(
                session,
                run,
                "create_or_load_context",
                WorkflowRunStatus.RUNNING,
            )
            append_event(
                session,
                project_id=project_id,
                workflow_run_id=run_id,
                event_type="context_loaded",
            )
        return {}

    def understand_brief(self, state: GraphState) -> dict:
        project_id, run_id = self._ids(state)
        task_id = f"{run_id}:understand_brief"
        with self.session_factory() as session, session.begin():
            project, run = self._load_context(session, project_id, run_id)

            state_artifact_id = state.get("brief_artifact_id")
            if state_artifact_id:
                state_artifact = get_artifact(
                    session,
                    uuid.UUID(state_artifact_id),
                )
                if (
                    state_artifact is not None
                    and state_artifact.project_id == project_id
                    and state_artifact.artifact_type
                    == ArtifactType.CREATIVE_BRIEF
                ):
                    return {"brief_artifact_id": str(state_artifact.id)}

            existing = session.scalar(
                select(Artifact)
                .where(
                    Artifact.project_id == project_id,
                    Artifact.artifact_type == ArtifactType.CREATIVE_BRIEF,
                    Artifact.created_by_task_id == task_id,
                )
                .order_by(Artifact.created_at, Artifact.id)
                .limit(1)
            )
            if existing is not None:
                return {"brief_artifact_id": str(existing.id)}

            set_run_stage(
                session,
                run,
                "understand_brief",
                WorkflowRunStatus.RUNNING,
            )
            brief_content = build_creative_brief(project.source_prompt)
            artifact = create_artifact(
                session,
                project_id=project_id,
                artifact_type=ArtifactType.CREATIVE_BRIEF,
                title="创意简报",
                content_json=brief_content,
                schema_version=str(brief_content["schema_version"]),
                status=ArtifactStatus.DRAFT,
                created_by_task_id=task_id,
            )
            session.flush()
            artifact_id = str(artifact.id)
            append_event(
                session,
                project_id=project_id,
                workflow_run_id=run_id,
                event_type="brief_created",
                payload_json={"artifact_id": artifact_id},
            )
        return {"brief_artifact_id": artifact_id}

    def produce_content_bundle(self, state: GraphState) -> dict:
        project_id, run_id = self._ids(state)
        brief_id = uuid.UUID(state["brief_artifact_id"])
        with self.session_factory() as session, session.begin():
            _, run = self._load_context(session, project_id, run_id)
            brief = get_artifact(session, brief_id)
            if brief is None or brief.project_id != project_id:
                raise ValueError(f"创意简报不存在或不属于项目：{brief_id}")

            if (
                run.status == WorkflowRunStatus.AWAITING_REVIEW
                and run.current_stage == "await_content_review"
            ):
                existing = session.scalar(
                    select(Artifact)
                    .where(
                        Artifact.project_id == project_id,
                        Artifact.artifact_type
                        == ArtifactType.CONTENT_BUNDLE,
                        Artifact.status == ArtifactStatus.PENDING_REVIEW,
                        Artifact.created_by_task_id.like(
                            f"{run_id}:produce_content_bundle:%"
                        ),
                    )
                    .order_by(
                        Artifact.version_number.desc(),
                        Artifact.created_at.desc(),
                    )
                    .limit(1)
                )
                if existing is not None:
                    return {"content_artifact_id": str(existing.id)}

            supersede_pending_content(session, project_id)
            content = build_content_bundle(
                brief.content_json,
                state.get("revision_note"),
            )
            latest_version = session.scalar(
                select(func.max(Artifact.version_number)).where(
                    Artifact.project_id == project_id,
                    Artifact.artifact_type == ArtifactType.CONTENT_BUNDLE,
                )
            )
            version_number = (latest_version or 0) + 1
            artifact = create_artifact(
                session,
                project_id=project_id,
                artifact_type=ArtifactType.CONTENT_BUNDLE,
                title="内容包",
                content_json=content,
                schema_version=str(content["schema_version"]),
                status=ArtifactStatus.PENDING_REVIEW,
                created_by_task_id=(
                    f"{run_id}:produce_content_bundle:v{version_number}"
                ),
                version_number=version_number,
            )
            session.flush()
            artifact_id = str(artifact.id)
            set_run_stage(
                session,
                run,
                "await_content_review",
                WorkflowRunStatus.AWAITING_REVIEW,
            )
            append_event(
                session,
                project_id=project_id,
                workflow_run_id=run_id,
                event_type="content_ready",
                payload_json={"artifact_id": artifact_id},
            )
        return {"content_artifact_id": artifact_id}

    def await_content_review(self, state: GraphState) -> ReviewCommand:
        decision = interrupt(
            {
                "kind": "content_review",
                "artifact_id": state["content_artifact_id"],
            }
        )
        if not isinstance(decision, dict):
            raise ValueError("审核恢复载荷必须是对象")
        decision_type = decision.get("decision")
        if decision_type not in {"approve", "reject"}:
            raise ValueError("审核 decision 必须是 approve 或 reject")

        project_id, run_id = self._ids(state)
        artifact_id = uuid.UUID(state["content_artifact_id"])
        with self.session_factory() as session, session.begin():
            _, run = self._load_context(session, project_id, run_id)
            artifact = get_artifact(session, artifact_id)
            if artifact is None or artifact.project_id != project_id:
                raise ValueError(f"待审内容不存在或不属于项目：{artifact_id}")

            if decision_type == "reject":
                artifact.status = ArtifactStatus.SUPERSEDED
                set_run_stage(
                    session,
                    run,
                    "produce_content_bundle",
                    WorkflowRunStatus.RUNNING,
                )
                append_event(
                    session,
                    project_id=project_id,
                    workflow_run_id=run_id,
                    event_type="content_rejected",
                    payload_json={
                        "artifact_id": str(artifact_id),
                        "comment": decision.get("comment"),
                    },
                )
            else:
                artifact.status = ArtifactStatus.APPROVED
                set_run_stage(
                    session,
                    run,
                    "submit_mock_media_job",
                    WorkflowRunStatus.RUNNING,
                )
                append_event(
                    session,
                    project_id=project_id,
                    workflow_run_id=run_id,
                    event_type="content_approved",
                    payload_json={"artifact_id": str(artifact_id)},
                )

        if decision_type == "reject":
            return Command(
                goto="produce_content_bundle",
                update={"revision_note": decision.get("comment")},
            )
        return Command(goto="submit_mock_media_job")

    def submit_mock_media_job(self, state: GraphState) -> dict:
        project_id, run_id = self._ids(state)
        idempotency_key = f"{run_id}:mock_media:v1"
        with self.session_factory() as session, session.begin():
            _, run = self._load_context(session, project_id, run_id)
            set_run_stage(
                session,
                run,
                "submit_mock_media_job",
                WorkflowRunStatus.RUNNING,
            )
            job, created = get_or_create_mock_media_job(
                session,
                project_id=project_id,
                workflow_run_id=run_id,
                idempotency_key=idempotency_key,
            )
            session.flush()
            job_id = str(job.id)
            append_event(
                session,
                project_id=project_id,
                workflow_run_id=run_id,
                event_type="media_job_submitted" if created else "media_job_reused",
                payload_json={"job_id": job_id},
            )
        return {"media_job_id": job_id}

    def await_media_completion(self, state: GraphState) -> dict:
        project_id, run_id = self._ids(state)
        job_id = uuid.UUID(state["media_job_id"])
        with self.session_factory() as session, session.begin():
            _, run = self._load_context(session, project_id, run_id)
            job = session.get(GenerationJob, job_id)
            if (
                job is None
                or job.project_id != project_id
                or job.workflow_run_id != run_id
            ):
                raise ValueError(f"媒体任务不存在或不属于当前运行：{job_id}")
            if job.status == GenerationJobStatus.SUCCEEDED:
                return {}
            set_run_stage(
                session,
                run,
                "await_media_completion",
                WorkflowRunStatus.RUNNING,
            )

            output_path = (
                self.storage_root
                / str(project_id)
                / f"{job_id}.mp4.txt"
            )
            output_path.parent.mkdir(parents=True, exist_ok=True)
            output_path.write_text("mock video placeholder\n", encoding="utf-8")
            mark_job_succeeded(session, job, str(output_path))
            append_event(
                session,
                project_id=project_id,
                workflow_run_id=run_id,
                event_type="media_job_completed",
                payload_json={"job_id": str(job_id)},
            )
        return {}

    def mark_ready_for_compose(self, state: GraphState) -> dict:
        project_id, run_id = self._ids(state)
        with self.session_factory() as session, session.begin():
            _, run = self._load_context(session, project_id, run_id)
            if run.status == WorkflowRunStatus.READY_FOR_COMPOSE:
                return {}
            set_run_stage(
                session,
                run,
                "ready_for_compose",
                WorkflowRunStatus.READY_FOR_COMPOSE,
            )
            append_event(
                session,
                project_id=project_id,
                workflow_run_id=run_id,
                event_type="completed",
            )
        return {}
