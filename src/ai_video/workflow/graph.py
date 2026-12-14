from collections.abc import Callable, Iterator
from contextlib import contextmanager
from pathlib import Path
from typing import Any

from langgraph.checkpoint.postgres import PostgresSaver
from langgraph.graph import END, START, StateGraph
from langgraph.graph.state import CompiledStateGraph
from langgraph.types import Send
from sqlalchemy.orm import Session

from ai_video.config import get_settings
from ai_video.db import SessionLocal
from ai_video.workflow.nodes import WorkflowNodes
from ai_video.workflow.state import AudioBranchOutput, GraphState, ShotBranchOutput


@contextmanager
def make_checkpointer(
    database_url: str | None = None,
) -> Iterator[PostgresSaver]:
    """创建并初始化同步 PostgreSQL checkpointer。"""
    url = database_url or get_settings().checkpoint_database_url
    with PostgresSaver.from_conn_string(url) as checkpointer:
        checkpointer.setup()
        yield checkpointer


def build_shot_branch_send(
    *,
    project_id: str,
    workflow_run_id: str,
    storyboard_artifact_id: str,
    shot_id: str,
    shot_number: int,
    media_generation: int = 0,
    reuse_first_frame: bool = False,
    reconnect_review: bool = False,
    video_asset_id: str | None = None,
) -> Send:
    """构造单镜媒体子图入口。

    retry 必须抬高 media_generation。从 gen0 重入会命中已经失败的幂等键，
    submit 看到 FAILED Job 会立刻再次失败。
    """
    return Send(
        "shot_branch",
        {
            "project_id": project_id,
            "workflow_run_id": workflow_run_id,
            "storyboard_artifact_id": storyboard_artifact_id,
            "shot_id": shot_id,
            "shot_number": shot_number,
            "media_generations": {
                "first_frame": media_generation,
                "video": media_generation,
            },
            # 重试视频时复用已就绪的首帧图，避免重复生图扣费。
            "reuse_first_frame": reuse_first_frame,
            # 抢救"视频已生成但中断丢失"的镜头：直接进审核，不跑媒体节点。
            "reconnect_review": reconnect_review,
            "video_asset_id": video_asset_id,
        },
    )


def build_audio_branch_send(
    *,
    project_id: str,
    workflow_run_id: str,
    dialogue_artifact_id: str,
    shot_id: str,
    shot_number: int,
    audio_generation: int = 0,
    shot_ids: list[str] | None = None,
) -> Send:
    """构造单镜声音子图入口。视觉 retry 不得走这条 Send。

    shot_ids 一并注入，便于子图在视觉 interrupt 仍卡住父图超步时
    按库内状态提前写 join 事件；output_schema 不会把它回写父图。
    """
    payload: dict[str, object] = {
        "project_id": project_id,
        "workflow_run_id": workflow_run_id,
        "dialogue_artifact_id": dialogue_artifact_id,
        "shot_id": shot_id,
        "shot_number": shot_number,
        "audio_generation": audio_generation,
    }
    if shot_ids is not None:
        payload["shot_ids"] = shot_ids
    return Send("audio_branch", payload)


def route_materialized_shots(state: GraphState) -> list[Send] | str:
    """每镜同时派发 shot_branch 与 audio_branch。空列表结束，不进入汇合。"""
    shot_ids = state.get("shot_ids") or []
    if not shot_ids:
        return END
    storyboard_artifact_id = state.get("storyboard_artifact_id", "")
    dialogue_artifact_id = state.get("dialogue_artifact_id", "")
    sends: list[Send] = []
    for number, shot_id in enumerate(shot_ids, start=1):
        sends.append(
            build_shot_branch_send(
                project_id=state["project_id"],
                workflow_run_id=state["workflow_run_id"],
                storyboard_artifact_id=storyboard_artifact_id,
                shot_id=shot_id,
                shot_number=number,
            )
        )
        sends.append(
            build_audio_branch_send(
                project_id=state["project_id"],
                workflow_run_id=state["workflow_run_id"],
                dialogue_artifact_id=dialogue_artifact_id,
                shot_id=shot_id,
                shot_number=number,
                shot_ids=list(shot_ids),
            )
        )
    return sends


def prepare_shot_retry(state: GraphState) -> dict:
    """失败镜重试的父图落点。节点本身不跑媒体。

    从 END 直接 ``Command(goto=Send("shot_branch"))`` 时，子图会在本轮
    ``after_tick`` 之前 interrupt，新 checkpoint 不会落盘，shot-reviews
    随后找不到 interrupt。先 ``update_state(as_node="prepare_shot_retry")``
    写下 fork，再 ``invoke(None)`` 执行条件边发出的 Send。
    """
    del state
    return {}


