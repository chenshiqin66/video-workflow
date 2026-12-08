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
from ai_video.workflow.state import GraphState, ShotBranchOutput


@contextmanager
def make_checkpointer(
    database_url: str | None = None,
) -> Iterator[PostgresSaver]:
    """创建并初始化同步 PostgreSQL checkpointer。"""
    url = database_url or get_settings().checkpoint_database_url
    with PostgresSaver.from_conn_string(url) as checkpointer:
        checkpointer.setup()
        yield checkpointer


def route_materialized_shots(state: GraphState) -> list[Send] | str:
    """只派发 materialize_all_shots 返回的 shot_ids。空列表结束，不进入汇合。"""
    shot_ids = state.get("shot_ids") or []
    if not shot_ids:
        return END
    sends: list[Send] = []
    for number, shot_id in enumerate(shot_ids, start=1):
        sends.append(
            Send(
                "shot_branch",
                {
                    "project_id": state["project_id"],
                    "workflow_run_id": state["workflow_run_id"],
                    "storyboard_artifact_id": state.get("storyboard_artifact_id", ""),
                    "shot_id": shot_id,
                    "shot_number": number,
                    "media_generations": {"first_frame": 0, "video": 0},
                },
            )
        )
    return sends


def _route_unless_failed(success_node: str) -> Callable[[GraphState], str]:
    def route(state: GraphState) -> str:
        if state.get("shot_failed"):
            return "fail_shot_branch"
        return success_node

    route.__name__ = f"route_to_{success_node}"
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
    builder.add_node("submit_video_job", nodes.submit_video_job)
    builder.add_node("await_video_job", nodes.await_video_job)
    builder.add_node("await_shot_review", nodes.await_shot_review)
    builder.add_node("shot_branch_done", nodes.shot_branch_done)
    builder.add_node("fail_shot_branch", nodes.fail_shot_branch)

    builder.add_edge(START, "ensure_first_frame_slot")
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
    builder.add_edge("build_video_prompt", "submit_video_job")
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
    builder.add_node("understand_brief", nodes.understand_brief)
    builder.add_node("research", nodes.research)
    builder.add_node("story", nodes.story)
    builder.add_node("script", nodes.script)
    builder.add_node("dialogue", nodes.dialogue)
    builder.add_node("storyboard", nodes.storyboard)
    builder.add_node("await_content_review", nodes.await_content_review)
    builder.add_node("materialize_all_shots", nodes.materialize_all_shots)
    builder.add_node("shot_branch", _build_shot_branch(nodes))
    builder.add_node("join_shots", nodes.join_shots)

    builder.add_edge(START, "create_or_load_context")
    builder.add_edge("create_or_load_context", "understand_brief")
    builder.add_edge("understand_brief", "research")
    builder.add_edge("research", "story")
    builder.add_edge("story", "script")
    builder.add_edge("script", "dialogue")
    builder.add_edge("dialogue", "storyboard")
    builder.add_edge("storyboard", "await_content_review")
    builder.add_conditional_edges(
        "materialize_all_shots",
        route_materialized_shots,
        ["shot_branch", END],
    )
    builder.add_edge("shot_branch", "join_shots")
    builder.add_edge("join_shots", END)
    return builder.compile(checkpointer=checkpointer)
