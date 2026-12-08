# 切片 F：成片合成 Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** 视觉全部 `approved` 且每镜声音 `ready`/`skipped` 时合成一条成片；汇合后自动试一次，未齐则 `POST /compose`；成功终态 `composed`。

**Architecture:** 领域函数 `compose_if_ready` 同时给 `join_shots`（仅视觉成功分支，写完 `shots_approved` 之后）和 `POST /compose` 用。无合成子图、无 interrupt。齐套只读 Shot 行。失败保持 `shots_approved`。

**Tech Stack:** 现有 FastAPI + LangGraph + Postgres；默认 `COMPOSE_MODE=mock`；可选本机 `ffmpeg`。

## Global Constraints

- 规格：`docs/superpowers/specs/2026-12-08-ai-video-compose-slice-design.md`（已批准）
- 齐套：全部物化镜 `Shot.status==approved` 且 `audio_status∈{ready,skipped}`；`ready` 要有 `audio_asset_id`，`approved` 要有 `approved_video_asset_id`
- `partial_failed` 不成片
- 成功 `composed` + 事件 `compose_succeeded`；失败保持 `shots_approved` + `composition_status=failed` + 事件 `compose_failed`
- 自动试一次声音未齐：不写 `compose_failed`
- POST 声音未齐或视觉不是 `shots_approved` → 409
- 合成业务失败 HTTP **200** + body 失败；进程崩溃 500
- 已 `composed`：再 POST 成片与 `POST /runs` 均 409
- `shots_approved` 时也禁止 `POST /runs`（规格字面；D 代码目前只拦 `partial_failed`，本切片一并拦住）
- 默认 `COMPOSE_MODE=mock`；`FFMPEG_PATH=ffmpeg`
- 不读 `audio_ready` 事件；skipped 按 `duration_seconds` 补静音，缺时长则该镜音轨 0
- 无前端、无成片审、无 Redis、不改内容链/镜头审/audio-retry 语义
- 中文文档；代码标识符英文；TDD；DB `127.0.0.1`
- 执行用 git worktree `feat/compose-slice-f`；**批准本 plan 前不写业务代码**

### 现测会红（必须改断言，不是可选）

默认 mock 两镜都有对白，汇合后声音通常已齐。现有 Happy 路径断言终态 `shots_approved` 的测试（`tests/test_workflow_unit.py` 的 `test_happy_path_shots_approved`、`tests/test_api_integration.py` 里审完两镜后的 status）在自动合成成功后应变为 **`composed`**，并仍保留事件 `shots_approved`。TTS 失败那条仍断言 `shots_approved` 且无 composition Asset。

`join_shots` 若已是 `SHOTS_APPROVED`/`PARTIAL_FAILED` 会空返回。合成成功后必须把 **`COMPOSED` 也列入空返回**，否则二次汇合会把已成片 Run 判失败。

---

## File Structure

```text
src/ai_video/
  config.py                         # COMPOSE_MODE, FFMPEG_PATH
  domain/enums.py                   # COMPOSED；MediaType.COMPOSITION
  domain/schemas.py                 # ProgressRead 合成字段；ComposeResult
  domain/services.py                # 门槛、幂等键、compose_if_ready、progress、拦截新 Run
  compose/
    runtime.py                      # get_composer()
    mock.py
    ffmpeg.py
  workflow/nodes.py                 # join_shots 成功后调用 compose_if_ready
  api/routes.py                     # POST /projects/{id}/compose
tests/
  test_compose_enums_config.py
  test_compose_gate.py
  test_compose_runtime.py
  test_api_integration.py           # 规格 6.1
  test_workflow_unit.py             # Happy 终态 composed
README.md / .env.example / pyproject.toml
```

---

### 任务 1：枚举、配置、progress 字段、拦截新 Run

**Files:**
- Modify: `src/ai_video/domain/enums.py`
- Modify: `src/ai_video/config.py`
- Modify: `src/ai_video/domain/schemas.py`
- Modify: `src/ai_video/domain/services.py`（`TERMINAL_RUN_STATUSES` 加 `COMPOSED`；`start_run` 在 `partial_failed` 之外，对 `shots_approved`/`composed` 也 拒绝）
- Modify: `src/ai_video/api/routes.py`（`post_run` 映射新错误为 409）
- Modify: `.env.example`
- Test: `tests/test_compose_enums_config.py`；扩展 `tests/test_shot_domain_services.py` 或 API 单测新开 Run

