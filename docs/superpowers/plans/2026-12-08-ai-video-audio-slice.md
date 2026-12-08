# 切片 E：按镜声音闭环 Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** 内容 `approve` 后，与视觉 `shot_branch` **并行** fan-out `audio_branch`，按镜 TTS（或 `audio_skipped`）；Run/Project 成功终态仍只反映视觉（`shots_approved` / `partial_failed`）。

**Architecture:** 父图 `materialize_all_shots` 对每镜同时 `Send("shot_branch")` 与 `Send("audio_branch")`。声音也做成 **编译子图**（避免 LangGraph 1.2 父图 LastValue）。声音无 interrupt。视觉 `join_shots` 语义不变。声音结果走独立 `audio_results` reducer + 可选 `join_audio`（只写事件，不改视觉终态）。`audio-retry` **不**走 `prepare_shot_retry` / 父图 `update_state`（有 pending 镜头 interrupt 时会毁掉 D 的 resume map）。

**Tech Stack:** 现有 FastAPI + LangGraph 1.2 + Postgres；默认 `AUDIO_MODE=mock`；进程内 `AUDIO_MAX_CONCURRENCY` 与媒体闸分开。

## Global Constraints

- 规格：`docs/superpowers/specs/2026-12-08-ai-video-audio-slice-design.md`（已批准）
- 视觉终态语义以 `docs/superpowers/specs/2026-12-08-ai-video-multi-shot-slice-design.md` 为准：**不得**因声音失败改写 `shots_approved` / `partial_failed` / `awaiting_shot_review`
- 挂点：内容 approve 后并行；**禁止**把 TTS 串在 `shots_approved` 之后
- 默认 `AUDIO_MODE=mock`；`AUDIO_MAX_CONCURRENCY=2`；不与 `MEDIA_MAX_CONCURRENCY` 抢槽
- 按镜一条音轨；无声音人工审；无对白 → `audio_skipped`（非失败）
- 幂等键：`{workflow_run_id}:shot{n}:speech:gen{g}`；Job `job_type=speech`
- `POST /api/v1/shots/{shot_id}/audio-retry` 仅 `audio_status=failed`，否则 409
- 无前端、无 FFmpeg、无 Redis；不重做 A–D；不改内容链
- 中文文档；代码标识符英文；TDD；DB 用 `127.0.0.1`
- 执行阶段用 git worktree 开 `feat/audio-slice-e`（`superpowers:using-git-worktrees`）；**批准本 plan 前不写业务代码**

### D 实现里必须避开的坑（本切片对照表）

| D 坑 | 声音分支怎么避 |
|---|---|
| 多 interrupt 只能 `Command(resume={Interrupt.id: payload})`，键不是 `shot_id` | 声音 **无 interrupt**；`shot-reviews` 一行不改 |
| 扁平 Send 到父图媒体节点 → LastValue `InvalidUpdate` | `audio_branch` 必须是 **子图**，`output_schema` 只有带 reducer 的 `audio_results` |
| 并行更新 Run 要锁行；`_sync_run_status` 会抢 `awaiting_shot_review` | 声音节点 **禁止**调用 `_sync_run_status` / `set_run_stage` / `mark_run_failed`（除非未归因的整图崩溃，走现有 D 路径） |
| 物化 Shot 按 `(project_id, shot_number)` 复用；新 run 重置视觉终态镜 | `_refresh_prior_round_shot` **同时**把 `audio_status=pending`、`audio_asset_id=None` |
| `prepare_shot_retry` + `update_state(as_node=...)` 在 END 才能用；有 pending interrupt 时会丢 checkpoint | `audio-retry` **独立 invoke 编译好的 audio 子图**（独立 `thread_id`），不碰父图 interrupt |

### 并行 fan-out 硬前置结论（任务 1 必须先跑）

期望：同一 superstep `Send(visual)` + `Send(audio)`，visual 子图 `interrupt`，audio 子图跑完并回写。

若 LangGraph 在第一条 interrupt 后取消未跑完的兄弟任务，导致「镜头待审时声音尚未落库」：

- **允许的降级（仍满足规格挂点）：** `materialize_all_shots` → 先 `Send` 全部 `audio_branch` → `join_audio` → 再 `Send` 全部 `shot_branch`。这是「同一 approve 恢复里先声音后视觉」，**不是**串在 `shots_approved` 之后。
- **禁止的降级：** 视觉 `join_shots` 之后再 TTS。

