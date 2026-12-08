# 切片 D：多镜并行与限流 Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** 内容审通过后，对 storyboard 全部镜头（≤`MAX_SHOTS_PER_PROJECT`）做 fan-out 媒体闭环与按镜审核，成功终态 `shots_approved`；单镜失败可 `partial_failed` + retry。

**Architecture:** `materialize_all_shots` 物化 Shot 行后，用 LangGraph `Send` 为每镜派发同一媒体子链；`MEDIA_MAX_CONCURRENCY` 信号量限流 submit；`await_shot_review` 每镜独立 `interrupt`，API 用 `Command(resume={interrupt_id: payload})` 按 `shot_id` 恢复；`join_shots` 汇合终态。

**Tech Stack:** 现有 FastAPI + LangGraph（已装 ≥1.x，支持 `Send` 与 resume map）+ Postgres；默认 mock 媒体。

## Global Constraints

- 严格遵循 `docs/superpowers/specs/2026-12-08-ai-video-multi-shot-slice-design.md`
- 默认 `MEDIA_MODE=mock`；`MEDIA_MAX_CONCURRENCY=2`；`MAX_SHOTS_PER_PROJECT=8`
- 每镜必需 `first_frame`；无上传/公共库/Redis Worker/前端/TTS/FFmpeg
- `shot-reviews` **必填** `shot_id`；reject 时 `redo_from`∈`first_frame`|`video` 否则 422
- 成功终态 `shots_approved`；主路径不再写 `shot_approved`
- 幂等键：`{workflow_run_id}:shot{n}:image|video:gen{g}`
- `(project_id, shot_number)` 唯一
- 中文文档；代码标识符英文；TDD；DB 用 `127.0.0.1`

---

## File Structure

```text
src/ai_video/
  config.py                         # MEDIA_MAX_CONCURRENCY, MAX_SHOTS_PER_PROJECT
  domain/enums.py                   # SHOTS_APPROVED, PARTIAL_FAILED；ShotStatus.FAILED
  domain/models.py                  # UniqueConstraint(project_id, shot_number)
  domain/schemas.py                 # ShotReviewCreate.shot_id 必填；Progress 多镜
  domain/services.py                # media_job_idempotency_key(shot_n)；retry helpers
  media/concurrency.py              # 进程内信号量（新建）
  workflow/
    state.py                        # 分支 state + reducers（shot 结果列表）
    nodes.py                        # materialize_all_shots；改写媒体节点；join
    graph.py                        # Send fan-out + join 边
  api/routes.py                     # shot_id resume map；POST shots/{id}/retry
tests/
  test_multi_shot_enums_config.py
  test_langgraph_fanout_resume.py   # 小图核验 Send + 单 interrupt resume
  test_workflow_unit.py             # 改写多镜
  test_api_integration.py           # 改写
README.md / .env.example
```

---

### 任务 1：LangGraph fan-out / 按 interrupt_id resume 核验（硬前置）

**Files:**
- Create: `tests/test_langgraph_fanout_resume.py`
- Modify: `pyproject.toml`（如需把 `langgraph>=0.4.0` 写死；当前环境已为 1.x 则仅文档确认）

**Interfaces / 验收：**
- 用 `InMemorySaver` 建最小图：节点 A fan-out `Send("worker", {"shot_number": n})` ×2；worker 调用 `interrupt({"shot_number": n})`；证明：
  1. 一次 invoke 可得到 **2 个** pending interrupts  
  2. `Command(resume={id_of_shot_1: "ok"})` **只恢复一镜**，另一镜仍 pending（若框架强制一次 resume 全部，则记录结论并启用降级 B：生产 fan-out 并行，审核改为「仅当该镜是唯一待审或 API 串行化 resume」——**优先证明 A**）  
  3. 第二次 resume 另一镜后两边都完成  

- [ ] **Step 1: 写核验测试**（允许 `@pytest.mark.xfail` 仅当已确认 API 不支持并转入降级——默认期望 PASS）