def route_shot_retry(state: GraphState) -> list[Send] | str:
    """只重派一支失败镜头。缺重试字段时结束，避免把全部镜头再跑一遍。"""
    shot_id = state.get("retry_shot_id")
    shot_number = state.get("retry_shot_number")
    if not shot_id or not shot_number:
        return END
    return [
        build_shot_branch_send(
            project_id=state["project_id"],
            workflow_run_id=state["workflow_run_id"],
            storyboard_artifact_id=state.get("storyboard_artifact_id", ""),
            shot_id=str(shot_id),
            shot_number=int(shot_number),
            media_generation=int(state.get("retry_media_generation") or 0),
            reuse_first_frame=True,
        )
    ]


def route_review_reconnect(state: GraphState) -> list[Send] | str:
    """把所有丢失审核中断的镜头一次性重新派到 await_shot_review。

    必须一次派完：update_state 会清掉父图全部待执行任务，
    分批派会互相覆盖，最后只剩一支。
    """
    entries = state.get("reconnect_shots") or []
    sends: list[Send] = []
    for item in entries:
        shot_id = item.get("shot_id")
        shot_number = item.get("shot_number")
        video_asset_id = item.get("video_asset_id")
        if not shot_id or not shot_number or not video_asset_id:
            continue
        sends.append(
            build_shot_branch_send(
                project_id=state["project_id"],
                workflow_run_id=state["workflow_run_id"],
                storyboard_artifact_id=state.get("storyboard_artifact_id", ""),
                shot_id=str(shot_id),
                shot_number=int(shot_number),
                media_generation=int(item.get("media_generation") or 0),
                reuse_first_frame=True,
                reconnect_review=True,
                video_asset_id=str(video_asset_id),
            )
        )
    return sends or END


def _route_unless_failed(success_node: str) -> Callable[[GraphState], str]:
    def route(state: GraphState) -> str:
        if state.get("shot_failed"):
            return "fail_shot_branch"
        return success_node

    route.__name__ = f"route_to_{success_node}"
    return route


def _route_after_resolve_dialogue(state: GraphState) -> str:
    if (state.get("dialogue_text") or "").strip():
        return "submit_speech_job"
    return "audio_branch_done"


def _route_unless_audio_failed(success_node: str) -> Callable[[GraphState], str]:
    def route(state: GraphState) -> str:
        if state.get("audio_failed"):
            return "fail_audio_branch"
        return success_node

    route.__name__ = f"route_audio_to_{success_node}"
    return route


def _build_shot_branch(nodes: WorkflowNodes) -> CompiledStateGraph:
    """单镜媒体子图。

    LangGraph 1.2 的父图通道是 LastValue：多条 Send 链同时写 shot_id / job id
    会 InvalidUpdate。并且静态边不会被 Command(goto) 取消，兄弟分支还停在
    interrupt 时，父图上的重跑 goto 会被丢掉。子图把局部状态隔离开，只把
    shot_results 交回父图。入口仍是 ensure_first_frame_slot。
    """
    builder = StateGraph(GraphState, output_schema=ShotBranchOutput)
    builder.add_node("ensure_first_frame_slot", nodes.ensure_first_frame_slot)
    builder.add_node("submit_image_job", nodes.submit_image_job)
    builder.add_node("await_image_job", nodes.await_image_job)
    builder.add_node("bind_first_frame_asset", nodes.bind_first_frame_asset)
    builder.add_node("build_video_prompt", nodes.build_video_prompt)
    builder.add_node("video_trigger", nodes.video_trigger)
    builder.add_node("submit_video_job", nodes.submit_video_job)
    builder.add_node("await_video_job", nodes.await_video_job)
    builder.add_node("await_shot_review", nodes.await_shot_review)
    builder.add_node("shot_branch_done", nodes.shot_branch_done)
    builder.add_node("fail_shot_branch", nodes.fail_shot_branch)

    def _shot_branch_entry(state: GraphState) -> str:
        # 抢救模式：视频已存在，只需重新停在镜头审核。
        if state.get("reconnect_review"):
            return "await_shot_review"
        return "ensure_first_frame_slot"

    builder.add_conditional_edges(
        START,
        _shot_branch_entry,
        ["ensure_first_frame_slot", "await_shot_review"],
    )
    builder.add_edge("ensure_first_frame_slot", "submit_image_job")
    builder.add_conditional_edges(
        "submit_image_job",
        _route_unless_failed("await_image_job"),
        ["await_image_job", "fail_shot_branch"],
    )
    builder.add_conditional_edges(
        "await_image_job",
        _route_unless_failed("bind_first_frame_asset"),
        ["bind_first_frame_asset", "fail_shot_branch"],
    )
    builder.add_edge("bind_first_frame_asset", "build_video_prompt")
    # 手动闸门：VIDEO_TRIGGER=manual 时停住，等 trigger-video 再提交生视频。
    builder.add_edge("build_video_prompt", "video_trigger")
    builder.add_conditional_edges(
        "submit_video_job",
        _route_unless_failed("await_video_job"),
        ["await_video_job", "fail_shot_branch"],
    )
    builder.add_conditional_edges(
        "await_video_job",
        _route_unless_failed("await_shot_review"),
        ["await_shot_review", "fail_shot_branch"],
    )
    builder.add_edge("shot_branch_done", END)
    builder.add_edge("fail_shot_branch", END)
    return builder.compile()


