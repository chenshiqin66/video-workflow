# Task 1 实施报告：LangGraph fan-out / 按 interrupt id resume

## 状态

DONE

按 `interrupt.id` 单镜 resume **可用**。不需要降级 B（生产并行、审核串行化）。后续任务默认可以按 id 恢复其中一镜，另一镜保持 pending。

本任务只加了最小 `InMemorySaver` 探针，没有改生产 `ai_video` 图，也没有改 `pyproject.toml`。

## 提交

`16946a9` `test: 核验 LangGraph 多镜 Send 与按 interrupt_id 单镜 resume`

## 环境

- `langgraph==1.2.25`
- `langgraph-checkpoint==4.3.2`
- `pyproject.toml` 仍是 `langgraph>=0.3.0`。brief 要求环境已是 1.x 时只做文档确认，所以没有抬依赖下限。

## 实现

`tests/test_langgraph_fanout_resume.py`：

- `Overall.shots` 经 `START` 的 conditional edge `fanout()` 发出两条 `Send("worker", {"shot_number": n})`。
- `worker` 调用 `interrupt({"shot_number": n})`，resume 值必须是 `"ok"` 才写入 `done`。
- 用 `invoke(..., version="v2")` 的 `GraphOutput.interrupts`，并与 `get_state(config).interrupts` 对照。

## 已证明的行为

1. 一次 invoke 得到 **2** 个 pending interrupt，id 不同，payload 分别是 `shot_number` 1 和 2。`get_state` 与 invoke 返回的 id 集合一致。
2. `Command(resume={shot_1 的 interrupt.id: "ok"})` **只完成 shot 1**。shot 2 仍 pending，而且 **id 不变**。此时 `done == [1]`，部分写入已经可见。
3. 再用 shot 2 的原 id resume 之后，interrupts 为空，`done` 为 `[1, 2]`，`next` 为空。
4. 同一次 resume 会把 **仍未结束的 worker 从节点开头重放** 到 `interrupt()`。第一次只恢复 shot 1 时，进入序列是 `[1, 2]` 再加 `[1, 2]`。第二次只恢复 shot 2 时，**已写完的 shot 1 不会重放**，只有 shot 2 再进一次。最终进入序列 `[1, 1, 2, 2, 2]`。
5. 现有生产写法 `Command(resume={"decision": ..., "comment": ..., "redo_from": ...})` **不是** id 映射。键不是 32 位小写十六进制时，两条都 pending 会抛 `RuntimeError`（`multiple pending interrupts`），两条 id 都保持不变。

另做了一次未写入测试的探针：`Command(resume={"0"*32: "ok"})` 不抛错，两条仍 pending，`done` 仍为空。默认没有打开 strict resume，未知 id 会被静默忽略。

## TDD 记录

本任务的交付物就是探针，没有对应的生产实现步骤。

1. 先写契约测试并运行：2 passed。说明按 id 单镜 resume 第一次就成立，不需要 xfail，也不需要降级。
2. RED：把「另一条仍 pending 时 `done` 还不可见」写进断言后失败，这是预期的错误假设：

```text
assert mid.value["done"] == []
E   assert [1] == []
```

框架在超步尚未全部结束时，已经把完成分支的 reducer 写入暴露出来。
3. GREEN：改成 `done == [1]`，并锁住重放次数后：

```text
tests/test_langgraph_fanout_resume.py::test_resume_one_of_two_interrupts_by_id PASSED
tests/test_langgraph_fanout_resume.py::test_plain_resume_dict_is_not_an_interrupt_id_map PASSED
2 passed in 0.26s
```

输出没有 warning。

## 文件

- 新增：`tests/test_langgraph_fanout_resume.py`
- 未改：`pyproject.toml`、生产图、计划与 spec（未降级，不需要旁注「审核串行化」）

## 自审

