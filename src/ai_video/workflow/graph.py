from collections.abc import Callable, Iterator
from contextlib import contextmanager
from pathlib import Path
from typing import Any

from langgraph.checkpoint.postgres import PostgresSaver
from langgraph.graph import END, START, StateGraph
from langgraph.graph.state import CompiledStateGraph
from sqlalchemy.orm import Session

from ai_video.config import get_settings
from ai_video.db import SessionLocal
from ai_video.workflow.nodes import WorkflowNodes
from ai_video.workflow.state import GraphState


@contextmanager
def make_checkpointer(
    database_url: str | None = None,
) -> Iterator[PostgresSaver]:
    """创建并初始化同步 PostgreSQL checkpointer。"""
    url = database_url or get_settings().checkpoint_database_url
    with PostgresSaver.from_conn_string(url) as checkpointer:
        checkpointer.setup()
        yield checkpointer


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
    builder.add_node("materialize_shot_1", nodes.materialize_shot_1)
    builder.add_node("ensure_first_frame_slot", nodes.ensure_first_frame_slot)
    builder.add_node("submit_image_job", nodes.submit_image_job)
    builder.add_node("await_image_job", nodes.await_image_job)
    builder.add_node("bind_first_frame_asset", nodes.bind_first_frame_asset)
    builder.add_node("build_video_prompt", nodes.build_video_prompt)
    builder.add_node("submit_video_job", nodes.submit_video_job)
    builder.add_node("await_video_job", nodes.await_video_job)
    builder.add_node("await_shot_review", nodes.await_shot_review)
    builder.add_node("mark_shot_approved", nodes.mark_shot_approved)

    builder.add_edge(START, "create_or_load_context")
    builder.add_edge("create_or_load_context", "understand_brief")
    builder.add_edge("understand_brief", "research")
    builder.add_edge("research", "story")
    builder.add_edge("story", "script")
    builder.add_edge("script", "dialogue")
    builder.add_edge("dialogue", "storyboard")
    builder.add_edge("storyboard", "await_content_review")
    builder.add_edge("materialize_shot_1", "ensure_first_frame_slot")
    builder.add_edge("ensure_first_frame_slot", "submit_image_job")
    builder.add_edge("submit_image_job", "await_image_job")
    builder.add_edge("await_image_job", "bind_first_frame_asset")
    builder.add_edge("bind_first_frame_asset", "build_video_prompt")
    builder.add_edge("build_video_prompt", "submit_video_job")
    builder.add_edge("submit_video_job", "await_video_job")
    builder.add_edge("await_video_job", "await_shot_review")
    builder.add_edge("mark_shot_approved", END)
    return builder.compile(checkpointer=checkpointer)
