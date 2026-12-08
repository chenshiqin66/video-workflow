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
from ai_video.agents.runtime import run_content_step
from ai_video.domain.enums import (
    ArtifactStatus,
    ArtifactType,
    GenerationJobStatus,
    WorkflowRunStatus,
)
from ai_video.domain.models import Artifact, GenerationJob, Project, WorkflowRun
from ai_video.domain.services import (
    append_event,
    approve_content_artifacts,
    create_artifact,
    get_artifact,
    get_artifact_by_task_id,
    get_or_create_mock_media_job,
    mark_content_chain_pending_review,
    mark_job_succeeded,
    set_run_stage,
    supersede_pending_content,
    supersede_artifacts_from_role,
    task_id_for,
)
from ai_video.workflow.state import GraphState


ReviewCommand = Command[
    Literal[
        "understand_brief",
        "research",
        "story",
        "script",
        "dialogue",
        "storyboard",
        "mark_content_approved",
    ]
]

CONTENT_ROLES = [
    "brief",
    "research",
    "story",
    "script",
    "dialogue",
    "storyboard",
]
ROLE_CONFIG: dict[str, tuple[str, ArtifactType, str, str | None]] = {
    "brief": (
        "brief_artifact_id",
        ArtifactType.CREATIVE_BRIEF,
        "创意简报",
        None,
    ),
    "research": (
        "research_artifact_id",
        ArtifactType.RESEARCH,
        "内容调研",
        "brief_artifact_id",
    ),
    "story": (
        "story_artifact_id",
        ArtifactType.STORY_OUTLINE,
        "故事大纲",
        "research_artifact_id",
    ),
    "script": (
        "script_artifact_id",
        ArtifactType.SCRIPT,
        "结构化剧本",
        "story_artifact_id",
    ),
    "dialogue": (
        "dialogue_artifact_id",
        ArtifactType.DIALOGUE,
        "对白与旁白",
        "script_artifact_id",
    ),
    "storyboard": (
        "storyboard_artifact_id",
        ArtifactType.STORYBOARD,
        "分镜脚本",
        "dialogue_artifact_id",
    ),
}
ROLE_TO_NODE = {
    "brief": "understand_brief",
    "research": "research",
    "story": "story",
    "script": "script",
    "dialogue": "dialogue",
    "storyboard": "storyboard",
}


class _SliceAWorkflowNodes:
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