- 测试断言的是真实控制流：两条 interrupt、只完成被点名的那条、id 稳定、第二次后两边都完成。不是 mock。
- 重放次数把「未答分支会重入」和「已完成分支不会重入」分开锁住了。
- `git diff --cached --check` 通过。测试提交时工作区是干净的。
- 本报告覆盖了已跟踪的 `.superpowers/sdd/task-1-report.md`，因此工作区现在有这份未提交修改。brief 指定的提交只包含探针测试。

## 给后续任务的约束

这些不是本次探针的失败，但计划原文容易用错。

1. **resume 的键是 `Interrupt.id`，不是 `shot_id`。** id 是 checkpoint namespace 的 xxh3，格式恰好是 `[0-9a-f]{32}`。带连字符的 UUID 不会被当成 id 映射，两条都 pending 时会直接报错。去掉连字符的 UUID 会被当成 id 映射，对不上就静默什么都不恢复。API 必须从 pending interrupt 里用 payload 的 `shot_id` 找到 `Interrupt.id`，再 `Command(resume={that_id: decision_payload})`。
2. **`interrupt()` 所在节点会被重放。** 媒体提交如果写在 `interrupt()` 之前的同一个函数里，批准其中一镜会把其他仍 pending 的镜从节点开头再跑一遍。媒体节点必须先写完 output，审核 interrupt 单独成节点。
3. **未知 id 默认不报错，也不会完成任何一镜。** 接口层要自己拒绝未知 id。核对时不要把 `get_state().interrupts` 全集当成 pending：1.2.9 可能把已完成任务留在里面。pending 是「还没有 result 的 task」上的 interrupt，或本次 `invoke` / `stream` 返回的 `.interrupts`。
4. **依赖下限已改为 `langgraph>=1.2.0`。** 验证版本是 1.2.25。这只挡住解到 0.3.x，并不锁死 1.2.9 与 1.2.25 的 interrupt 表面差异，所以测试按上面的 pending 定义写。仓库没有锁文件，`>=1.2.0` 仍会在 1.x 内浮动。

## 评审修复

langgraph 1.2.25

- `langgraph==1.2.25`
- `langgraph-checkpoint==4.3.2`
- `langgraph-prebuilt==1.1.3`
- 解释器：`D:\myAIrepo\fromGrokBot\mutil-agents-for-video-chatGPT-grok\.venv\Scripts\python.exe`

上文「未改 pyproject」只描述 `16946a9`。本次把下限从 `langgraph>=0.3.0` 改为 `langgraph>=1.2.0`。resume 一镜之后，pending 改为无 `result` 的 task 上的 interrupt，并与 `invoke(..., version="v2").interrupts` 对齐，不再单靠 `get_state().interrupts`。按 id 恢复仍只完成被点名的一镜；第二次 resume 完成另一镜。未知但格式合法的 id（`"0"*32`）不抛错，两条都保持 pending，`done` 仍为空，两条 worker 会重放。

```text
langgraph 1.2.25
langgraph-checkpoint 4.3.2
langgraph-prebuilt 1.1.3
============================= test session starts =============================
platform win32 -- Python 3.12.9, pytest-9.2.0, pluggy-1.7.0 -- D:\myAIrepo\fromGrokBot\mutil-agents-for-video-chatGPT-grok\.venv\Scripts\python.exe
cachedir: .pytest_cache
rootdir: D:\myAIrepo\fromGrokBot\mutil-agents-for-video-chatGPT-grok\.worktrees\feat-multi-shot-slice-d
configfile: pyproject.toml
plugins: anyio-4.16.0, langsmith-0.16.9
collecting ... collected 3 items

tests/test_langgraph_fanout_resume.py::test_resume_one_of_two_interrupts_by_id PASSED [ 33%]
tests/test_langgraph_fanout_resume.py::test_plain_resume_dict_is_not_an_interrupt_id_map PASSED [ 66%]
tests/test_langgraph_fanout_resume.py::test_unknown_interrupt_id_does_not_complete_either_shot PASSED [100%]

============================== 3 passed in 0.32s ==============================
```