**Produces:**
- `ProjectStatus.COMPOSED = "composed"`，`WorkflowRunStatus.COMPOSED = "composed"`
- `MediaType.COMPOSITION = "composition"`
- `Settings.compose_mode: Literal["mock","ffmpeg"] = "mock"`，`ffmpeg_path: str = "ffmpeg"`
- `ProgressRead.composition_status: str = "idle"`，`composition_asset_id: uuid.UUID | None = None`
- `start_run`：项目状态 ∈ `{shots_approved, composed}` → 专用错误（如 `TerminalProjectBlocksNewRunError`），API 409

- [ ] **Step 1: 写失败测试**（枚举值、Settings 默认、Progress 字段、`start_run` 在 shots_approved/composed 上抛错）
- [ ] **Step 2: pytest 确认失败**
- [ ] **Step 3: 最小实现**
- [ ] **Step 4: pytest 通过**
- [ ] **Step 5: Commit** `feat: 成片枚举、配置与禁止在终态新开运行`

---

### 任务 2：齐套门槛、幂等键、progress 汇总

**Files:**
- Modify: `src/ai_video/domain/services.py`
- Test: `tests/test_compose_gate.py`

**Produces:**

```python
def compose_job_idempotency_key(workflow_run_id: uuid.UUID, generation: int) -> str:
    return f"{workflow_run_id}:compose:gen{generation}"

def shots_ready_for_compose(shots: list[Shot]) -> bool:
    """空列表 False。每镜 approved + audio ready|skipped；
    approved 必须有 approved_video_asset_id；ready 必须有 audio_asset_id。"""

def next_compose_generation(session, workflow_run_id) -> int:
    """已有 compose Job 的最大 gen+1，没有则为 0。从幂等键解析 :gen{n}。"""

def summarize_composition_status(session, project_id, run) -> tuple[str, uuid.UUID | None]:
    """有 MediaType.COMPOSITION 且关联成功 compose Job → ("ready", asset_id)
    否则若最近 compose Job FAILED 或最近事件 compose_failed → ("failed", None)
    否则 ("idle", None)。不要用 audio 事件。"""
```

`build_progress` 填 `composition_status` / `composition_asset_id`。

- [ ] **Step 1–5: TDD 后提交** `feat: 成片齐套门槛、幂等键与 progress 汇总`

---

### 任务 3：mock / ffmpeg 合成器

**Files:**
- Create: `src/ai_video/compose/__init__.py`
- Create: `src/ai_video/compose/mock.py`（写占位 mp4 字节）
- Create: `src/ai_video/compose/ffmpeg.py`（`subprocess` 调 `FFMPEG_PATH`；缺文件 raise 明确中文错误；按镜：`ffmpeg -i video -i audio_or_anullsrc -t duration` 再 concat）
- Create: `src/ai_video/compose/runtime.py` → `get_composer()`
- Test: `tests/test_compose_runtime.py`
- Modify: `pyproject.toml` markers 增加 `compose: 真 FFmpeg。默认跳过，需 COMPOSE_MODE=ffmpeg 且本机 FFMPEG_PATH 可用。`

**Interfaces:**

```python
class Composer(Protocol):
    def compose(
        self,
        *,
        shots: list[dict],  # shot_number, video_uri, audio_uri|None, duration_seconds|None, audio_skipped: bool
        output_path: Path,
    ) -> None: ...
```

`skipped` 或 `audio_uri is None`：该镜用静音，时长 `duration_seconds`，缺或 ≤0 则 0。

真 FFmpeg 测试默认 `pytest.skip`，除非进程环境 `COMPOSE_MODE=ffmpeg`。

- [ ] **TDD 后提交** `feat: mock/ffmpeg 成片合成器`

---

### 任务 4：`compose_if_ready` + `join_shots` 挂钩

**Files:**
- Modify: `src/ai_video/domain/services.py` 实现 `compose_if_ready`
- Modify: `src/ai_video/workflow/nodes.py` 的 `join_shots`
- Test: `tests/test_compose_gate.py`、`tests/test_workflow_unit.py`

**Produces:**