class WorkflowNodes(_SliceAWorkflowNodes):
    """内容切片工作流节点。"""

    @staticmethod
    def _project_context(project: Project) -> dict[str, object]:
        return {
            "target_duration": project.target_duration,
            "aspect_ratio": project.aspect_ratio,
            "language": project.language,
            "resolution": project.resolution,
            "frame_rate": project.frame_rate,
        }

    @staticmethod
    def _generation(state: GraphState, role: str) -> int:
        return state.get("content_generations", {}).get(role, 0)

    @staticmethod
    def _content_artifact_ids(
        state: GraphState,
        roles: list[str] = CONTENT_ROLES,
    ) -> list[uuid.UUID]:
        artifact_ids: list[uuid.UUID] = []
        for role in roles:
            state_key = ROLE_CONFIG[role][0]
            artifact_id = state.get(state_key)
            if artifact_id is None:
                raise ValueError(f"内容链缺少 {state_key}")
            artifact_ids.append(uuid.UUID(artifact_id))
        return artifact_ids

    def _run_content_node(
        self,
        state: GraphState,
        *,
        role: str,
    ) -> dict[str, str]:
        project_id, run_id = self._ids(state)
        state_key, artifact_type, title, upstream_key = ROLE_CONFIG[role]
        generation = self._generation(state, role)
        task_id = task_id_for(role, run_id, generation)

        with self.session_factory() as session, session.begin():
            project, run = self._load_context(session, project_id, run_id)
            existing = get_artifact_by_task_id(session, project_id, task_id)
            if existing is not None:
                if existing.artifact_type != artifact_type:
                    raise ValueError(
                        f"幂等任务 {task_id} 对应了错误的 Artifact 类型"
                    )
                return {state_key: str(existing.id)}

            upstream_artifacts: list[dict] = []
            if upstream_key is not None:
                upstream_id_value = state.get(upstream_key)
                if upstream_id_value is None:
                    raise ValueError(f"{role} 缺少上游 {upstream_key}")
                upstream_id = uuid.UUID(upstream_id_value)
                upstream = get_artifact(session, upstream_id)
                if upstream is None or upstream.project_id != project_id:
                    raise ValueError(
                        f"{role} 上游 Artifact 不存在或不属于项目："
                        f"{upstream_id}"
                    )
                upstream_artifacts.append(upstream.content_json)

            stage = ROLE_TO_NODE[role]
            set_run_stage(
                session,
                run,
                stage,
                WorkflowRunStatus.RUNNING,
            )
            content = run_content_step(
                role=role,
                source_prompt=project.source_prompt,
                upstream_artifacts=upstream_artifacts,
                project=self._project_context(project),
                revision_note=state.get("revision_note"),
            )
            artifact = create_artifact(
                session,
                project_id=project_id,
                artifact_type=artifact_type,
                title=title,
                content_json=content,
                schema_version=str(content["schema_version"]),
                status=ArtifactStatus.DRAFT,
                created_by_task_id=task_id,
            )
            session.flush()
            artifact_id = str(artifact.id)
            append_event(
                session,
                project_id=project_id,
                workflow_run_id=run_id,
                event_type=f"{role}_created",
                payload_json={
                    "artifact_id": artifact_id,
                    "generation": generation,
                },
            )

            if role == "storyboard":
                chain_state = dict(state)
                chain_state[state_key] = artifact_id
                mark_content_chain_pending_review(
                    session,
                    project_id,
                    self._content_artifact_ids(chain_state),
                )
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
                    payload_json={"storyboard_artifact_id": artifact_id},
                )

        return {state_key: artifact_id}

    def understand_brief(self, state: GraphState) -> dict[str, str]:
        return self._run_content_node(state, role="brief")

    def research(self, state: GraphState) -> dict[str, str]:
        return self._run_content_node(state, role="research")

    def story(self, state: GraphState) -> dict[str, str]:
        return self._run_content_node(state, role="story")

    def script(self, state: GraphState) -> dict[str, str]:
        return self._run_content_node(state, role="script")

    def dialogue(self, state: GraphState) -> dict[str, str]:
        return self._run_content_node(state, role="dialogue")

    def storyboard(self, state: GraphState) -> dict[str, str]:
        return self._run_content_node(state, role="storyboard")

    def await_content_review(self, state: GraphState) -> ReviewCommand:
        decision = interrupt(
            {
                "kind": "content_review",
                "artifact_id": state["storyboard_artifact_id"],
            }
        )
        if not isinstance(decision, dict):
            raise ValueError("审核恢复载荷必须是对象")
        decision_type = decision.get("decision")
        if decision_type not in {"approve", "reject"}:
            raise ValueError("审核 decision 必须是 approve 或 reject")

        project_id, run_id = self._ids(state)
        with self.session_factory() as session, session.begin():
            _, run = self._load_context(session, project_id, run_id)
            artifact_ids = self._content_artifact_ids(state)

            if decision_type == "approve":
                approve_content_artifacts(
                    session,
                    project_id,
                    artifact_ids,
                )
                set_run_stage(
                    session,
                    run,
                    "mark_content_approved",
                    WorkflowRunStatus.RUNNING,
                )
                append_event(
                    session,
                    project_id=project_id,
                    workflow_run_id=run_id,
                    event_type="content_review_approved",
                    payload_json={
                        "storyboard_artifact_id": state[
                            "storyboard_artifact_id"
                        ],
                        "comment": decision.get("comment"),
                    },
                )
            else:
                redo_from = decision.get("redo_from")
                if redo_from not in CONTENT_ROLES:
                    raise ValueError(
                        "reject 时 redo_from 必须是 "
                        + "、".join(CONTENT_ROLES)
                    )
                supersede_artifacts_from_role(
                    session,
                    project_id,
                    redo_from,
                    self._content_artifact_ids(
                        state,
                        CONTENT_ROLES[
                            CONTENT_ROLES.index(redo_from) :
                        ],
                    ),
                )
                set_run_stage(
                    session,
                    run,
                    ROLE_TO_NODE[redo_from],
                    WorkflowRunStatus.RUNNING,
                )
                append_event(
                    session,
                    project_id=project_id,
                    workflow_run_id=run_id,
                    event_type="content_rejected",
                    payload_json={
                        "redo_from": redo_from,
                        "comment": decision.get("comment"),
                    },
                )

        if decision_type == "approve":
            return Command(goto="mark_content_approved")

        redo_from = decision["redo_from"]
        generations = dict(state.get("content_generations", {}))
        start_index = CONTENT_ROLES.index(redo_from)
        for role in CONTENT_ROLES[start_index:]:
            generations[role] = generations.get(role, 0) + 1
        return Command(
            goto=ROLE_TO_NODE[redo_from],
            update={
                "content_generations": generations,
                "revision_note": decision.get("comment"),
                "redo_from": redo_from,
            },
        )

    def mark_content_approved(self, state: GraphState) -> dict:
        project_id, run_id = self._ids(state)
        with self.session_factory() as session, session.begin():
            _, run = self._load_context(session, project_id, run_id)
            if run.status == WorkflowRunStatus.CONTENT_APPROVED:
                return {}
            set_run_stage(
                session,
                run,
                "content_approved",
                WorkflowRunStatus.CONTENT_APPROVED,
            )
            append_event(
                session,
                project_id=project_id,
                workflow_run_id=run_id,
                event_type="content_approved",
                payload_json={
                    "storyboard_artifact_id": state.get(
                        "storyboard_artifact_id"
                    )
                },
            )
        return {}
