import threading
import uuid
from collections.abc import Callable
from pathlib import Path
from typing import Literal

from langchain_core.runnables import RunnableConfig
from langgraph.types import Command, interrupt
from sqlalchemy import func, select
from sqlalchemy.orm import Session

from ai_video.agents.mock_runtime import build_content_bundle
from ai_video.agents.runtime import run_content_step
from ai_video.agents.storyboard_from_voiceover import generate_storyboard_from_voiceover
from ai_video.audio.concurrency import get_audio_concurrency_gate
from ai_video.audio.runtime import get_audio_provider
from ai_video.workflow.script_progress import touch_script_heartbeat
from ai_video.config import get_settings
from ai_video.media.playable import copy_playable_video
from ai_video.domain.enums import (
    ArtifactStatus,
    ArtifactType,
    AudioStatus,
    GenerationJobStatus,
    MediaType,
    ReferenceSlotStatus,
    ShotStatus,
    WorkflowRunStatus,
)
from ai_video.domain.models import (
    Artifact,
    Asset,
    GenerationJob,
    Project,
    ReferenceSlot,
    Shot,
    WorkflowEvent,
    WorkflowRun,
)
from ai_video.domain.services import (
    append_event,
    approve_content_artifacts,
    FIRST_FRAME_SLOT_TYPE,
    bind_slot_asset,
    TERMINAL_RUN_STATUSES,
    compose_if_ready,
    create_artifact,
    create_asset,
    get_artifact,
    get_artifact_by_task_id,
    get_asset,
    get_or_create_first_frame_slot,
    get_or_create_generation_job,
    get_or_create_mock_media_job,
    get_shot,
    mark_content_chain_pending_review,
    mark_job_succeeded,
    mark_run_failed,
    mark_shot_audio,
    mark_shot_status,
    materialize_all_shots as materialize_project_shots,
    media_job_idempotency_key,
    resolve_shot_dialogue_text,
    set_run_stage,
    speech_job_idempotency_key,
    supersede_pending_content,
    supersede_artifacts_from_role,
    task_id_for,
)
from ai_video.media.concurrency import get_media_concurrency_gate
from ai_video.media.prompts import build_video_prompt as render_video_prompt
from ai_video.media.runtime import get_media_provider
from ai_video.workflow.state import GraphState


ReviewCommand = Command[
    Literal[
        "research",
        "voiceover",
        "storyboard",
        "materialize_all_shots",
    ]
]
ShotReviewCommand = Command[
    Literal[
        "submit_image_job",
        "build_video_prompt",
        "shot_branch_done",
    ]
]

CONTENT_ROLES = [
    "research",
    "script",
    "storyboard",
]
ROLE_CONFIG: dict[str, tuple[str, ArtifactType, str, str | None]] = {
    "research": (
        "research_artifact_id",
        ArtifactType.RESEARCH,
        "内容调研",
        None,
    ),
    "script": (
        "script_artifact_id",
        ArtifactType.SCRIPT,
        "口播稿",
        "research_artifact_id",
    ),
    "storyboard": (
        "storyboard_artifact_id",
        ArtifactType.STORYBOARD,
        "分镜设计",
        "script_artifact_id",
    ),
}
ROLE_TO_NODE = {
    "research": "research",
    "script": "voiceover",
    "storyboard": "storyboard",
}


