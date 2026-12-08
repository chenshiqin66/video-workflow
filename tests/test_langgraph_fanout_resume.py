"""核验 LangGraph Send fan-out 与按 interrupt id 单镜 resume。

Slice D 硬前置：只证明控制流，不改生产 ai_video 图。
"""

from __future__ import annotations

import operator
import uuid
from typing import Annotated, TypedDict

import pytest
from langgraph.checkpoint.memory import InMemorySaver
from langgraph.graph import END, START, StateGraph
from langgraph.types import Command, Send, interrupt


class Overall(TypedDict):
    shots: list[int]
    done: Annotated[list[int], operator.add]


# 记录 worker 真正进入次数，用来区分「只调度被 resume 的分支」和「未答分支也会重放」。
_entered: list[int] = []


def fanout(state: Overall) -> list[Send]:
    return [Send("worker", {"shot_number": n}) for n in state["shots"]]


def worker(state: dict) -> dict:
    shot_number = state["shot_number"]
    _entered.append(shot_number)
    decision = interrupt({"shot_number": shot_number})
    assert decision == "ok"
    return {"done": [shot_number]}


def _graph():
    builder = StateGraph(Overall)
    builder.add_node("worker", worker)
    # Send 只能从 conditional edge 发出，不能当成普通节点返回值。
    builder.add_conditional_edges(START, fanout)
    builder.add_edge("worker", END)
    return builder.compile(checkpointer=InMemorySaver())


def _config() -> dict:
    return {"configurable": {"thread_id": str(uuid.uuid4())}}


def _by_shot(interrupts) -> dict[int, object]:
    return {item.value["shot_number"]: item for item in interrupts}


def _pending_interrupts(snapshot) -> tuple:
    """仍需要人工输入的 interrupt。

    1.2.25 读最新 checkpoint 时，``get_state().interrupts`` 已经丢掉已回答项。
    1.2.9 可能把已完成任务的 interrupt 仍留在 ``snapshot.interrupts``。
    可移植定义：属于「还没有 result」的 task 的 interrupt。
    ``invoke`` / ``stream`` 返回的 ``.interrupts`` 同样只含真正 pending。
    """
    return tuple(
        item
        for task in snapshot.tasks
        if task.result is None
        for item in task.interrupts
    )


def test_resume_one_of_two_interrupts_by_id():
    _entered.clear()
    graph = _graph()
    config = _config()

    started = graph.invoke({"shots": [1, 2], "done": []}, config, version="v2")
    by_shot = _by_shot(started.interrupts)
    assert set(by_shot) == {1, 2}
    assert by_shot[1].id != by_shot[2].id
    assert {item.id for item in graph.get_state(config).interrupts} == {
        by_shot[1].id,
        by_shot[2].id,
    }
    assert sorted(_entered) == [1, 2]

    mid = graph.invoke(
        Command(resume={by_shot[1].id: "ok"}),
        config,
        version="v2",
    )
    assert len(mid.interrupts) == 1
    assert mid.interrupts[0].id == by_shot[2].id
    assert mid.interrupts[0].value == {"shot_number": 2}
    # 不用 snapshot.interrupts 全集判断 pending：1.2.9 会留下已完成任务。
    pending = _pending_interrupts(graph.get_state(config))
    assert {item.id for item in pending} == {by_shot[2].id}
    assert {item.id for item in mid.interrupts} == {item.id for item in pending}
    # 已恢复分支的 reducer 写入在另一条仍 pending 时就已经可见。
    assert mid.value["done"] == [1]
    # 未答分支会随这次 resume 重放到 interrupt()，但不会消费 shot 1 的值。
    assert sorted(_entered) == [1, 1, 2, 2]

    finished = graph.invoke(
        Command(resume={by_shot[2].id: "ok"}),
        config,
        version="v2",
    )
    assert finished.interrupts == ()
    assert _pending_interrupts(graph.get_state(config)) == ()
    assert graph.get_state(config).interrupts == ()
    assert sorted(finished.value["done"]) == [1, 2]
    assert graph.get_state(config).next == ()
    # 已经写完的分支不会在下一次 resume 里重放。
    assert sorted(_entered) == [1, 1, 2, 2, 2]


def test_plain_resume_dict_is_not_an_interrupt_id_map():
    """审核 payload 的键不是 interrupt id。两条都 pending 时必须显式点名 id。"""
    graph = _graph()
    config = _config()
    started = graph.invoke({"shots": [1, 2], "done": []}, config, version="v2")
    assert len(started.interrupts) == 2

    with pytest.raises(RuntimeError, match="multiple pending interrupts"):
        graph.invoke(
            Command(
                resume={
                    "decision": "approve",
                    "comment": None,
                    "redo_from": None,
                }
            ),
            config,
            version="v2",
        )

    assert {item.id for item in _pending_interrupts(graph.get_state(config))} == {
        item.id for item in started.interrupts
    }


def test_unknown_interrupt_id_does_not_complete_either_shot():
    """格式合法但不存在的 id 默认被静默忽略，不会把两条都完成。

    未开 strict resume 时不抛 UnknownInterruptError。两条仍 pending，done 仍为空。
    未结束的 worker 会重放到 interrupt()，但不会消费这个未知 id。
    """
    _entered.clear()
    graph = _graph()
    config = _config()
    started = graph.invoke({"shots": [1, 2], "done": []}, config, version="v2")
    unknown = "0" * 32
    assert unknown not in {item.id for item in started.interrupts}
    assert sorted(_entered) == [1, 2]

    resumed = graph.invoke(Command(resume={unknown: "ok"}), config, version="v2")

    pending = _pending_interrupts(graph.get_state(config))
    started_ids = {item.id for item in started.interrupts}
    assert {item.id for item in resumed.interrupts} == started_ids
    assert {item.id for item in pending} == started_ids
    assert resumed.value["done"] == []
    # 两条都重放，但都停在 interrupt，没有写入 done。
    assert sorted(_entered) == [1, 1, 2, 2]
