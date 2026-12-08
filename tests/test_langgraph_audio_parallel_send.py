from __future__ import annotations

import operator
import uuid
from typing import Annotated, TypedDict

from langgraph.checkpoint.memory import InMemorySaver
from langgraph.graph import END, START, StateGraph
from langgraph.types import Send, interrupt


class Overall(TypedDict):
    n: int
    visual_done: Annotated[list[int], operator.add]
    audio_done: Annotated[list[int], operator.add]


class VisualOut(TypedDict):
    visual_done: Annotated[list[int], operator.add]


class AudioOut(TypedDict):
    audio_done: Annotated[list[int], operator.add]


def _visual_graph():
    class Branch(TypedDict):
        n: int

    def worker(state: Branch) -> dict:
        interrupt({"kind": "visual", "n": state["n"]})
        return {"visual_done": [state["n"]]}

    b = StateGraph(Overall, output_schema=VisualOut)
    b.add_node("worker", worker)
    b.add_edge(START, "worker")
    b.add_edge("worker", END)
    return b.compile()


def _audio_graph(side_effect: list[int]):
    class Branch(TypedDict):
        n: int

    def worker(state: Branch) -> dict:
        side_effect.append(state["n"])
        return {"audio_done": [state["n"]]}

    b = StateGraph(Overall, output_schema=AudioOut)
    b.add_node("worker", worker)
    b.add_edge(START, "worker")
    b.add_edge("worker", END)
    return b.compile()


def test_audio_subgraph_finishes_while_visual_is_interrupted():
    side_effect: list[int] = []
    builder = StateGraph(Overall)
    builder.add_node("visual", _visual_graph())
    builder.add_node("audio", _audio_graph(side_effect))

    def fanout(state: Overall):
        payload = {"n": state["n"]}
        return [Send("visual", payload), Send("audio", payload)]

    builder.add_conditional_edges(START, fanout, ["visual", "audio"])
    builder.add_edge("visual", END)
    builder.add_edge("audio", END)
    graph = builder.compile(checkpointer=InMemorySaver())
    config = {"configurable": {"thread_id": str(uuid.uuid4())}}

    result = graph.invoke(
        {"n": 1, "visual_done": [], "audio_done": []},
        config,
        version="v2",
    )
    assert result.interrupts
    assert side_effect == [1]
    snapshot = graph.get_state(config)
    assert snapshot.values.get("audio_done") == [1]
    assert not snapshot.values.get("visual_done")