---

## File Structure

```text
src/ai_video/
  config.py                         # AUDIO_MODE / AUDIO_API_* / AUDIO_MAX_CONCURRENCY
  db.py                             # shots.audio_status / audio_asset_id ALTER
  domain/enums.py                   # AudioStatus, MediaType.AUDIO
  domain/models.py                  # Shot.audio_status, Shot.audio_asset_id
  domain/schemas.py                 # ShotRead 声音字段；ProgressRead.audio_status
  domain/services.py                # speech 幂等键、对白解析、声音汇总、物化重置
  audio/
    concurrency.py                  # 独立信号量
    runtime.py                      # get_audio_provider()
    providers/base.py
    providers/mock.py               # 最小合法 WAV 占位（给切片 F 留余地）
    providers/http_adapter.py
  workflow/
    state.py                        # audio_results + 分支局部 + retry 字段
    nodes.py                        # 音频节点；join_audio；不改 join_shots 终态判定
    graph.py                        # audio 子图 + 双 Send
  api/routes.py                     # POST /shots/{id}/audio-retry
tests/
  test_langgraph_audio_parallel_send.py
  test_audio_enums_config.py
  test_audio_dialogue.py
  test_audio_runtime.py
  test_audio_concurrency.py
  test_shot_domain_services.py      # 物化重置声音字段；speech 幂等键
  test_workflow_unit.py             # 图节点；join 不解耦失败
  test_api_integration.py           # 规格 7.1
README.md / .env.example / pyproject.toml
```

---

### 任务 1：LangGraph 双 Send + 子图（硬前置）

**Files:**
- Create: `tests/test_langgraph_audio_parallel_send.py`

**Interfaces:**
- 不改生产图。只证明：visual interrupt 的同一次 `invoke` 里，audio 子图已经完成。
- Produces: 结论写入本任务提交说明；后续任务默认「并行 Send 可用」。若失败，后续 `route_materialized_shots` 改用「先音频后视觉」降级，并在 `graph.py` 注释引用本测试。

- [ ] **Step 1: 写核验测试**

```python
# tests/test_langgraph_audio_parallel_send.py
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
```

- [ ] **Step 2: 跑测试**

```bash
pytest tests/test_langgraph_audio_parallel_send.py -v
```

Expected: PASS。若 FAIL：在测试文件顶部模块 docstring 写明失败现象，后续任务 5 改用先音频后视觉，**不要**停在这里改生产图。

- [ ] **Step 3: Commit**

```bash
git add tests/test_langgraph_audio_parallel_send.py
git commit -m "test: 核验视觉 interrupt 时声音子图可并行完成"
```

---

### 任务 2：枚举、配置、Shot 列、progress 汇总

**Files:**
- Modify: `src/ai_video/domain/enums.py`
- Modify: `src/ai_video/config.py`
- Modify: `src/ai_video/domain/models.py`
- Modify: `src/ai_video/domain/schemas.py`
- Modify: `src/ai_video/db.py`
- Modify: `.env.example`
- Test: `tests/test_audio_enums_config.py`

**Interfaces:**
- Produces: `class AudioStatus(str, enum.Enum): PENDING="pending"; GENERATING="generating"; READY="ready"; SKIPPED="skipped"; FAILED="failed"`
- Produces: `MediaType.AUDIO = "audio"`
- Produces: `Settings.audio_mode: Literal["mock","real"] = "mock"`；`audio_api_key: str = ""`；`audio_api_base_url: str = ""`；`audio_api_model: str = ""`；`audio_max_concurrency: int = 2`
- Produces: `Shot.audio_status: AudioStatus` 默认 `PENDING`；`Shot.audio_asset_id: UUID | None`
- Produces: `ShotRead.audio_status`、`ShotRead.audio_asset_id`
- Produces: `ProgressRead.audio_status: str`（汇总，不是 Run 状态）
- **不要**给 `ProjectStatus` / `WorkflowRunStatus` 增加声音终态

- [ ] **Step 1: 写失败测试**