```python
@dataclass
class ComposeAttempt:
    performed: bool          # 是否真正跑了合成器
    succeeded: bool
    skipped_unready: bool    # 门槛未过，自动路径静默
    asset_id: uuid.UUID | None
    error: str | None

def compose_if_ready(
    session,
    *,
    project_id,
    workflow_run_id,
    shot_ids: list[uuid.UUID],
    storage_root: Path,
    require_ready: bool,  # False=自动（未齐 return skipped_unready）；True=POST（未齐 raise ComposeNotReadyError）
) -> ComposeAttempt: ...
```

行为：
1. 已 `composed` → POST 侧由路由 409；自动路径若 `join_shots` 因 COMPOSED 早退则不会进来
2. `require_ready=False` 且门槛失败 → `skipped_unready=True`，不写 `compose_failed`，不改状态
3. 门槛过：落 compose Job（幂等键 gen），调 composer，成功则 Asset `composition`、Job succeeded、`set_run_stage(..., COMPOSED)`、事件 `compose_succeeded`
4. composer 抛错：Job failed、事件 `compose_failed`、**保持 `shots_approved`**（若还不是则先保证是）

`join_shots`：
- 早退集合加上 `COMPOSED`
- 在写入 `SHOTS_APPROVED` 并 `shots_approved` 事件之后，**同一 session** 调 `compose_if_ready(..., require_ready=False)`
- `PARTIAL_FAILED` 分支不调用

图边保持 `join_shots → END`，不要加合成子图。

Happy 单测：两镜全过 → Run `composed`，仍有事件 `shots_approved` 与 `compose_succeeded`。

TTS 失败单测：仍 `shots_approved`，无 composition Asset。

- [ ] **TDD 后提交** `feat: 视觉汇合成功后自动试成片`

---

### 任务 5：`POST /projects/{id}/compose`

**Files:**
- Modify: `src/ai_video/api/routes.py`
- Modify: `src/ai_video/domain/schemas.py`（响应模型）
- Test: `tests/test_api_integration.py`

**路由逻辑：**
1. 最新 Run 状态不是 `shots_approved` → 409（含 `composed` / `partial_failed` / 进行中）
2. `compose_if_ready(..., require_ready=True)`  
   - `ComposeNotReadyError` → 409  
   - `succeeded` → 200 `{composition_asset_id, run_status: composed}`  
   - 执行失败 → **200** `{status: failed, run_status: shots_approved}`  
3. 未捕获异常 → 500，尽量保持 `shots_approved`

不要 `graph.invoke` 重跑主图。

- [ ] **TDD 后提交** `feat: POST compose 补跑成片`

---

### 任务 6：规格 6.1 集成 + 文档

**Files:**
- Modify: `tests/test_api_integration.py`
- Modify: `README.md`（中文：成片门槛、`composed`、失败不降级视觉、`COMPOSE_*`；成功终态在声音齐且合成成功时是 `composed`）
- Modify: `.env.example`（若任务 1 未写全）

必须：
1. Happy 自动 `composed` + composition Asset + `:compose:gen`
2. TTS 先失败 → `shots_approved` 无成片 → audio-retry → POST compose → `composed`
3. `partial_failed` 自动与 POST 都不能成片
4. monkeypatch composer 失败 → `shots_approved` + `composition_status=failed` + HTTP 200 失败体；再 POST 成功（gen 递增）
5. 回归镜头审 / 待审 audio-retry / 关口 409
6. `@pytest.mark.compose` 默认 skip

```bash
pytest tests -q --basetemp tests/.tmp-pytest
```

Expected: 全绿；media/audio/compose skip 各至少 1。

- [ ] **提交** `test: 成片闭环验收；文档说明 composed 终态`

---

## 自检

| 规格项 | 任务 |
|---|---|
| 自动试一次 / POST 同一函数 | 4, 5 |
| 只读 Shot 行 | 2, 4 |
| `partial_failed` 不成片 | 4, 6 |
| `composed` / 失败保持 `shots_approved` | 4, 5, 6 |
| 业务失败 200 | 5, 6 |
| mock 默认 / ffmpeg 标记 skip | 1, 3, 6 |
| 无子图无 interrupt 无前端 | 4, 5 |
| 现 Happy 断言迁移 | 4, 6 |