def compile_audio_branch(
    nodes: WorkflowNodes, checkpointer: Any = None
) -> CompiledStateGraph:
    """单镜声音子图。output_schema 只有 audio_results，避免污染视觉通道。

    作为父图节点时不传 checkpointer，沿用父图。audio-retry 独立 invoke
    时传入同一 PostgresSaver，并用单独 thread_id，避免碰到镜头 interrupt。
    """
    builder = StateGraph(GraphState, output_schema=AudioBranchOutput)
    builder.add_node("resolve_dialogue_text", nodes.resolve_dialogue_text)
    builder.add_node("submit_speech_job", nodes.submit_speech_job)
    builder.add_node("await_speech_job", nodes.await_speech_job)
    builder.add_node("fail_audio_branch", nodes.fail_audio_branch)
    builder.add_node("audio_branch_done", nodes.audio_branch_done)

    builder.add_edge(START, "resolve_dialogue_text")
    builder.add_conditional_edges(
        "resolve_dialogue_text",
        _route_after_resolve_dialogue,
        ["submit_speech_job", "audio_branch_done"],
    )
    builder.add_conditional_edges(
        "submit_speech_job",
        _route_unless_audio_failed("await_speech_job"),
        ["await_speech_job", "fail_audio_branch"],
    )
    builder.add_conditional_edges(
        "await_speech_job",
        _route_unless_audio_failed("audio_branch_done"),
        ["audio_branch_done", "fail_audio_branch"],
    )
    builder.add_edge("audio_branch_done", END)
    builder.add_edge("fail_audio_branch", END)
    if checkpointer is None:
        return builder.compile()
    return builder.compile(checkpointer=checkpointer)


def build_graph(
    checkpointer: Any,
    *,
    session_factory: Callable[[], Session] = SessionLocal,
    storage_root: str | Path | None = None,
) -> CompiledStateGraph:
    settings = get_settings()
    nodes = WorkflowNodes(
        session_factory=session_factory,
        storage_root=storage_root or settings.storage_root,
    )
    builder = StateGraph(GraphState)
    builder.add_node("create_or_load_context", nodes.create_or_load_context)
    builder.add_node("research", nodes.research)
    builder.add_node("await_research_review", nodes.await_research_review)
    builder.add_node("voiceover", nodes.voiceover)
    builder.add_node("await_script_review", nodes.await_script_review)
    builder.add_node("storyboard", nodes.storyboard)
    builder.add_node("await_content_review", nodes.await_content_review)
    builder.add_node("materialize_all_shots", nodes.materialize_all_shots)
    builder.add_node("shot_branch", _build_shot_branch(nodes))
    builder.add_node("audio_branch", compile_audio_branch(nodes))
    builder.add_node("prepare_shot_retry", prepare_shot_retry)
    builder.add_node("prepare_review_reconnect", prepare_shot_retry)
    builder.add_node("join_shots", nodes.join_shots)
    builder.add_node("join_audio", nodes.join_audio)

    builder.add_edge(START, "create_or_load_context")
    builder.add_edge("create_or_load_context", "research")
    builder.add_edge("research", "await_research_review")
    builder.add_edge("voiceover", "await_script_review")
    builder.add_edge("storyboard", "await_content_review")
    builder.add_edge("await_content_review", "materialize_all_shots")
    builder.add_conditional_edges(
        "materialize_all_shots",
        route_materialized_shots,
        ["shot_branch", "audio_branch", END],
    )
    builder.add_edge("shot_branch", "join_shots")
    builder.add_edge("audio_branch", "join_audio")
    builder.add_conditional_edges(
        "prepare_shot_retry",
        route_shot_retry,
        ["shot_branch", END],
    )
    builder.add_conditional_edges(
        "prepare_review_reconnect",
        route_review_reconnect,
        ["shot_branch", END],
    )
    builder.add_edge("join_shots", END)
    builder.add_edge("join_audio", END)
    return builder.compile(checkpointer=checkpointer)