def _supersede_type(session, project_id, artifact_type) -> None:
    """把同类成果的旧版本置为 superseded，保持单条有效。"""
    rows = session.scalars(
        select(Artifact).where(
            Artifact.project_id == project_id,
            Artifact.artifact_type == artifact_type,
            Artifact.status != ArtifactStatus.SUPERSEDED,
        )
    )
    for item in rows:
        item.status = ArtifactStatus.SUPERSEDED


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
        run = session.get(WorkflowRun, run_id, with_for_update=True)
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
        updates: dict[str, list] = {}
        if not state.get("shot_results"):
            updates["shot_results"] = []
        if not state.get("audio_results"):
            updates["audio_results"] = []
        return updates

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
            copy_playable_video(output_path)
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
    """内容链通过后 fan-out 多镜媒体，汇合到 shots_approved 或 partial_failed。"""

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
            # 模型或联网搜可能很慢。先提交，放开这条运行记录上的锁，
            # 进度和心跳才能用另一条连接写进去。
            source_prompt = project.source_prompt
            project_context = self._project_context(project)

        content = run_content_step(
            role=role,
            source_prompt=source_prompt,
            upstream_artifacts=upstream_artifacts,
            project=project_context,
            revision_note=state.get("revision_note"),
        )

        with self.session_factory() as session, session.begin():
            project, run = self._load_context(session, project_id, run_id)
            existing = get_artifact_by_task_id(session, project_id, task_id)
            if existing is not None:
                if existing.artifact_type != artifact_type:
                    raise ValueError(
                        f"幂等任务 {task_id} 对应了错误的 Artifact 类型"
                    )
                return {state_key: str(existing.id)}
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


        return {state_key: artifact_id}

    def research(self, state: GraphState) -> dict[str, str]:
        """资料检索。把进度上报绑到本次 run，页面才能边搜边显。"""
        from ai_video.workflow.research_progress import (
            bind_research_notes,
            reset_research_notes,
        )

        project_id, run_id = self._ids(state)
        token = bind_research_notes(project_id, run_id)
        try:
            return self._run_content_node(state, role="research")
        finally:
            reset_research_notes(token)

    def await_research_review(self, state: GraphState) -> Command[str]:
        """第一个停靠点：资料搜完，等用户勾选要采纳的资料。"""
        project_id, run_id = self._ids(state)
        with self.session_factory() as session, session.begin():
            _, run = self._load_context(session, project_id, run_id)
            set_run_stage(
                session, run, "await_research_review",
                WorkflowRunStatus.AWAITING_REVIEW,
            )
        decision = interrupt(
            {
                "kind": "research_review",
                "research_artifact_id": state.get("research_artifact_id"),
            }
        )
        if not isinstance(decision, dict):
            raise ValueError("资料确认载荷必须是对象")
        selected = decision.get("selected_sources") or []
        if not isinstance(selected, list) or not selected:
            raise ValueError("请至少勾选一条资料")
        revision_note = decision.get("revision_note")
        with self.session_factory() as session, session.begin():
            _, run = self._load_context(session, project_id, run_id)
            set_run_stage(session, run, "script", WorkflowRunStatus.RUNNING)
            run.last_error = None
            append_event(
                session,
                project_id=project_id,
                workflow_run_id=run_id,
                event_type="research_selected",
                payload_json={"selected_count": len(selected)},
            )
        return Command(
            goto="voiceover",
            update={
                "selected_sources": [dict(item) for item in selected],
                "revision_note": revision_note,
            },
        )

    def voiceover(self, state: GraphState) -> dict[str, str]:
        """第二段：用勾选资料写口播稿，写完停 await_script_review。"""
        from ai_video.agents.voiceover import generate_voiceover
        from ai_video.workflow.script_progress import (
            bind_script_notes,
            publish_script_note,
            publish_script_segment,
            reset_script_notes,
        )

        project_id, run_id = self._ids(state)
        raw_selected = state.get("selected_sources") or []
        selected = [dict(item) for item in raw_selected]
        if not selected:
            raise RuntimeError("没有勾选资料，不能写口播稿")
        generation = self._generation(state, "script")
        task_id = task_id_for("script", run_id, generation)

        with self.session_factory() as session, session.begin():
            project, run = self._load_context(session, project_id, run_id)
            existing = get_artifact_by_task_id(session, project_id, task_id)
            if existing is not None:
                return {"script_artifact_id": str(existing.id)}
            source_prompt = project.source_prompt or ""
            set_run_stage(session, run, "script", WorkflowRunStatus.RUNNING)
            run.last_error = None
            append_event(
                session,
                project_id=project_id,
                workflow_run_id=run_id,
                event_type="script_started",
                payload_json={
                    "selected_count": len(selected),
                    "generation": generation,
                },
            )
            research_id = state.get("research_artifact_id")

        token = bind_script_notes(project_id, run_id)
        stop = threading.Event()

        def beat() -> None:
            while not stop.wait(5):
                touch_script_heartbeat(project_id, run_id)

        threading.Thread(target=beat, name="script-heartbeat", daemon=True).start()
        try:
            publish_script_note(f"已采用 {len(selected)} 条资料，开始写口播稿")
            publish_script_note("正在整理资料")
            voiceover = generate_voiceover(
                source_prompt=source_prompt,
                selected_sources=selected,
                revision_note=state.get("revision_note"),
            )
            for segment in voiceover.get("segments") or []:
                publish_script_note(f"正在写第{segment.get('index')}段")
                publish_script_segment(project_id, run_id, segment)
        finally:
            stop.set()
            reset_script_notes(token)

        with self.session_factory() as session, session.begin():
            project, run = self._load_context(session, project_id, run_id)
            existing = get_artifact_by_task_id(session, project_id, task_id)
            if existing is not None:
                return {"script_artifact_id": str(existing.id)}
            _supersede_type(session, project_id, ArtifactType.SCRIPT)
            artifact = create_artifact(
                session,
                project_id=project_id,
                artifact_type=ArtifactType.SCRIPT,
                title="口播稿",
                content_json=voiceover,
                schema_version=str(voiceover.get("schema_version") or "1"),
                status=ArtifactStatus.PENDING_REVIEW,
                created_by_task_id=task_id,
            )
            session.flush()
            artifact_id = str(artifact.id)
            set_run_stage(
                session, run, "await_script_review", WorkflowRunStatus.AWAITING_REVIEW
            )
            append_event(
                session,
                project_id=project_id,
                workflow_run_id=run_id,
                event_type="script_created",
                payload_json={
                    "artifact_id": artifact_id,
                    "research_artifact_id": research_id,
                    "selected_count": len(selected),
                    "segment_count": len(voiceover.get("segments") or []),
                    "generation": generation,
                },
            )
            return {"script_artifact_id": artifact_id}

    def await_script_review(self, state: GraphState) -> Command[str]:
        """第三个停靠点：口播稿写完，等用户确认后再生成分镜。

        内容审 reject 重做时，同一次 invoke 里再次到达本节点，
        interrupt 已失效，直接续跑到分镜审。
        """
        if state.get("skip_script_review"):
            return Command(goto="storyboard")
        project_id, run_id = self._ids(state)
        with self.session_factory() as session, session.begin():
            _, run = self._load_context(session, project_id, run_id)
            set_run_stage(
                session, run, "await_script_review",
                WorkflowRunStatus.AWAITING_REVIEW,
            )
        decision = interrupt(
            {
                "kind": "script_review",
                "script_artifact_id": state.get("script_artifact_id"),
            }
        )
        if not isinstance(decision, dict):
            raise ValueError("口播稿审核载荷必须是对象")
        decision_type = decision.get("decision")
        if decision_type not in {"approve", "reject"}:
            raise ValueError("口播稿审核 decision 必须是 approve 或 reject")
        with self.session_factory() as session, session.begin():
            _, run = self._load_context(session, project_id, run_id)
            if decision_type == "approve":
                set_run_stage(session, run, "storyboard", WorkflowRunStatus.RUNNING)
                append_event(
                    session,
                    project_id=project_id,
                    workflow_run_id=run_id,
                    event_type="script_approved",
                    payload_json={},
                )
        if decision_type == "approve":
            return Command(goto="storyboard")
        generations = dict(state.get("content_generations") or {})
        generations["script"] = generations.get("script", 0) + 1
        return Command(
            goto="voiceover",
            update={
                "content_generations": generations,
                "revision_note": decision.get("comment"),
            },
        )

    def _decide_deferred_purpose(self, state: GraphState) -> None:
        """用户选了「不确定」时，写脚本前根据已检索的材料定目的。"""
        from ai_video.agents.purpose import resolve_script_source_prompt

        project_id, _run_id = self._ids(state)
        with self.session_factory() as session, session.begin():
            project = session.get(Project, project_id)
            if project is None or "待根据参考材料决定" not in (project.source_prompt or ""):
                return
            research_id = state.get("research_artifact_id")
            if not research_id:
                raise RuntimeError("还没有参考材料，不能定目的")
            research = get_artifact(session, uuid.UUID(str(research_id)))
            if research is None or research.project_id != project_id:
                raise RuntimeError("还没有参考材料，不能定目的")
            project.source_prompt = resolve_script_source_prompt(
                project.source_prompt,
                research.content_json,
            )

    def storyboard(self, state: GraphState) -> dict[str, str]:
        """第三段：按口播稿段落一段一镜生成分镜，写完停 await_content_review。"""
        project_id, run_id = self._ids(state)
        generation = self._generation(state, "storyboard")
        task_id = task_id_for("storyboard", run_id, generation)
        raw_script = state.get("script_artifact_id")
        if not raw_script:
            raise ValueError("缺少 script_artifact_id")

        with self.session_factory() as session, session.begin():
            project, run = self._load_context(session, project_id, run_id)
            existing = get_artifact_by_task_id(session, project_id, task_id)
            if existing is not None:
                return {"storyboard_artifact_id": str(existing.id)}
            voiceover = get_artifact(session, uuid.UUID(str(raw_script)))
            if (
                voiceover is None
                or voiceover.project_id != project_id
                or voiceover.artifact_type != ArtifactType.SCRIPT
            ):
                raise ValueError("口播稿不存在或不属于项目")
            voiceover_content = dict(voiceover.content_json or {})
            source_prompt = project.source_prompt or ""
            set_run_stage(session, run, "storyboard", WorkflowRunStatus.RUNNING)
            run.last_error = None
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
            revision_note=state.get("revision_note"),
        )

        with self.session_factory() as session, session.begin():
            project, run = self._load_context(session, project_id, run_id)
            existing = get_artifact_by_task_id(session, project_id, task_id)
            if existing is not None:
                return {"storyboard_artifact_id": str(existing.id)}
            _supersede_type(session, project_id, ArtifactType.STORYBOARD)
            artifact = create_artifact(
                session,
                project_id=project_id,
                artifact_type=ArtifactType.STORYBOARD,
                title="分镜设计",
                content_json=storyboard,
                schema_version=str(storyboard.get("schema_version") or "1"),
                status=ArtifactStatus.PENDING_REVIEW,
                created_by_task_id=task_id,
            )
            session.flush()
            artifact_id = str(artifact.id)
            chain_ids = [artifact_id]
            for key in ("research_artifact_id", "script_artifact_id"):
                raw = state.get(key)
                if raw:
                    chain_ids.append(str(raw))
            mark_content_chain_pending_review(session, project_id, [
                uuid.UUID(item) for item in chain_ids
            ])
            set_run_stage(
                session, run, "await_content_review", WorkflowRunStatus.AWAITING_REVIEW
            )
            append_event(
                session,
                project_id=project_id,
                workflow_run_id=run_id,
                event_type="storyboard_created",
                payload_json={
                    "artifact_id": artifact_id,
                    "voiceover_artifact_id": raw_script,
                    "shot_count": len(storyboard.get("shots") or []),
                    "generation": generation,
                },
            )
            append_event(
                session,
                project_id=project_id,
                workflow_run_id=run_id,
                event_type="content_ready",
                payload_json={"storyboard_artifact_id": artifact_id},
            )
            return {"storyboard_artifact_id": artifact_id}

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
                    "materialize_all_shots",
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
                append_event(
                    session,
                    project_id=project_id,
                    workflow_run_id=run_id,
                    event_type="content_approved",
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
                # 重做内容时清掉已物化的镜头，避免旧镜残留让运行被误判为镜头审。
                for old_shot in session.scalars(
                    select(Shot).where(Shot.project_id == project_id)
                ):
                    session.delete(old_shot)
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
            return Command(goto="materialize_all_shots")

        redo_from = decision["redo_from"]
        generations = dict(state.get("content_generations", {}))
        start_index = CONTENT_ROLES.index(redo_from)
        for role in CONTENT_ROLES[start_index:]:
            generations[role] = generations.get(role, 0) + 1
        update: dict = {
            "content_generations": generations,
            "revision_note": decision.get("comment"),
            "redo_from": redo_from,
            "skip_script_review": True,
        }
        return Command(goto=ROLE_TO_NODE[redo_from], update=update)

    def _media_provider(self):
        """同一图实例复用 Provider，避免 mock/real 的进程内任务状态在 submit 与 poll 之间丢失。"""
        cached = getattr(self, "_cached_media_provider", None)
        if cached is None:
            cached = get_media_provider()
            self._cached_media_provider = cached
        return cached

    def _audio_provider(self):
        """同一图实例复用语音 Provider，避免 submit 与 poll 之间丢失进程内任务。"""
        cached = getattr(self, "_cached_audio_provider", None)
        if cached is None:
            cached = get_audio_provider()
            self._cached_audio_provider = cached
        return cached

    @staticmethod
    def _media_generation(state: GraphState, kind: str) -> int:
        generations = state.get("media_generations") or {}
        return int(generations.get(kind, 0))

    def _job_output_path(
        self,
        project_id: uuid.UUID,
        job_id: uuid.UUID,
        kind: Literal["image", "video"],
    ) -> Path:
        suffix = ".png" if kind == "image" else ".mp4"
        return self.storage_root / str(project_id) / "shots" / f"{job_id}{suffix}"

    def _sync_run_status(
        self,
        session: Session,
        run: WorkflowRun,
        stage: str,
    ) -> None:
        """先锁运行行，再重算待审镜头，最后写阶段。

        并行镜头分支会各自提交。若先数镜头再写状态，后拿到锁的分支
        会把已经进入 awaiting_shot_review 的运行盖回 running。
        """
        session.flush()
        locked = session.get(
            WorkflowRun,
            run.id,
            with_for_update=True,
            populate_existing=True,
        )
        if locked is None:
            raise ValueError(f"工作流运行不存在：{run.id}")
        if locked.status in TERMINAL_RUN_STATUSES:
            return
        awaiting_count = session.scalar(
            select(func.count())
            .select_from(Shot)
            .where(
                Shot.project_id == locked.project_id,
                Shot.status == ShotStatus.AWAITING_REVIEW,
            )
        )
        if awaiting_count:
            set_run_stage(
                session,
                locked,
                "await_shot_review",
                WorkflowRunStatus.AWAITING_SHOT_REVIEW,
            )
            return
        # 只有锁内重算确认没有待审镜头，才允许从 awaiting_shot_review 退回 running。
        set_run_stage(session, locked, stage, WorkflowRunStatus.RUNNING)

    def _load_storyboard(
        self,
        session: Session,
        state: GraphState,
        project_id: uuid.UUID,
    ) -> Artifact:
        raw_id = state.get("storyboard_artifact_id")
        if not raw_id:
            raise ValueError("缺少 storyboard_artifact_id")
        artifact = get_artifact(session, uuid.UUID(raw_id))
        if (
            artifact is None
            or artifact.project_id != project_id
            or artifact.artifact_type != ArtifactType.STORYBOARD
        ):
            raise ValueError(f"分镜不存在或不属于项目：{raw_id}")
        return artifact

    @staticmethod
    def _shot_prompt_view(shot: Shot) -> dict:
        return {
            "shot_number": shot.shot_number,
            "duration_seconds": shot.duration_seconds,
            "visual_description": shot.visual_description,
            "dialogue_ref": shot.dialogue_ref,
        }

    def _storyboard_shot_for_video(
        self,
        session: Session,
        state: GraphState,
        project_id: uuid.UUID,
        shot: Shot,
    ) -> dict:
        """组装生视频提示词用的镜头字段。

        shots 表没有运镜、运动、台词列。这些字段存在分镜成果的 shots 里，
        这里按镜头序号取回来，避免物化镜头时丢掉。
        """
        view = self._shot_prompt_view(shot)
        storyboard: Artifact | None = None
        raw_id = state.get("storyboard_artifact_id")
        if raw_id:
            candidate = get_artifact(session, uuid.UUID(str(raw_id)))
            if (
                candidate is not None
                and candidate.project_id == project_id
                and candidate.artifact_type == ArtifactType.STORYBOARD
            ):
                storyboard = candidate
        if storyboard is None:
            storyboard = session.scalar(
                select(Artifact)
                .where(
                    Artifact.project_id == project_id,
                    Artifact.artifact_type == ArtifactType.STORYBOARD,
                    Artifact.status != ArtifactStatus.SUPERSEDED,
                )
                .order_by(Artifact.version_number.desc(), Artifact.created_at.desc())
                .limit(1)
            )
        if storyboard is None:
            return view
        shots = (storyboard.content_json or {}).get("shots")
        if not isinstance(shots, list):
            return view
        match: dict | None = None
        for offset, item in enumerate(shots, start=1):
            if not isinstance(item, dict):
                continue
            try:
                number = int(item.get("shot_number"))
            except (TypeError, ValueError):
                number = offset
            if number == shot.shot_number:
                match = item
                break
        if match is None:
            return view
        for key in ("camera_movement", "motion", "narration"):
            value = match.get(key)
            if value is not None and str(value).strip():
                view[key] = str(value).strip()
        if not view.get("narration"):
            text = self._voiceover_text_for_shot(session, project_id, shot, match)
            if text:
                view["narration"] = text
        if view.get("duration_seconds") is None and match.get("duration_seconds") is not None:
            view["duration_seconds"] = match.get("duration_seconds")
        if not view.get("visual_description") and match.get("visual_description"):
            view["visual_description"] = match.get("visual_description")
        return view

    @staticmethod
    def _voiceover_text_for_shot(
        session: Session,
        project_id: uuid.UUID,
        shot: Shot,
        storyboard_shot: dict,
    ) -> str | None:
        """分镜没写台词时，按 voiceover-N 或镜头序号从口播稿段落取旁白原文。"""
        ref = str(storyboard_shot.get("dialogue_ref") or shot.dialogue_ref or "")
        index: int | None = None
        if ref.startswith("voiceover-"):
            try:
                index = int(ref.split("-", 1)[1])
            except ValueError:
                index = None
        if index is None and storyboard_shot.get("voiceover_index") is not None:
            try:
                index = int(storyboard_shot.get("voiceover_index"))
            except (TypeError, ValueError):
                index = None
        if index is None:
            index = shot.shot_number
        rows = session.scalars(
            select(Artifact)
            .where(
                Artifact.project_id == project_id,
                Artifact.artifact_type == ArtifactType.SCRIPT,
                Artifact.status != ArtifactStatus.SUPERSEDED,
            )
            .order_by(Artifact.version_number.desc(), Artifact.created_at.desc())
        )
        for artifact in rows:
            content = artifact.content_json or {}
            if content.get("kind") != "voiceover" and artifact.title != "口播稿":
                continue
            segments = content.get("segments")
            if not isinstance(segments, list):
                continue
            for offset, segment in enumerate(segments, start=1):
                if not isinstance(segment, dict):
                    continue
                try:
                    segment_index = int(segment.get("index") or offset)
                except (TypeError, ValueError):
                    segment_index = offset
                if segment_index == index:
                    text = str(segment.get("text") or "").strip()
                    return text or None
        return None

    @staticmethod
    def _video_prompt_task_id(
        run_id: uuid.UUID,
        shot_number: int,
        generation: int,
    ) -> str:
        return f"{run_id}:shot{shot_number}:video_prompt:gen{generation}"

    def _has_event(
        self,
        session: Session,
        run_id: uuid.UUID,
        event_type: str,
    ) -> bool:
        session.flush()
        existing = session.scalar(
            select(WorkflowEvent.id)
            .where(
                WorkflowEvent.workflow_run_id == run_id,
                WorkflowEvent.event_type == event_type,
            )
            .limit(1)
        )
        return existing is not None

    @staticmethod
    def _shot_failure(reason: str) -> dict[str, str | bool]:
        return {"shot_failed": True, "shot_failure_reason": reason}

    @staticmethod
    def _audio_failure(reason: str) -> dict[str, str | bool]:
        return {"audio_failed": True, "audio_failure_reason": reason}

    def _speech_output_path(
        self,
        project_id: uuid.UUID,
        job_id: uuid.UUID,
    ) -> Path:
        return self.storage_root / str(project_id) / "audio" / f"{job_id}.wav"

    def _maybe_join_audio(
        self,
        session: Session,
        *,
        project_id: uuid.UUID,
        run_id: uuid.UUID,
        shot_ids: list[str],
    ) -> None:
        """声音分支可能在视觉 interrupt 卡住的同一超步里先结束。

        父图 join_audio 要等该超步全部任务结束才会跑；这里在持有 run
        行锁时按物化列表看库，全部到达终态再写汇合事件。
        """
        if self._has_event(session, run_id, "audio_ready") or self._has_event(
            session, run_id, "audio_partial_failed"
        ):
            return
        if not shot_ids:
            return
        statuses: list[str] = []
        for raw_id in shot_ids:
            shot = get_shot(session, uuid.UUID(raw_id))
            if shot is None or shot.project_id != project_id:
                return
            status = shot.audio_status
            statuses.append(
                status.value if isinstance(status, AudioStatus) else str(status)
            )
        pending = {AudioStatus.PENDING.value, AudioStatus.GENERATING.value}
        if pending.intersection(statuses):
            return
        unique = set(statuses)
        if AudioStatus.FAILED.value in unique:
            event_type = "audio_partial_failed"
        elif unique <= {AudioStatus.READY.value, AudioStatus.SKIPPED.value}:
            event_type = "audio_ready"
        else:
            return
        append_event(
            session,
            project_id=project_id,
            workflow_run_id=run_id,
            event_type=event_type,
            payload_json={"shot_ids": shot_ids},
        )

    def _load_dialogue_text(
        self,
        session: Session,
        state: GraphState,
        project_id: uuid.UUID,
        shot: Shot,
    ) -> str | None:
        raw_id = state.get("dialogue_artifact_id")
        if raw_id:
            artifact = get_artifact(session, uuid.UUID(raw_id))
            if (
                artifact is not None
                and artifact.project_id == project_id
                and artifact.artifact_type == ArtifactType.DIALOGUE
                and artifact.status != ArtifactStatus.SUPERSEDED
            ):
                text = resolve_shot_dialogue_text(
                    artifact.content_json,
                    dialogue_ref=shot.dialogue_ref,
                    shot_number=shot.shot_number,
                )
                if text:
                    return text
        # 统一内容链后没有 dialogue 成果：旁白直接取口播稿对应段落的原文。
        return self._voiceover_text_for_shot(session, project_id, shot, {})

    def _require_shot(
        self,
        session: Session,
        state: GraphState,
        project_id: uuid.UUID,
    ) -> Shot:
        raw_id = state.get("shot_id")
        if not raw_id:
            raise ValueError("缺少 shot_id")
        shot = get_shot(session, uuid.UUID(raw_id))
        if shot is None or shot.project_id != project_id:
            raise ValueError(f"镜头不存在或不属于项目：{raw_id}")
        return shot

    def _require_asset(
        self,
        session: Session,
        raw_id: str | None,
        project_id: uuid.UUID,
        media_type: MediaType,
    ) -> Asset:
        if not raw_id:
            raise ValueError(f"缺少 {media_type.value} 素材")
        asset = get_asset(session, uuid.UUID(raw_id))
        if (
            asset is None
            or asset.project_id != project_id
            or asset.media_type != media_type
        ):
            raise ValueError(f"素材不存在、不属于项目或类型不是 {media_type.value}")
        return asset

    def _first_frame_asset(
        self,
        session: Session,
        state: GraphState,
        project_id: uuid.UUID,
    ) -> Asset:
        """取本镜首帧图。state 里的 id 失效（如被删图）时回退到 reference_slots 当前值。

        删除坑位图会清空 reference_slots 与 Asset，但 checkpoint 里仍保留旧的
        first_frame_asset_id。这里以槽位现状为准，避免拿失效 id 报错。
        """
        raw_id = state.get("first_frame_asset_id")
        if raw_id:
            asset = get_asset(session, uuid.UUID(raw_id))
            if (
                asset is not None
                and asset.project_id == project_id
                and asset.media_type == MediaType.IMAGE
            ):
                return asset
        # 回退：读该镜首帧坑位当前绑定的资产
        shot = self._require_shot(session, state, project_id)
        slot = session.scalar(
            select(ReferenceSlot).where(
                ReferenceSlot.shot_id == shot.id,
                ReferenceSlot.slot_type == FIRST_FRAME_SLOT_TYPE,
            )
        )
        if slot is not None and slot.selected_asset_id is not None:
            asset = get_asset(session, slot.selected_asset_id)
            if (
                asset is not None
                and asset.project_id == project_id
                and asset.media_type == MediaType.IMAGE
            ):
                return asset
        raise ValueError("首帧图缺失：坑位没有可用图片，请先在参考图里上传或重新生成")

    def _asset_for_job(
        self,
        session: Session,
        project_id: uuid.UUID,
        job_id: uuid.UUID,
    ) -> Asset | None:
        session.flush()
        return session.scalar(
            select(Asset)
            .where(
                Asset.project_id == project_id,
                Asset.created_by_job_id == job_id,
            )
            .order_by(Asset.created_at, Asset.id)
            .limit(1)
        )

    @staticmethod
    def _image_prompt(storyboard_shot: dict, revision_note: str | None) -> str:
        visual = str(storyboard_shot.get("visual_description") or "").strip()
        if not visual:
            raise ValueError("分镜缺少画面描述，无法提交生图")
        if revision_note:
            return f"{visual}\n修改意见：{revision_note}"
        return visual

    def _require_job(
        self,
        job: GenerationJob | None,
        *,
        project_id: uuid.UUID,
        run_id: uuid.UUID,
        job_type: str,
    ) -> GenerationJob:
        if (
            job is None
            or job.project_id != project_id
            or job.workflow_run_id != run_id
        ):
            raise ValueError("媒体任务不存在或不属于当前运行")
        if job.job_type != job_type:
            raise ValueError(f"媒体任务类型应为 {job_type}，实际 {job.job_type}")
        return job

    def materialize_all_shots(self, state: GraphState) -> dict[str, list[str]]:
        """截断物化。只返回本次 shot_ids，fan-out 不得再扫项目下的全部镜头。"""
        project_id, run_id = self._ids(state)
        limit = get_settings().max_shots_per_project
        with self.session_factory() as session, session.begin():
            _, run = self._load_context(session, project_id, run_id)
            storyboard = self._load_storyboard(session, state, project_id)
            materialized = materialize_project_shots(
                session,
                project_id=project_id,
                content_json=storyboard.content_json,
                limit=limit,
            )
            if materialized.kept_count == 0:
                if run.status not in TERMINAL_RUN_STATUSES:
                    mark_run_failed(
                        session,
                        run,
                        ValueError("分镜没有可物化的镜头"),
                        operation="materialize_all_shots",
                    )
                return {"shot_ids": []}

            shot_ids: list[str] = []
            for number, shot_id in enumerate(materialized.shot_ids, start=1):
                shot = get_shot(session, shot_id)
                if shot is None or shot.project_id != project_id:
                    raise ValueError(f"物化镜头不存在或不属于项目：{shot_id}")
                if shot.shot_number != number:
                    raise ValueError(
                        f"物化镜头序号应为 {number}，实际 {shot.shot_number}"
                    )
                shot_ids.append(str(shot.id))

            if not self._has_event(session, run_id, "shots_materialized"):
                if materialized.truncated:
                    append_event(
                        session,
                        project_id=project_id,
                        workflow_run_id=run_id,
                        event_type="shots_truncated",
                        payload_json={
                            "original_count": materialized.original_count,
                            "kept_count": materialized.kept_count,
                        },
                    )
                append_event(
                    session,
                    project_id=project_id,
                    workflow_run_id=run_id,
                    event_type="shots_materialized",
                    payload_json={
                        "shot_ids": shot_ids,
                        "kept_count": materialized.kept_count,
                    },
                )
            self._sync_run_status(session, run, "materialize_all_shots")
            return {"shot_ids": shot_ids}

    def ensure_first_frame_slot(self, state: GraphState) -> dict[str, str]:
        project_id, run_id = self._ids(state)
        with self.session_factory() as session, session.begin():
            _, run = self._load_context(session, project_id, run_id)
            shot = self._require_shot(session, state, project_id)
            if shot.status == ShotStatus.PENDING:
                mark_shot_status(session, shot, ShotStatus.GENERATING)
            self._sync_run_status(session, run, "ensure_first_frame_slot")
            slot, _created = get_or_create_first_frame_slot(
                session,
                project_id=project_id,
                shot_id=shot.id,
            )
            if slot.status == ReferenceSlotStatus.MISSING:
                slot.status = ReferenceSlotStatus.GENERATING
            return {"first_frame_slot_id": str(slot.id)}

    def _submit_media_job(
        self,
        state: GraphState,
        *,
        kind: Literal["image", "video"],
        generation_key: str,
        prompt: str,
        first_frame_uri: str | None = None,
    ) -> dict[str, str | bool]:
        project_id, run_id = self._ids(state)
        generation = self._media_generation(state, generation_key)
        stage = "submit_image_job" if kind == "image" else "submit_video_job"
        state_key = "image_job_id" if kind == "image" else "video_job_id"
        shot_duration_seconds: float | None = None

        with self.session_factory() as session, session.begin():
            _, run = self._load_context(session, project_id, run_id)
            shot = self._require_shot(session, state, project_id)
            shot_duration_seconds = shot.duration_seconds
            idempotency_key = media_job_idempotency_key(
                run_id, shot.shot_number, kind, generation
            )
            if run.status not in TERMINAL_RUN_STATUSES:
                self._sync_run_status(session, run, stage)
            job, created = get_or_create_generation_job(
                session,
                project_id=project_id,
                workflow_run_id=run_id,
                job_type=kind,
                idempotency_key=idempotency_key,
                provider=get_settings().media_mode,
            )
            if not job.request_summary:
                job.request_summary = prompt
            if (
                job.status != GenerationJobStatus.SUCCEEDED
                and shot.status != ShotStatus.APPROVED
            ):
                mark_shot_status(session, shot, ShotStatus.GENERATING)
            if kind == "image" and job.status != GenerationJobStatus.SUCCEEDED:
                slot_id = state.get("first_frame_slot_id")
                if not slot_id:
                    raise ValueError("缺少 first_frame_slot_id")
                slot = session.get(ReferenceSlot, uuid.UUID(slot_id))
                if (
                    slot is None
                    or slot.project_id != project_id
                    or slot.shot_id != shot.id
                ):
                    raise ValueError("首帧槽不存在或不属于当前镜头")
                slot.status = ReferenceSlotStatus.GENERATING
            job_id = job.id
            provider_task_id = job.provider_task_id
            job_status = job.status
            submit_prompt = job.request_summary or prompt
            append_event(
                session,
                project_id=project_id,
                workflow_run_id=run_id,
                event_type=(
                    f"{kind}_job_submitted" if created else f"{kind}_job_reused"
                ),
                payload_json={
                    "job_id": str(job_id),
                    "generation": generation,
                },
            )

        if job_status == GenerationJobStatus.FAILED:
            return self._shot_failure(f"{kind} 任务已失败：{job_id}")
        if job_status != GenerationJobStatus.SUCCEEDED and not provider_task_id:
            output_path = self._job_output_path(project_id, job_id, kind)
            provider = self._media_provider()
            try:
                with get_media_concurrency_gate():
                    if kind == "image":
                        task_id = provider.submit_image(
                            prompt=submit_prompt,
                            output_path=output_path,
                        )
                    else:
                        if not first_frame_uri:
                            raise ValueError("提交视频缺少首帧地址")
                        task_id = provider.submit_video(
                            prompt=submit_prompt,
                            first_frame_uri=first_frame_uri,
                            output_path=output_path,
                            duration_seconds=shot_duration_seconds,
                        )
            except Exception as exc:
                reason = str(exc) or exc.__class__.__name__
                with self.session_factory() as session, session.begin():
                    stored = session.get(GenerationJob, job_id)
                    if stored is not None and stored.status != GenerationJobStatus.SUCCEEDED:
                        stored.status = GenerationJobStatus.FAILED
                        stored.error_message = reason
                return self._shot_failure(reason)
            with self.session_factory() as session, session.begin():
                stored = session.get(GenerationJob, job_id)
                if stored is None:
                    raise ValueError(f"媒体任务不存在：{job_id}")
                if stored.provider_task_id is None:
                    stored.provider_task_id = task_id
        return {state_key: str(job_id), "shot_failed": False}

    def submit_image_job(self, state: GraphState) -> dict[str, str | bool]:
        project_id, _run_id = self._ids(state)
        with self.session_factory() as session, session.begin():
            shot = self._require_shot(session, state, project_id)
            # 单镜重试（如视频生成失败后重试）不重生首帧：槽位已有图就直接复用，
            # 避免重复扣费。驳回重做首帧时 state 不会带 retry 标记。
            if state.get("reuse_first_frame") and not state.get("shot_revision_note"):
                slot = session.scalar(
                    select(ReferenceSlot).where(
                        ReferenceSlot.shot_id == shot.id,
                        ReferenceSlot.slot_type == FIRST_FRAME_SLOT_TYPE,
                    )
                )
                if (
                    slot is not None
                    and slot.selected_asset_id is not None
                    and slot.status == ReferenceSlotStatus.READY
                ):
                    return {"first_frame_asset_id": str(slot.selected_asset_id)}
            prompt = self._image_prompt(
                self._shot_prompt_view(shot),
                state.get("shot_revision_note"),
            )
        return self._submit_media_job(
            state,
            kind="image",
            generation_key="first_frame",
            prompt=prompt,
        )

    def submit_video_job(self, state: GraphState) -> dict[str, str | bool]:
        project_id, _run_id = self._ids(state)
        with self.session_factory() as session, session.begin():
            raw_id = state.get("video_prompt_artifact_id")
            if not raw_id:
                raise ValueError("缺少 video_prompt_artifact_id")
            artifact = get_artifact(session, uuid.UUID(raw_id))
            if (
                artifact is None
                or artifact.project_id != project_id
                or artifact.artifact_type != ArtifactType.VIDEO_PROMPT
            ):
                raise ValueError(f"视频提示词不存在或不属于项目：{raw_id}")
            prompt = str(artifact.content_json.get("prompt") or "").strip()
            if not prompt:
                raise ValueError("视频提示词为空")
            asset = self._first_frame_asset(session, state, project_id)
            first_frame_uri = asset.storage_uri
        return self._submit_media_job(
            state,
            kind="video",
            generation_key="video",
            prompt=prompt,
            first_frame_uri=first_frame_uri,
        )

    def _await_media_job(
        self,
        state: GraphState,
        *,
        kind: Literal["image", "video"],
    ) -> dict[str, str | bool]:
        project_id, run_id = self._ids(state)
        state_key = "image_job_id" if kind == "image" else "video_job_id"
        asset_key = (
            "first_frame_asset_id" if kind == "image" else "video_asset_id"
        )
        raw_job_id = state.get(state_key)
        if not raw_job_id:
            # 单镜重试复用已有首帧图时不提交任务，直接沿用已绑定的资产。
            if kind == "image" and state.get(asset_key):
                return {}
            raise ValueError(f"缺少 {state_key}")
        job_id = uuid.UUID(raw_job_id)
        stage = "await_image_job" if kind == "image" else "await_video_job"
        media_type = MediaType.IMAGE if kind == "image" else MediaType.VIDEO
        mime_type = "image/png" if kind == "image" else "video/mp4"

        with self.session_factory() as session, session.begin():
            _, run = self._load_context(session, project_id, run_id)
            job = self._require_job(
                session.get(GenerationJob, job_id),
                project_id=project_id,
                run_id=run_id,
                job_type=kind,
            )
            if job.status == GenerationJobStatus.SUCCEEDED:
                asset = self._ensure_asset_for_succeeded_job(
                    session,
                    state,
                    project_id,
                    job,
                    media_type=media_type,
                    mime_type=mime_type,
                )
                if kind == "video":
                    self._mark_ready_for_shot_review(
                        session, state, project_id, run
                    )
                else:
                    self._sync_run_status(session, run, stage)
                return {asset_key: str(asset.id), "shot_failed": False}
            if job.status == GenerationJobStatus.FAILED:
                return self._shot_failure(f"{kind} 任务已失败：{job_id}")
            provider_task_id = job.provider_task_id

        if not provider_task_id:
            return self._shot_failure(f"{kind} 任务尚未提交：{job_id}")

        poll_status = self._media_provider().poll(provider_task_id=provider_task_id)
        if poll_status == "failed":
            with self.session_factory() as session, session.begin():
                self._load_context(session, project_id, run_id)
                job = self._require_job(
                    session.get(GenerationJob, job_id),
                    project_id=project_id,
                    run_id=run_id,
                    job_type=kind,
                )
                job.status = GenerationJobStatus.FAILED
                job.error_message = "媒体服务返回失败"
            return self._shot_failure(f"{kind} 生成失败：{job_id}")
        if poll_status != "succeeded":
            return self._shot_failure(f"{kind} 任务未完成：{poll_status}")

        result_uri = str(self._job_output_path(project_id, job_id, kind))
        with self.session_factory() as session, session.begin():
            _, run = self._load_context(session, project_id, run_id)
            job = self._require_job(
                session.get(GenerationJob, job_id),
                project_id=project_id,
                run_id=run_id,
                job_type=kind,
            )
            if job.status != GenerationJobStatus.SUCCEEDED:
                mark_job_succeeded(session, job, result_uri)
                if kind == "image":
                    self._sync_run_status(session, run, stage)
            asset = self._ensure_asset_for_succeeded_job(
                session,
                state,
                project_id,
                job,
                media_type=media_type,
                mime_type=mime_type,
            )
            if kind == "video":
                self._mark_ready_for_shot_review(
                    session, state, project_id, run
                )
            return {asset_key: str(asset.id), "shot_failed": False}

    def _ensure_asset_for_succeeded_job(
        self,
        session: Session,
        state: GraphState,
        project_id: uuid.UUID,
        job: GenerationJob,
        *,
        media_type: MediaType,
        mime_type: str,
    ) -> Asset:
        asset = self._asset_for_job(session, project_id, job.id)
        if asset is not None:
            return asset
        if not job.result_uri:
            raise ValueError(f"已成功的媒体任务缺少结果地址：{job.id}")
        duration = None
        if media_type == MediaType.VIDEO:
            shot = self._require_shot(session, state, project_id)
            duration = shot.duration_seconds
        asset = create_asset(
            session,
            project_id=project_id,
            media_type=media_type,
            storage_uri=job.result_uri,
            mime_type=mime_type,
            duration_seconds=duration,
            created_by_job_id=job.id,
        )
        session.flush()
        return asset

    def _mark_ready_for_shot_review(
        self,
        session: Session,
        state: GraphState,
        project_id: uuid.UUID,
        run: WorkflowRun,
    ) -> None:
        if run.status in TERMINAL_RUN_STATUSES:
            return
        shot = self._require_shot(session, state, project_id)
        if shot.status != ShotStatus.APPROVED:
            mark_shot_status(session, shot, ShotStatus.AWAITING_REVIEW)
        self._sync_run_status(session, run, "await_shot_review")

    def await_image_job(self, state: GraphState) -> dict[str, str]:
        return self._await_media_job(state, kind="image")

    def bind_first_frame_asset(self, state: GraphState) -> dict:
        project_id, run_id = self._ids(state)
        with self.session_factory() as session, session.begin():
            _, run = self._load_context(session, project_id, run_id)
            self._sync_run_status(session, run, "bind_first_frame_asset")
            slot_raw = state.get("first_frame_slot_id")
            if not slot_raw:
                raise ValueError("缺少 first_frame_slot_id")
            slot = session.get(ReferenceSlot, uuid.UUID(slot_raw))
            shot = self._require_shot(session, state, project_id)
            # 这里绑定的是本流程刚生成的图，必须取 state 的新 id，不走槽位回退。
            asset = self._require_asset(
                session,
                state.get("first_frame_asset_id"),
                project_id,
                MediaType.IMAGE,
            )
            if (
                slot is None
                or slot.project_id != project_id
                or slot.shot_id != shot.id
            ):
                raise ValueError("首帧槽不存在或不属于当前镜头")
            bind_slot_asset(session, slot, asset.id)
        return {}

    def build_video_prompt(self, state: GraphState) -> dict[str, str]:
        project_id, run_id = self._ids(state)
        generation = self._media_generation(state, "video")
        with self.session_factory() as session, session.begin():
            _, run = self._load_context(session, project_id, run_id)
            shot = self._require_shot(session, state, project_id)
            task_id = self._video_prompt_task_id(
                run_id, shot.shot_number, generation
            )
            self._sync_run_status(session, run, "build_video_prompt")
            existing = get_artifact_by_task_id(session, project_id, task_id)
            if existing is not None:
                if existing.artifact_type != ArtifactType.VIDEO_PROMPT:
                    raise ValueError(f"幂等任务 {task_id} 对应了错误的 Artifact 类型")
                return {"video_prompt_artifact_id": str(existing.id)}

            asset = self._first_frame_asset(session, state, project_id)
            storyboard_shot = self._storyboard_shot_for_video(
                session, state, project_id, shot
            )
            content = render_video_prompt(
                shot={
                    "shot_number": shot.shot_number,
                    "duration_seconds": shot.duration_seconds,
                    "visual_description": shot.visual_description,
                    "dialogue_ref": shot.dialogue_ref,
                },
                first_frame_uri=asset.storage_uri,
                storyboard_shot=storyboard_shot,
                revision_note=state.get("shot_revision_note"),
            )
            artifact = create_artifact(
                session,
                project_id=project_id,
                artifact_type=ArtifactType.VIDEO_PROMPT,
                title="视频提示词",
                content_json=content,
                schema_version=str(content["schema_version"]),
                status=ArtifactStatus.DRAFT,
                created_by_task_id=task_id,
            )
            session.flush()
            append_event(
                session,
                project_id=project_id,
                workflow_run_id=run_id,
                event_type="video_prompt_created",
                payload_json={
                    "artifact_id": str(artifact.id),
                    "generation": generation,
                },
            )
            return {"video_prompt_artifact_id": str(artifact.id)}

    def await_video_job(self, state: GraphState) -> dict[str, str]:
        return self._await_media_job(state, kind="video")

    def video_trigger(self, state: GraphState) -> ShotReviewCommand:
        """生视频闸门。VIDEO_TRIGGER=auto 直接放行；manual 停在这里，
        等用户点「生成镜头」调 trigger-video 才提交（派欧云按次扣费）。"""
        if not state.get("shot_id"):
            raise ValueError("缺少 shot_id")
        project_id, run_id = self._ids(state)
        if get_settings().video_trigger == "auto":
            return Command(goto="submit_video_job")

        decision = interrupt(
            {
                "kind": "video_trigger",
                "shot_id": state["shot_id"],
            }
        )
        if not isinstance(decision, dict) or decision.get("decision") != "generate":
            raise ValueError("视频触发恢复载荷必须是 {decision: generate}")

        with self.session_factory() as session, session.begin():
            _, run = self._load_context(session, project_id, run_id)
            shot = self._require_shot(session, state, project_id)
            self._sync_run_status(session, run, "submit_video_job")
            append_event(
                session,
                project_id=project_id,
                workflow_run_id=run_id,
                event_type="video_triggered",
                payload_json={"shot_id": state["shot_id"]},
            )
        return Command(goto="submit_video_job")

    def await_shot_review(self, state: GraphState) -> ShotReviewCommand:
        # 只负责 interrupt 与分流。待审状态在 await_video_job 里写入，避免重放时重复提交媒体。
        if not state.get("shot_id"):
            raise ValueError("缺少 shot_id")
        decision = interrupt(
            {
                "kind": "shot_review",
                "shot_id": state["shot_id"],
                "video_asset_id": state.get("video_asset_id"),
            }
        )
        if not isinstance(decision, dict):
            raise ValueError("镜头审核恢复载荷必须是对象")
        decision_type = decision.get("decision")
        if decision_type not in {"approve", "reject"}:
            raise ValueError("镜头审核 decision 必须是 approve 或 reject")
        redo_from = decision.get("redo_from")
        if decision_type == "reject" and redo_from not in {"first_frame", "video"}:
            raise ValueError("reject 时 redo_from 必须是 first_frame 或 video")

        if decision_type == "approve":
            return Command(goto="shot_branch_done")

        project_id, run_id = self._ids(state)
        with self.session_factory() as session, session.begin():
            _, run = self._load_context(session, project_id, run_id)
            shot = self._require_shot(session, state, project_id)
            if shot.status != ShotStatus.APPROVED:
                mark_shot_status(session, shot, ShotStatus.REJECTED)
            stage = (
                "submit_image_job"
                if redo_from == "first_frame"
                else "build_video_prompt"
            )
            self._sync_run_status(session, run, stage)
            append_event(
                session,
                project_id=project_id,
                workflow_run_id=run_id,
                event_type="shot_rejected",
                payload_json={
                    "shot_id": state["shot_id"],
                    "redo_from": redo_from,
                    "comment": decision.get("comment"),
                },
            )

        generations = dict(state.get("media_generations") or {})
        comment = decision.get("comment")
        if redo_from == "first_frame":
            generations["first_frame"] = generations.get("first_frame", 0) + 1
            generations["video"] = generations.get("video", 0) + 1
            return Command(
                goto="submit_image_job",
                update={
                    "media_generations": generations,
                    "shot_revision_note": comment,
                    "shot_failed": False,
                },
            )
        generations["video"] = generations.get("video", 0) + 1
        return Command(
            goto="build_video_prompt",
            update={
                "media_generations": generations,
                "shot_revision_note": comment,
                "shot_failed": False,
            },
        )

    def shot_branch_done(self, state: GraphState) -> dict[str, list[dict[str, str]]]:
        project_id, run_id = self._ids(state)
        with self.session_factory() as session, session.begin():
            self._load_context(session, project_id, run_id)
            asset = self._require_asset(
                session,
                state.get("video_asset_id"),
                project_id,
                MediaType.VIDEO,
            )
            shot = self._require_shot(session, state, project_id)
            mark_shot_status(
                session,
                shot,
                ShotStatus.APPROVED,
                approved_video_asset_id=asset.id,
            )
            append_event(
                session,
                project_id=project_id,
                workflow_run_id=run_id,
                event_type="shot_approved",
                payload_json={
                    "shot_id": str(shot.id),
                    "video_asset_id": str(asset.id),
                },
            )
            shot_id = str(shot.id)
        return {"shot_results": [{"shot_id": shot_id, "status": "approved"}]}

    def fail_shot_branch(self, state: GraphState) -> dict[str, list[dict[str, str]]]:
        project_id, run_id = self._ids(state)
        reason = state.get("shot_failure_reason") or "镜头媒体失败"
        with self.session_factory() as session, session.begin():
            _, run = self._load_context(session, project_id, run_id)
            shot = self._require_shot(session, state, project_id)
            if shot.status != ShotStatus.APPROVED:
                mark_shot_status(session, shot, ShotStatus.FAILED)
            append_event(
                session,
                project_id=project_id,
                workflow_run_id=run_id,
                event_type="shot_failed",
                payload_json={"shot_id": str(shot.id), "reason": reason},
            )
            self._sync_run_status(session, run, "fail_shot_branch")
            shot_id = str(shot.id)
        return {"shot_results": [{"shot_id": shot_id, "status": "failed"}]}

    def resolve_dialogue_text(self, state: GraphState) -> dict[str, str | bool]:
        """无对白则 skipped 并结束 TTS；有文本则写入 dialogue_text。不改 Shot.status。"""
        project_id, run_id = self._ids(state)
        with self.session_factory() as session, session.begin():
            self._load_context(session, project_id, run_id)
            shot = self._require_shot(session, state, project_id)
            text = self._load_dialogue_text(session, state, project_id, shot)
            if not text:
                mark_shot_audio(session, shot, AudioStatus.SKIPPED)
                append_event(
                    session,
                    project_id=project_id,
                    workflow_run_id=run_id,
                    event_type="audio_skipped",
                    payload_json={"shot_id": str(shot.id)},
                )
                return {"dialogue_text": "", "audio_failed": False}
            mark_shot_audio(session, shot, AudioStatus.GENERATING)
            return {
                "dialogue_text": text,
                "audio_failed": False,
            }

    def submit_speech_job(self, state: GraphState) -> dict[str, str | bool]:
        project_id, run_id = self._ids(state)
        generation = int(state.get("audio_generation") or 0)
        text = (state.get("dialogue_text") or "").strip()
        if not text:
            return self._audio_failure("缺少对白文本")

        with self.session_factory() as session, session.begin():
            self._load_context(session, project_id, run_id)
            shot = self._require_shot(session, state, project_id)
            idempotency_key = speech_job_idempotency_key(
                run_id, shot.shot_number, generation
            )
            job, created = get_or_create_generation_job(
                session,
                project_id=project_id,
                workflow_run_id=run_id,
                job_type="speech",
                idempotency_key=idempotency_key,
                provider=get_settings().audio_mode,
            )
            if not job.request_summary:
                job.request_summary = text
            if job.status != GenerationJobStatus.SUCCEEDED:
                mark_shot_audio(session, shot, AudioStatus.GENERATING)
            job_id = job.id
            provider_task_id = job.provider_task_id
            job_status = job.status
            submit_text = job.request_summary or text
            append_event(
                session,
                project_id=project_id,
                workflow_run_id=run_id,
                event_type=(
                    "speech_job_submitted" if created else "speech_job_reused"
                ),
                payload_json={
                    "job_id": str(job_id),
                    "generation": generation,
                },
            )

        if job_status == GenerationJobStatus.FAILED:
            return self._audio_failure(f"speech 任务已失败：{job_id}")
        if job_status != GenerationJobStatus.SUCCEEDED and not provider_task_id:
            output_path = self._speech_output_path(project_id, job_id)
            provider = self._audio_provider()
            try:
                with get_audio_concurrency_gate():
                    task_id = provider.submit_speech(
                        text=submit_text,
                        output_path=output_path,
                    )
            except Exception as exc:
                reason = str(exc) or exc.__class__.__name__
                with self.session_factory() as session, session.begin():
                    stored = session.get(GenerationJob, job_id)
                    if (
                        stored is not None
                        and stored.status != GenerationJobStatus.SUCCEEDED
                    ):
                        stored.status = GenerationJobStatus.FAILED
                        stored.error_message = reason
                return self._audio_failure(reason)
            with self.session_factory() as session, session.begin():
                stored = session.get(GenerationJob, job_id)
                if stored is None:
                    raise ValueError(f"语音任务不存在：{job_id}")
                if stored.provider_task_id is None:
                    stored.provider_task_id = task_id
        return {"speech_job_id": str(job_id), "audio_failed": False}

    def await_speech_job(self, state: GraphState) -> dict[str, str | bool]:
        project_id, run_id = self._ids(state)
        raw_job_id = state.get("speech_job_id")
        if not raw_job_id:
            return self._audio_failure("缺少 speech_job_id")
        job_id = uuid.UUID(raw_job_id)

        with self.session_factory() as session, session.begin():
            self._load_context(session, project_id, run_id)
            job = self._require_job(
                session.get(GenerationJob, job_id),
                project_id=project_id,
                run_id=run_id,
                job_type="speech",
            )
            if job.status == GenerationJobStatus.SUCCEEDED:
                asset = self._ensure_asset_for_succeeded_job(
                    session,
                    state,
                    project_id,
                    job,
                    media_type=MediaType.AUDIO,
                    mime_type="audio/wav",
                )
                shot = self._require_shot(session, state, project_id)
                mark_shot_audio(
                    session,
                    shot,
                    AudioStatus.READY,
                    audio_asset_id=asset.id,
                )
                return {"audio_asset_id": str(asset.id), "audio_failed": False}
            if job.status == GenerationJobStatus.FAILED:
                return self._audio_failure(f"speech 任务已失败：{job_id}")
            provider_task_id = job.provider_task_id

        if not provider_task_id:
            return self._audio_failure(f"speech 任务尚未提交：{job_id}")

        poll_status = self._audio_provider().poll(
            provider_task_id=provider_task_id
        )
        if poll_status == "failed":
            with self.session_factory() as session, session.begin():
                self._load_context(session, project_id, run_id)
                job = self._require_job(
                    session.get(GenerationJob, job_id),
                    project_id=project_id,
                    run_id=run_id,
                    job_type="speech",
                )
                job.status = GenerationJobStatus.FAILED
                job.error_message = "语音服务返回失败"
            return self._audio_failure(f"speech 生成失败：{job_id}")
        if poll_status != "succeeded":
            return self._audio_failure(f"speech 任务未完成：{poll_status}")

        result_uri = str(self._speech_output_path(project_id, job_id))
        with self.session_factory() as session, session.begin():
            self._load_context(session, project_id, run_id)
            job = self._require_job(
                session.get(GenerationJob, job_id),
                project_id=project_id,
                run_id=run_id,
                job_type="speech",
            )
            if job.status != GenerationJobStatus.SUCCEEDED:
                mark_job_succeeded(session, job, result_uri)
            asset = self._ensure_asset_for_succeeded_job(
                session,
                state,
                project_id,
                job,
                media_type=MediaType.AUDIO,
                mime_type="audio/wav",
            )
            shot = self._require_shot(session, state, project_id)
            mark_shot_audio(
                session,
                shot,
                AudioStatus.READY,
                audio_asset_id=asset.id,
            )
            return {"audio_asset_id": str(asset.id), "audio_failed": False}

    def fail_audio_branch(
        self, state: GraphState
    ) -> dict[str, list[dict[str, str]]]:
        project_id, run_id = self._ids(state)
        reason = state.get("audio_failure_reason") or "镜头语音失败"
        with self.session_factory() as session, session.begin():
            self._load_context(session, project_id, run_id)
            shot = self._require_shot(session, state, project_id)
            mark_shot_audio(session, shot, AudioStatus.FAILED)
            append_event(
                session,
                project_id=project_id,
                workflow_run_id=run_id,
                event_type="audio_failed",
                payload_json={"shot_id": str(shot.id), "reason": reason},
            )
            self._maybe_join_audio(
                session,
                project_id=project_id,
                run_id=run_id,
                shot_ids=[str(item) for item in (state.get("shot_ids") or [])],
            )
            shot_id = str(shot.id)
        return {"audio_results": [{"shot_id": shot_id, "status": "failed"}]}

    def audio_branch_done(
        self, state: GraphState
    ) -> dict[str, list[dict[str, str]]]:
        project_id, run_id = self._ids(state)
        with self.session_factory() as session, session.begin():
            self._load_context(session, project_id, run_id)
            shot = self._require_shot(session, state, project_id)
            status = (
                "skipped"
                if shot.audio_status == AudioStatus.SKIPPED
                else "ready"
            )
            self._maybe_join_audio(
                session,
                project_id=project_id,
                run_id=run_id,
                shot_ids=[str(item) for item in (state.get("shot_ids") or [])],
            )
            shot_id = str(shot.id)
        return {"audio_results": [{"shot_id": shot_id, "status": status}]}

    def join_shots(self, state: GraphState) -> dict:
        project_id, run_id = self._ids(state)
        results = list(state.get("shot_results") or [])
        shot_ids = [str(item) for item in (state.get("shot_ids") or [])]
        by_id: dict[str, str] = {}
        for item in results:
            by_id[str(item["shot_id"])] = str(item["status"])
        with self.session_factory() as session, session.begin():
            _, run = self._load_context(session, project_id, run_id)
            if run.status in (
                WorkflowRunStatus.SHOTS_APPROVED,
                WorkflowRunStatus.PARTIAL_FAILED,
                WorkflowRunStatus.COMPOSED,
            ):
                return {}
            db_shots: list[Shot] = []
            for raw_id in shot_ids:
                shot = get_shot(session, uuid.UUID(raw_id))
                if shot is None or shot.project_id != project_id:
                    mark_run_failed(
                        session,
                        run,
                        ValueError(f"汇合镜头不存在或不属于项目：{raw_id}"),
                        operation="join_shots",
                    )
                    return {}
                db_shots.append(shot)
            active = {
                ShotStatus.PENDING,
                ShotStatus.GENERATING,
                ShotStatus.AWAITING_REVIEW,
                ShotStatus.REJECTED,
            }
            # 单镜重试只汇合一支镜头，其余镜此时可能仍停在镜头审（awaiting_review）。
            # 这种情况下不要求全部镜头终结，也不改运行整体终态，只回报这一镜的结果。
            retry_shot_id = str(state.get("retry_shot_id") or "")
            if retry_shot_id:
                target = next(
                    (item for item in db_shots if str(item.id) == retry_shot_id),
                    None,
                )
                if target is None:
                    mark_run_failed(
                        session,
                        run,
                        ValueError(f"重试镜头不在本次物化列表：{retry_shot_id}"),
                        operation="join_shots",
                    )
                    return {}
                append_event(
                    session,
                    project_id=project_id,
                    workflow_run_id=run_id,
                    event_type="shot_retry_joined",
                    payload_json={
                        "shot_id": retry_shot_id,
                        "status": by_id.get(retry_shot_id),
                    },
                )
                return {}
            mismatched = set(by_id) != set(shot_ids) or any(
                shot.status in active for shot in db_shots
            )
            if mismatched or not shot_ids:
                mark_run_failed(
                    session,
                    run,
                    ValueError("镜头汇合结果与物化列表不一致"),
                    operation="join_shots",
                )
                return {}
            statuses = {by_id[str(shot.id)] for shot in db_shots}
            if statuses == {"approved"} and all(
                shot.status == ShotStatus.APPROVED for shot in db_shots
            ):
                terminal = WorkflowRunStatus.SHOTS_APPROVED
                stage = "shots_approved"
                event_type = "shots_approved"
            elif "failed" in statuses and statuses <= {"approved", "failed"}:
                terminal = WorkflowRunStatus.PARTIAL_FAILED
                stage = "partial_failed"
                event_type = "partial_failed"
            else:
                mark_run_failed(
                    session,
                    run,
                    ValueError(f"无法汇合的镜头状态：{sorted(statuses)}"),
                    operation="join_shots",
                )
                return {}
            set_run_stage(session, run, stage, terminal)
            append_event(
                session,
                project_id=project_id,
                workflow_run_id=run_id,
                event_type=event_type,
                payload_json={"shot_results": results},
            )
            if terminal == WorkflowRunStatus.SHOTS_APPROVED:
                compose_if_ready(
                    session,
                    project_id=project_id,
                    workflow_run_id=run_id,
                    shot_ids=[shot.id for shot in db_shots],
                    storage_root=self.storage_root,
                    require_ready=False,
                )
        return {}

    def join_audio(self, state: GraphState) -> dict:
        """只写声音汇合事件，不改 Run 视觉终态。"""
        project_id, run_id = self._ids(state)
        results = list(state.get("audio_results") or [])
        shot_ids = [str(item) for item in (state.get("shot_ids") or [])]
        by_id: dict[str, str] = {}
        for item in results:
            by_id[str(item["shot_id"])] = str(item["status"])
        with self.session_factory() as session, session.begin():
            self._load_context(session, project_id, run_id)
            if self._has_event(session, run_id, "audio_ready") or self._has_event(
                session, run_id, "audio_partial_failed"
            ):
                return {}
            if not shot_ids or set(by_id) != set(shot_ids):
                return {}
            statuses = set(by_id.values())
            if statuses <= {"ready", "skipped"}:
                event_type = "audio_ready"
            elif "failed" in statuses and statuses <= {
                "ready",
                "skipped",
                "failed",
            }:
                event_type = "audio_partial_failed"
            else:
                return {}
            append_event(
                session,
                project_id=project_id,
                workflow_run_id=run_id,
                event_type=event_type,
                payload_json={"audio_results": results},
            )
        return {}