```python
# tests/test_langgraph_fanout_resume.py
from langgraph.checkpoint.memory import InMemorySaver
from langgraph.graph import END, START, StateGraph
from langgraph.types import Command, Send, interrupt
import operator
from typing import Annotated, TypedDict


class Overall(TypedDict):
    shots: list[int]
    done: Annotated[list[int], operator.add]


class Branch(TypedDict):
    shot_number: int


def fanout(state: Overall):
    return [Send("worker", {"shot_number": n}) for n in state["shots"]]


def worker(state: Branch):
    decision = interrupt({"shot_number": state["shot_number"]})
    assert decision == "ok"
    return {"done": [state["shot_number"]]}


def test_resume_one_of_two_interrupts_by_id():
    g = StateGraph(Overall)
    g.add_node("fanout", lambda s: s)  # or use conditional from START
    # 按官方 Send 文档接线：materialize -> conditional_edges 返回 Send 列表
    ...
```

实现时以 [LangGraph Send + 多 interrupt resume](https://docs.langchain.com/oss/python/langgraph/interrupts) 为准：从 `get_state(config).interrupts` 或 invoke 返回值取 `Interrupt.id`，payload 含 `shot_number`/`shot_id`。

- [ ] **Step 2: 跑通并提交结论**

```bash
pytest tests/test_langgraph_fanout_resume.py -v
git commit -m "test: 核验 LangGraph 多镜 Send 与按 interrupt_id 单镜 resume"
```

若必须降级：在同提交的计划旁注或 `docs/superpowers/specs/...` 补一句「审核串行化」——本计划后续任务默认 **按 id 单镜 resume 可用**。

---

### 任务 2：枚举、配置、唯一约束、幂等键、ShotReview.shot_id

**Files:**
- Modify: `src/ai_video/domain/enums.py`
- Modify: `src/ai_video/config.py`
- Modify: `src/ai_video/domain/models.py`（`UniqueConstraint("project_id","shot_number")` + `ensure_schema`）
- Modify: `src/ai_video/domain/schemas.py`（`ShotReviewCreate.shot_id: UUID` 必填）
- Modify: `src/ai_video/domain/services.py`（`media_job_idempotency_key(run_id, shot_number, kind, gen)`）
- Modify: `.env.example`
- Test: `tests/test_multi_shot_enums_config.py`、扩展 `tests/test_shot_domain_services.py`

**Produces:**
- `ProjectStatus`/`WorkflowRunStatus`: `SHOTS_APPROVED="shots_approved"`, `PARTIAL_FAILED="partial_failed"`
- `ShotStatus.FAILED`（若尚无）
- `Settings.media_max_concurrency: int = 2`, `max_shots_per_project: int = 8`
- 幂等键格式：`f"{run_id}:shot{shot_number}:{kind}:gen{generation}"`

- [ ] **Step 1–4: TDD 实现并提交**

```bash
git commit -m "feat: 多镜枚举、并发/镜数配置、Shot 唯一约束与幂等键"
```

---

### 任务 3：进程内并发闸 + materialize_all_shots 领域辅助

**Files:**
- Create: `src/ai_video/media/concurrency.py`
- Modify: `src/ai_video/domain/services.py`（`list_storyboard_shots_capped`、批量 get_or_create shot）
- Test: `tests/test_media_concurrency.py`、`tests/test_shot_domain_services.py`

**Interfaces:**

```python
# concurrency.py
class MediaConcurrencyGate:
    def __init__(self, limit: int): ...
    def acquire(self) -> None: ...
    def release(self) -> None: ...
    def __enter__(self): ...
    def __exit__(self, *args): ...

def get_media_concurrency_gate() -> MediaConcurrencyGate: ...  # 进程单例，读 Settings
```

`materialize` 辅助：输入 storyboard content_json → 最多 N 条 shot dict；创建缺失的 `(project_id, shot_number)`；返回 `list[shot_id]`；若截断则调用方写 `shots_truncated` 事件。

- [ ] **Step 1–4: TDD + 提交**

```bash
git commit -m "feat: 媒体并发闸与多镜物化辅助"
```

---

### 任务 4：工作流状态、节点与主图 fan-out / join

**Files:**
- Modify: `src/ai_video/workflow/state.py`
- Modify: `src/ai_video/workflow/nodes.py`（体量大：可抽 `shot_media_nodes` 同文件分区，不强制拆包除非难维护）
- Modify: `src/ai_video/workflow/graph.py`
- Modify: `tests/test_workflow_unit.py`

**State 要点：**
- Overall：内容 ids + `shot_ids: list[str]` + `shot_results: Annotated[list[dict], operator.add]`（每镜结束 append `{shot_id, status}`）
- Branch：`shot_id`, `shot_number`, 各 media id、`media_generations`

**节点：**
| 节点 | 行为 |
|---|---|
| `await_content_review` approve | goto/`Send` 前先到 `materialize_all_shots` |
| `materialize_all_shots` | 截断物化；返回 shot 列表；conditional 发出 `Send("ensure_first_frame_slot", branch_state)` ×N |
| 媒体链 | 同 C，但幂等键带 `shot_number`；submit 包 `get_media_concurrency_gate()`；Job 失败 → 镜 `failed`，分支写入 `shot_results` 后结束该分支（不炸整图） |
| `await_shot_review` | `interrupt({"kind":"shot_review","shot_id":...})`；Run 存在待审时 `AWAITING_SHOT_REVIEW` |
| `shot_branch_done` | approve 后 mark shot approved；append shot_results |
| `join_shots` | 所有分支结束后：全 approved → `SHOTS_APPROVED`；有 failed 无进行中 → `PARTIAL_FAILED` |

删除主路径 `materialize_shot_1` / `mark_shot_approved` 连线（方法可删）。

- [ ] **Step 1: 单元测试** — ≥2 镜 happy → `shots_approved`；一镜 reject video；注入失败 → partial；并发闸=1 仍完成  

- [ ] **Step 2: 实现图**

- [ ] **Step 3: 提交**

```bash
git commit -m "feat: 主图 fan-out 多镜媒体闭环至 shots_approved"
```

---

### 任务 5：API — shot_id resume、retry、progress

**Files:**
- Modify: `src/ai_video/api/routes.py`
- Modify: `tests/test_api_integration.py`（可先补路由级，完整 DoD 在任务 6）

**行为：**
- `post_shot_review`：校验 `shot_id`；`get_state`/`interrupts` 中找到 `value.shot_id` 匹配项；`graph.invoke(Command(resume={interrupt.id: payload}))`；持久化 `ReviewDecision(target_type=shot, target_id=shot_id)`  
- 无匹配 interrupt → 409  
- `POST /api/v1/shots/{shot_id}/retry`：仅 `failed`；触发该镜重新 Send/子图入口（实现可选：专用节点 `retry_shot` + Command update，或新开轻量 invoke 路径——**选定：在 join 前用图状态机 `Command(goto=..., update=branch)` / 或 API 内 `Send` 等价 resume 入口**；plan 实现时优先「写回 run 为 running + 对该镜 Send 媒体链起点」，并单测锁住）  
- `progress` 含多镜状态与 `shots_approved`/`partial_failed`

- [ ] **Step 1–3: TDD + 提交**

```bash
git commit -m "feat: 按 shot_id 恢复镜头审并支持 failed 镜 retry"
```

---

### 任务 6：集成测试 + README

**Files:**
- Modify: `tests/test_api_integration.py`
- Modify: `README.md`
- Modify: `.env.example`（确认两项新配置）

覆盖 spec §7.1 全部 mock 项；更新 README：终态、`shot_id`、限流、截断、与 C 的 `shot_approved` 关系。

```bash
pytest tests -q --basetemp tests/.tmp-pytest
git commit -m "feat: 对齐多镜集成测试与 README"
```

---

### 任务 7：DoD 扫尾

- [ ] 全量测试绿  
- [ ] 主路径无 `shot_approved` 终态写入；成功为 `shots_approved`  
- [ ] 更新本 spec DoD 勾选与状态「已实现/待合并」  
- [ ] 提交：`docs: 完成切片 D DoD 验收说明`

---

## Plan Self-Review

**Spec coverage：** fan-out、限流、截断、按镜审、`shots_approved`/`partial_failed`、retry、幂等键、唯一约束、测试项均有任务。  
**Placeholder scan：** resume 以任务 1 实测为准；retry 入口在任务 5 钉死一种实现。  
**Type consistency：** `shot_number` int、幂等 `shot{n}`、终态字符串与枚举一致。

---

## Execution Handoff

Plan complete and saved to `docs/superpowers/plans/2026-12-08-ai-video-multi-shot-slice.md`.

**Two execution options:**

1. **Subagent-Driven（推荐）** — 每任务新开子代理，任务间审查  
2. **Inline Execution** — 本会话按 executing-plans 连续执行  

Which approach?