```python
# tests/test_audio_enums_config.py
from ai_video.config import Settings
from ai_video.domain.enums import AudioStatus, MediaType
from ai_video.domain.schemas import ProgressRead, ShotRead


def test_audio_status_values():
    assert AudioStatus.PENDING.value == "pending"
    assert {item.value for item in AudioStatus} == {
        "pending", "generating", "ready", "skipped", "failed",
    }


def test_media_type_audio():
    assert MediaType.AUDIO.value == "audio"


def test_audio_settings_defaults(monkeypatch):
    monkeypatch.delenv("AUDIO_MODE", raising=False)
    monkeypatch.delenv("AUDIO_MAX_CONCURRENCY", raising=False)
    s = Settings(_env_file=None)
    assert s.audio_mode == "mock"
    assert s.audio_max_concurrency == 2
    assert s.audio_api_key == ""


def test_shot_and_progress_expose_audio_fields():
    assert "audio_status" in ShotRead.model_fields
    assert "audio_asset_id" in ShotRead.model_fields
    assert "audio_status" in ProgressRead.model_fields
```

- [ ] **Step 2: 跑测试确认失败**

```bash
pytest tests/test_audio_enums_config.py -v
```

Expected: FAIL（`AudioStatus` 未定义 / Settings 无字段）

- [ ] **Step 3: 最小实现**

`enums.py` 增加 `AudioStatus`；`MediaType` 增加 `AUDIO = "audio"`。

`config.py`：

```python
audio_mode: Literal["mock", "real"] = "mock"
audio_api_key: str = ""
audio_api_base_url: str = ""
audio_api_model: str = ""
audio_max_concurrency: int = 2
```

`models.py` 的 `Shot` 增加（`Enum(..., values_callable=enum_values, native_enum=False)`，与现有 Shot.status 一致）：

```python
audio_status: Mapped[AudioStatus] = mapped_column(
    Enum(AudioStatus, values_callable=enum_values, native_enum=False),
    default=AudioStatus.PENDING,
)
audio_asset_id: Mapped[uuid.UUID | None] = mapped_column(Uuid, nullable=True)
```

`db.ensure_schema` 对 PostgreSQL：

```python
connection.execute(text(
    "ALTER TABLE shots ADD COLUMN IF NOT EXISTS audio_status VARCHAR(32) "
    "DEFAULT 'pending'"
))
connection.execute(text(
    "ALTER TABLE shots ADD COLUMN IF NOT EXISTS audio_asset_id UUID"
))
```

`create_all` 不会给旧表加列；没有这条 ALTER，本地 D 库会在读 Shot 时炸。

`schemas.py`：`ShotRead` 加 `audio_status: AudioStatus`、`audio_asset_id: uuid.UUID | None`。`ProgressRead` 加 `audio_status: str = "pending"`（任务 3 才填真实汇总；本任务可先硬编码默认，任务 3 接 `summarize_audio_status`）。

`.env.example` 追加规格第 5 节四行。

- [ ] **Step 4: 跑测试确认通过**

```bash
pytest tests/test_audio_enums_config.py -v
```

Expected: PASS

- [ ] **Step 5: Commit**

```bash
git add src/ai_video/domain/enums.py src/ai_video/config.py src/ai_video/domain/models.py src/ai_video/domain/schemas.py src/ai_video/db.py .env.example tests/test_audio_enums_config.py
git commit -m "feat: 声音枚举、配置与 Shot 音频字段"
```

---

### 任务 3：对白解析、speech 幂等键、物化重置、progress 汇总

**Files:**
- Modify: `src/ai_video/domain/services.py`
- Modify: `tests/test_shot_domain_services.py`（已有 `media_job_idempotency_key(..., "audio")` 必须继续 ValueError）
- Create: `tests/test_audio_dialogue.py`

**Interfaces:**
- Consumes: `AudioStatus`、`Shot.audio_*`、对话 Artifact JSON
- Produces:

```python
def speech_job_idempotency_key(
    workflow_run_id: uuid.UUID,
    shot_number: int,
    generation: int,
) -> str:
    # f"{workflow_run_id}:shot{shot_number}:speech:gen{generation}"

def resolve_shot_dialogue_text(
    dialogue_json: dict[str, Any],
    *,
    dialogue_ref: str | None,
    shot_number: int,
) -> str | None:
    """当前非 superseded 的 dialogue.content_json。
    匹配顺序：
    1. dialogue_ref 非空：segments[] 里 dialogue_ref 或 id 相等
    2. 否则 segments[] 里 shot_number 相等
    命中后 text/content 去空白；空 → None（调用方标 skipped）
    无 segments 或未命中 → None
    """

def summarize_audio_status(shots: list[Shot]) -> str:
    """无镜 → pending
    任一 failed → partial_failed
    任一 generating → generating
    任一 pending → pending
    全部 ready 或 skipped → ready
    """

def mark_shot_audio(
    session, shot, status: AudioStatus, *, audio_asset_id: uuid.UUID | None = None
) -> None: ...
```

- `_refresh_prior_round_shot` 在重置视觉终态时必须：`shot.audio_status = AudioStatus.PENDING`；`shot.audio_asset_id = None`
- `build_progress` 设置 `audio_status=summarize_audio_status(shots)`
- **不要**把 `media_job_idempotency_key` 的 kind 扩成 `audio`（现测会失败）；speech 用独立函数

- [ ] **Step 1: 写失败测试**

```python
# tests/test_audio_dialogue.py
from ai_video.domain.services import resolve_shot_dialogue_text, summarize_audio_status
from ai_video.domain.enums import AudioStatus


def test_resolve_by_dialogue_ref():
    data = {"segments": [
        {"dialogue_ref": "dialogue-1", "text": "你好"},
        {"dialogue_ref": "dialogue-2", "text": "  "},
    ]}
    assert resolve_shot_dialogue_text(data, dialogue_ref="dialogue-1", shot_number=1) == "你好"
    assert resolve_shot_dialogue_text(data, dialogue_ref="dialogue-2", shot_number=2) is None
    assert resolve_shot_dialogue_text(data, dialogue_ref=None, shot_number=9) is None
    assert resolve_shot_dialogue_text(data, dialogue_ref="missing", shot_number=1) is None


def test_resolve_fallback_shot_number():
    data = {"segments": [{"shot_number": 2, "text": "第二镜"}]}
    assert resolve_shot_dialogue_text(data, dialogue_ref=None, shot_number=2) == "第二镜"


def test_summarize_audio_status_ready_and_skipped():
    class S:
        def __init__(self, v):
            self.audio_status = v
    assert summarize_audio_status([S(AudioStatus.READY), S(AudioStatus.SKIPPED)]) == "ready"
    assert summarize_audio_status([S(AudioStatus.READY), S(AudioStatus.FAILED)]) == "partial_failed"
```

在 `tests/test_shot_domain_services.py` 增加：

```python
def test_speech_job_idempotency_key():
    run_id = uuid.uuid4()
    assert speech_job_idempotency_key(run_id, 2, 3) == f"{run_id}:shot2:speech:gen3"

def test_refresh_prior_round_shot_resets_audio(session):
    # 造 approved 镜，带 audio_status=ready 与假 audio_asset_id
    # get_or_create_shots 同一 shot_number → pending 且 audio pending、asset 清空
```

- [ ] **Step 2: 跑测试确认失败**

```bash
pytest tests/test_audio_dialogue.py tests/test_shot_domain_services.py::test_speech_job_idempotency_key tests/test_shot_domain_services.py::test_refresh_prior_round_shot_resets_audio -v
```

Expected: FAIL

- [ ] **Step 3: 实现并接 `build_progress`**

读取 dialogue Artifact：节点侧用 `state["dialogue_artifact_id"]` + `get_artifact`，且 `status != SUPERSEDED`；解析函数只吃 JSON。

- [ ] **Step 4: 跑测试确认通过**

```bash
pytest tests/test_audio_dialogue.py tests/test_shot_domain_services.py -v
```

Expected: PASS（含原有 media key 拒绝 `"audio"`）

- [ ] **Step 5: Commit**

```bash
git commit -m "feat: 按镜对白解析、speech 幂等键与物化重置声音"
```

---

### 任务 4：Audio Provider 与独立并发闸

**Files:**
- Create: `src/ai_video/audio/__init__.py`
- Create: `src/ai_video/audio/concurrency.py`（从 `media/concurrency.py` 复制结构，类名 `AudioConcurrencyGate`，读 `audio_max_concurrency`）
- Create: `src/ai_video/audio/providers/base.py`
- Create: `src/ai_video/audio/providers/mock.py`
- Create: `src/ai_video/audio/providers/http_adapter.py`
- Create: `src/ai_video/audio/runtime.py`
- Test: `tests/test_audio_runtime.py`、`tests/test_audio_concurrency.py`

**Interfaces:**

```python
class AudioProvider(Protocol):
    def submit_speech(self, *, text: str, output_path: Path) -> str: ...
    def poll(self, *, provider_task_id: str) -> Literal["running", "succeeded", "failed"]: ...

def get_audio_provider() -> AudioProvider: ...
def get_audio_concurrency_gate() -> AudioConcurrencyGate: ...
def reset_audio_concurrency_gate() -> None: ...
```

- mock：写入 **最小合法 WAV**（44 字节 header + 若干静音帧即可），`poll` 恒 `succeeded`。不要只写纯文本：切片 F 的 FFmpeg 会踩坑。
- real：对标 `HttpMediaProvider`：缺 `AUDIO_API_KEY` / `AUDIO_API_BASE_URL` raise 明确错误；POST JSON `{model, text}`；5xx 有限重试，4xx 不重试。
- 闸只包 **submit**，poll 不占槽。
- `@pytest.mark.audio` 真 TTS 用例默认 skip；`pyproject.toml` markers 增加 `audio: 真 TTS Provider。默认跳过，需 AUDIO_MODE=real 且配置 AUDIO_API_*。`

- [ ] **Step 1: 写失败测试**（mock 写 WAV、real 缺 Key、闸与 media 闸不是同一对象、`AUDIO_MAX_CONCURRENCY=1` 时 `limit==1`）

- [ ] **Step 2: 跑测失败 → 实现 → 跑通**

```bash
pytest tests/test_audio_runtime.py tests/test_audio_concurrency.py -v
```

- [ ] **Step 3: Commit**

```bash
git commit -m "feat: mock/real 语音 Provider 与独立音频并发闸"
```

---

### 任务 5：audio_branch 子图接入主图

**Files:**
- Modify: `src/ai_video/workflow/state.py`
- Modify: `src/ai_video/workflow/graph.py`
- Modify: `src/ai_video/workflow/nodes.py`
- Test: `tests/test_workflow_unit.py`

**Interfaces:**
- `GraphState` 增加：`audio_results: NotRequired[Annotated[list[dict[str, str]], operator.add]]`；分支局部 `speech_job_id`、`audio_asset_id`、`audio_generation`、`audio_failed`、`audio_failure_reason`、`dialogue_text`；retry：`retry_audio_shot_id`、`retry_audio_shot_number`、`retry_audio_generation`（父图通道，勿与分支局部抢名）
- `class AudioBranchOutput(TypedDict): audio_results: Annotated[list[dict[str, str]], operator.add]`
- **禁止**让 `audio_branch` 回写 `shot_id` / `shot_results` / `shot_failed` 到父图
- `join_shots` 继续只读 `shot_results` + 视觉 `Shot.status`。**禁止**把 `audio_failed` 算进 `partial_failed`
- 声音节点 **禁止** `_sync_run_status`

节点（均在 `WorkflowNodes`）：

```text
resolve_dialogue_text
  → 无文本：mark skipped，返回 audio_skipped（分支结束）
  → 有文本：写入 dialogue_text，audio_status=generating
submit_speech_job   # 先落 Job，再闸内 provider.submit_speech
await_speech_job    # poll；成功 bind Asset MediaType.AUDIO，audio_ready
fail_audio_branch   # 只 mark audio_status=failed；Shot.status 不动
audio_branch_done   # audio_results += {shot_id, status: ready|skipped}
join_audio          # 按 audio_results：全 ready/skipped → 事件 audio_ready
                    # 存在 failed → 事件 audio_partial_failed
                    # 不调用 set_run_stage
```

`graph.py`：

```python
def build_audio_branch_send(..., audio_generation: int = 0) -> Send:
    return Send("audio_branch", {
        "project_id": ...,
        "workflow_run_id": ...,
        "dialogue_artifact_id": state.get("dialogue_artifact_id", ""),
        "shot_id": ...,
        "shot_number": ...,
        "audio_generation": audio_generation,
    })

def route_materialized_shots(state) -> list[Send] | str:
    # 每镜两条 Send：shot_branch + audio_branch
    # 空 shot_ids → END
    # 若任务 1 失败：改为只 Send audio_branch；join_audio 后再 Send shot_branch
```

子图编译对标 `_build_shot_branch`：`StateGraph(GraphState, output_schema=AudioBranchOutput)`。

条件边 path map 必须包含 `"audio_branch"`，否则 Send 会被丢。

边：

```text
materialize_all_shots -cond-> shot_branch | audio_branch | END
shot_branch -> join_shots -> END
audio_branch -> join_audio -> END
prepare_shot_retry 仍只 Send shot_branch（视觉 retry 不重跑 TTS）
```

`join_audio` 幂等：已有 `audio_ready` 或 `audio_partial_failed` 事件则空操作，避免 retry 重复刷事件语义（retry 可写 `audio_retry_started` + 该镜新 `audio_ready`）。

- [ ] **Step 1: 单元测试**
  - `test_happy_path_shots_approved`：内容通过后、**镜头审之前**，两镜 `audio_status=ready`（mock 默认两段对白都有文本），progress 汇总 `ready`，Run 仍 `awaiting_shot_review`
  - 一镜 `dialogue_ref=""`：该镜 `skipped`，另一镜 `ready`，汇总仍 `ready`
  - 注入 speech poll failed：该镜 `audio_status=failed`，`Shot.status` 仍可到 `awaiting_review`/`approved`；全部视觉通过后 Run=`shots_approved`（**不是** `partial_failed`）
  - `join_shots` 节点列表仍在；图含 `audio_branch`、`join_audio`；无 `audio-reviews` 节点

- [ ] **Step 2: 实现节点**（submit/await 分节点、先落 Job，对标 `_submit_media_job`，但：
  - `job_type="speech"`
  - `speech_job_idempotency_key`
  - `get_audio_concurrency_gate()`
  - `get_audio_provider()` 缓存在 `self._cached_audio_provider`
  - 输出路径 `storage_root / project_id / "audio" / f"{job_id}.wav"`
  - 失败只 `mark_shot_audio(..., FAILED)`
）

- [ ] **Step 3: 跑**

```bash
pytest tests/test_workflow_unit.py -v
```

Expected: PASS（含原视觉用例）

- [ ] **Step 4: Commit**

```bash
git commit -m "feat: 内容通过后并行 fan-out 按镜 audio_branch 子图"
```

---

### 任务 6：`POST /shots/{id}/audio-retry`

**Files:**
- Modify: `src/ai_video/api/routes.py`
- Modify: `src/ai_video/workflow/graph.py`（导出 `compile_audio_branch(nodes)` 供 API 使用；或 `build_graph` 把子图挂在 app.state——选定如下）
- Test: `tests/test_api_integration.py`

**选定实现（避开 D 的 retry checkpoint 坑）：**

1. `audio_status != failed` → 409「只有失败的声音可以重试」
2. 找到该镜 speech Job 所属的 **当前项目最新 Run**（与视觉 retry 一样：最新 Run 对不上 → 409）
3. **不要** `update_state(as_node="prepare_shot_retry"|"prepare_audio_retry")`
4. `mark_shot_audio(shot, GENERATING, audio_asset_id=None)`；`audio_generation = max(existing speech gens)+1`
5. 用 **同一** `PostgresSaver` 编译出的 audio 子图（`build_graph` 时把 `audio_branch` 编译函数抽成 `compile_audio_branch(nodes)`），`invoke`：

```python
retry_config = {"configurable": {"thread_id": f"{run.thread_id}:audio-retry:{shot.id}:{generation}"}}
audio_graph.invoke({
    "project_id": str(project_id),
    "workflow_run_id": str(run.id),
    "dialogue_artifact_id": str(dialogue_id),
    "shot_id": str(shot.id),
    "shot_number": shot.shot_number,
    "audio_generation": generation,
}, config=retry_config, version="v2")
```

独立 `thread_id` 保证父图镜头 interrupt 不被碰。幂等键仍含 **同一** `workflow_run_id`，内容 redo 后的新 run 自然不会复用旧 speech Job。

6. invoke 失败：把该镜 `audio_status` 收回 `failed`，**不**改 Run 视觉状态，返回 500
7. 成功：该镜 `ready` 或（对白已空）`skipped`；视觉 `shots_approved` 保持

从父图 state 取 `dialogue_artifact_id`：`graph.get_state(_graph_config(run.thread_id)).values["dialogue_artifact_id"]`；若空则 409。

- [ ] **Step 1: 集成测试**（可先写再实现）
  - 非 failed → 409
  - TTS 失败后视觉仍能 `shot-reviews` 全部通过 → `shots_approved`；然后 `audio-retry` → 该镜 `ready`；progress 汇总变为 `ready`；事件含 `audio_partial_failed` 与后续该镜成功
  - retry 期间 Run 状态不得变成 `failed` / 不得从 `shots_approved` 降级

- [ ] **Step 2: 实现路由** `POST /api/v1/shots/{shot_id}/audio-retry`

- [ ] **Step 3: Commit**

```bash
git commit -m "feat: 仅 failed 镜可 audio-retry，不触碰镜头 interrupt"
```

---

### 任务 7：API 集成验收（规格 7.1）+ 文档

**Files:**
- Modify: `tests/test_api_integration.py`
- Modify: `README.md`
- Modify: `pyproject.toml`（若任务 4 未加 marker）

**必须覆盖：**

1. **Happy：** 默认 mock 两镜都有对白 → 两镜 audio Asset `media_type=audio` 且 `audio_status=ready`；视觉 `shots_approved`；`progress.audio_status=="ready"`；speech 幂等键含 `:speech:gen`
2. **并行：** `_approve_content` 之后、任何 `shot-reviews` 之前，声音已 `ready`/`skipped`；`status==awaiting_shot_review`（声音不阻塞镜头审）
3. **失败隔离：** monkeypatch AudioProvider poll/submit 让镜 2 失败 → 镜 2 `audio_status=failed`，镜 1 `ready`；两镜视觉通过 → **`shots_approved` 不是 `partial_failed`**；`POST audio-retry` 后镜 2 `ready`
4. **空对白：** monkeypatch storyboard 镜 2 `dialogue_ref=None`（或 dialogue 对应 text 空）→ `skipped`，无 speech Job
5. **回归：** `shot-reviews` 必填 `shot_id`；错关口 409；视觉 Job 失败仍 `partial_failed`；`Command(resume={interrupt.id: ...})` 行为不变
6. `@pytest.mark.audio` 真 TTS 默认 skip（检查 `AUDIO_MODE` 进程环境变量，对标 media）

README 增加「声音配置」小节：并行挂点、`audio_status` 与视觉终态解耦、`AUDIO_*`、`audio-retry`。流程一行补上「内容总审后并行 TTS」。**不要**把成功终态写成声音相关值。

- [ ] **Step 1: 写/改测试并跑红**
- [ ] **Step 2: 补齐缺口**
- [ ] **Step 3: 全量**

```bash
pytest tests -q --basetemp tests/.tmp-pytest
```

Expected: 全绿；1 个 media skip + 1 个 audio skip（若加了真 TTS 测）

- [ ] **Step 4: Commit**

```bash
git commit -m "test: 按镜声音闭环验收；文档说明与视觉终态解耦"
```

---

## 自检（对照规格）

| 规格项 | 任务 |
|---|---|
| 内容 approve 后并行 fan-out 视觉+声音 | 1, 5 |
| 不把 TTS 串在 `shots_approved` 之后 | 1 降级条款 + 5 |
| 按镜 speech Job/Asset | 5 |
| 无对白 `audio_skipped` | 3, 5, 7 |
| 无声音人工审 / 无 audio-reviews | 5, 6, 7 |
| 视觉终态不变；声音用 `audio_status` | 2, 5, 7 |
| 失败不降级视觉终态 | 5, 6, 7 |
| `AUDIO_MODE=mock`；独立并发 | 2, 4 |
| `POST .../audio-retry` 仅 failed | 6 |
| progress 汇总 + 每镜声音字段 | 2, 3, 7 |
| 新 run 新幂等键；物化重置声音字段 | 3, 6 |
| `@pytest.mark.audio` 默认 skip | 4, 7 |
| 无前端 / FFmpeg / Redis | 全局 |
| D 的 LastValue / interrupt id / Run 锁 / 物化复用 | 全局坑表 + 5/6 |

占位符扫描：无 TBD；降级路径有具体接线。类型名：`AudioStatus`、`speech_job_idempotency_key`、`audio_branch`、`join_audio` 前后一致。
