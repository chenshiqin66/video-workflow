# 切片 C：单镜头媒体闭环 Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** 内容总审通过后，在同一主图上完成 storyboard 第 1 镜的媒体闭环（Shot → first_frame Slot → 图 Job/Asset → 视频提示词 → 视频 Job/Asset → 镜头审），终态 `shot_approved`。

**Architecture:** 主图在 `await_content_review` approve 后写入内容链 `approved` 与 `content_approved` 事件，然后续接媒体段节点；进程内 Media Provider（默认 mock）；镜头审独立 API；submit/await 分节点 + Job 幂等键。

**Tech Stack:** 现有 FastAPI + LangGraph + Postgres；可选 `httpx` 真媒体适配器；测试默认 mock。

## Global Constraints

- 严格遵循 `docs/superpowers/specs/2026-12-08-ai-video-shot-media-slice-design.md`
- 默认 `MEDIA_MODE=mock`；`real` 需 `IMAGE_*` / `VIDEO_*`
- 仅第 1 个 storyboard shot；仅 1 个必需 `first_frame` Slot
- 镜头 reject 时 `redo_from` ∈ `first_frame`|`video`，否则 HTTP 422
- 内容审与镜头审分流；错关口 409
- 成功终态 `shot_approved`（可保留 `content_approved` 事件，但项目/Run 不再以 `content_approved` 为成功终态）
- 无上传 UI、无多镜编排、无 Redis Worker、无 TTS/FFmpeg/前端
- 中文文档与用户沟通；代码标识符英文
- TDD；Windows 下 DB 主机用 `127.0.0.1`
- 幂等键：`{workflow_run_id}:shot1:image:gen{n}` / `{workflow_run_id}:shot1:video:gen{n}`

---

## File Structure

```text
src/ai_video/
  config.py                         # MEDIA_MODE + IMAGE_* + VIDEO_*
  domain/enums.py                   # shot_approved、awaiting_shot_review、Shot/Slot/Asset 枚举、VIDEO_PROMPT
  domain/models.py                  # Shot、ReferenceSlot、Asset
  domain/schemas.py                 # Shot/Slot/Asset Read；ShotReviewCreate
  domain/services.py                # shot/slot/asset/job 服务；ACTIVE 含 awaiting_shot_review
  media/
    __init__.py
    providers/base.py               # Protocol
    providers/mock.py
    providers/http_adapter.py       # real 单一 HTTP 适配器
    runtime.py                      # get_media_provider；submit/poll 封装
    prompts.py                      # build_video_prompt（默认 mock）
  workflow/
    state.py                        # shot/slot/job/asset ids + media generations
    nodes.py                        # 媒体段节点；改写 content approve 续接
    graph.py                        # 重接线至 mark_shot_approved
  api/routes.py                     # shots/slots/assets/shot-reviews
tests/
  test_shot_enums_config.py
  test_shot_models.py
  test_media_runtime.py
  test_shot_domain_services.py
  test_workflow_unit.py             # 改写
  test_api_integration.py           # 改写
README.md / .env.example
```

---

### 任务 1：枚举、配置与 ShotReview schema

**Files:**
- Modify: `src/ai_video/domain/enums.py`
- Modify: `src/ai_video/config.py`
- Modify: `src/ai_video/domain/schemas.py`
- Modify: `.env.example`
- Test: `tests/test_shot_enums_config.py`

**Interfaces:**
- Produces: `ProjectStatus.AWAITING_SHOT_REVIEW`、`ProjectStatus.SHOT_APPROVED`
- Produces: `WorkflowRunStatus.AWAITING_SHOT_REVIEW`、`WorkflowRunStatus.SHOT_APPROVED`
- Produces: `ArtifactType.VIDEO_PROMPT`（可选 `IMAGE_PROMPT`，本切片可不建主路径）
- Produces: `ShotStatus`：`pending` | `generating` | `awaiting_review` | `approved` | `rejected`
- Produces: `ReferenceSlotStatus`：`missing` | `generating` | `ready` | `failed`
- Produces: `MediaType`：`image` | `video`
- Produces: `Settings.media_mode` (`mock`|`real`)，`image_api_key/base_url/model`，`video_api_key/base_url/model`
- Produces: `ShotReviewCreate`：同 `ReviewCreate` 结构，但 `redo_from` 仅允许 `first_frame`|`video`；reject 必填

- [ ] **Step 1: 写失败测试**

```python
# tests/test_shot_enums_config.py
import pytest
from pydantic import ValidationError

from ai_video.config import Settings
from ai_video.domain.enums import (
    ArtifactType,
    ProjectStatus,
    ReferenceSlotStatus,
    ShotStatus,
    WorkflowRunStatus,
)
from ai_video.domain.schemas import ShotReviewCreate


def test_shot_terminal_statuses_exist():
    assert ProjectStatus.SHOT_APPROVED.value == "shot_approved"
    assert WorkflowRunStatus.AWAITING_SHOT_REVIEW.value == "awaiting_shot_review"
    assert ArtifactType.VIDEO_PROMPT.value == "video_prompt"
    assert ShotStatus.AWAITING_REVIEW.value == "awaiting_review"
    assert ReferenceSlotStatus.READY.value == "ready"


def test_shot_review_reject_requires_redo_from():
    with pytest.raises(ValidationError):
        ShotReviewCreate(decision="reject", comment="x", redo_from=None)


def test_shot_review_rejects_content_redo_from():
    with pytest.raises(ValidationError):
        ShotReviewCreate(decision="reject", comment="x", redo_from="storyboard")


def test_settings_default_media_mock():
    s = Settings()
    assert s.media_mode == "mock"
```

- [ ] **Step 2: 运行确认失败**

Run: `pytest tests/test_shot_enums_config.py -v`  
Expected: FAIL（缺枚举/schema/配置）

- [ ] **Step 3: 最小实现**

`enums.py` 增加上述成员。保留 `CONTENT_APPROVED`（事件/中间标记可用），但成功终态以 `SHOT_APPROVED` 为准。

`config.py`：

```python
media_mode: Literal["mock", "real"] = "mock"
image_api_key: str = ""
image_api_base_url: str = ""
image_api_model: str = ""
video_api_key: str = ""
video_api_base_url: str = ""
video_api_model: str = ""
```

`.env.example` 追加：

```env
MEDIA_MODE=mock
IMAGE_API_KEY=
IMAGE_API_BASE_URL=
IMAGE_API_MODEL=
VIDEO_API_KEY=
VIDEO_API_BASE_URL=
VIDEO_API_MODEL=
```

`schemas.py` 增加 `ShotReviewCreate`（`model_validator` 校验 `first_frame`|`video`）。

- [ ] **Step 4: 测试通过并提交**

```bash
pytest tests/test_shot_enums_config.py -v
git add src/ai_video/domain/enums.py src/ai_video/config.py src/ai_video/domain/schemas.py .env.example tests/test_shot_enums_config.py
git commit -m "feat: 扩展镜头媒体枚举、MEDIA 配置与 shot-review schema"
```

---

### 任务 2：Shot / ReferenceSlot / Asset 模型与 Read schema

**Files:**
- Modify: `src/ai_video/domain/models.py`
- Modify: `src/ai_video/domain/schemas.py`
- Modify: `src/ai_video/domain/__init__.py`（若导出模型）
- Test: `tests/test_shot_models.py`

**Interfaces:**
- Produces ORM:

```python
class Shot(Base):
    __tablename__ = "shots"
    id: UUID PK
    project_id: FK projects
    shot_number: int  # 本切片固定 1
    duration_seconds: float | None
    visual_description: str | None
    dialogue_ref: str | None
    status: ShotStatus
    approved_video_asset_id: UUID | None
    sort_order: int
    created_at / updated_at

class ReferenceSlot(Base):
    __tablename__ = "reference_slots"
    id: UUID PK
    project_id: FK
    shot_id: FK shots
    slot_type: str  # "first_frame"
    required: bool  # True
    status: ReferenceSlotStatus
    selected_asset_id: UUID | None
    generation_prompt_artifact_id: UUID | None
    created_at / updated_at

class Asset(Base):
    __tablename__ = "assets"
    id: UUID PK
    project_id: FK
    media_type: MediaType  # image|video
    storage_uri: str
    mime_type: str | None
    width: int | None
    height: int | None
    duration_seconds: float | None
    created_by_job_id: UUID | None  # FK generation_jobs 可空
    created_at
```

- Produces: `ShotRead`、`ReferenceSlotRead`、`AssetRead`
- `create_all` 随应用启动已有模式即可（与 A/B 一致，无独立迁移工具）

- [ ] **Step 1: 失败测试** — 能构造并 flush Shot/Slot/Asset；`ShotRead.model_validate` 通过

```python
# tests/test_shot_models.py
from ai_video.db import SessionLocal, Base, engine
from ai_video.domain.enums import MediaType, ReferenceSlotStatus, ShotStatus
from ai_video.domain.models import Asset, Project, ReferenceSlot, Shot
from ai_video.domain.schemas import AssetRead, ReferenceSlotRead, ShotRead


def test_shot_slot_asset_persist():
    Base.metadata.create_all(bind=engine)
    with SessionLocal() as session:
        project = Project(title="t", source_prompt="p")
        session.add(project)
        session.flush()
        shot = Shot(
            project_id=project.id,
            shot_number=1,
            visual_description="晨光中的猫",
            duration_seconds=3.0,
            status=ShotStatus.PENDING,
            sort_order=1,
        )
        session.add(shot)
        session.flush()
        slot = ReferenceSlot(
            project_id=project.id,
            shot_id=shot.id,
            slot_type="first_frame",
            required=True,
            status=ReferenceSlotStatus.MISSING,
        )
        asset = Asset(
            project_id=project.id,
            media_type=MediaType.IMAGE,
            storage_uri="storage/x.png",
        )
        session.add_all([slot, asset])
        session.commit()
        assert ShotRead.model_validate(shot).shot_number == 1
        assert ReferenceSlotRead.model_validate(slot).slot_type == "first_frame"
        assert AssetRead.model_validate(asset).media_type == MediaType.IMAGE
```

- [ ] **Step 2–4: 实现模型与 schema，测试绿，提交**

```bash
git commit -m "feat: 添加 Shot、ReferenceSlot、Asset 模型"
```

---

### 任务 3：Media Provider + video_prompt builder

**Files:**
- Create: `src/ai_video/media/__init__.py`
- Create: `src/ai_video/media/providers/base.py`
- Create: `src/ai_video/media/providers/mock.py`
- Create: `src/ai_video/media/providers/http_adapter.py`
- Create: `src/ai_video/media/runtime.py`
- Create: `src/ai_video/media/prompts.py`
- Test: `tests/test_media_runtime.py`

**Interfaces:**

```python
class MediaProvider(Protocol):
    def submit_image(self, *, prompt: str, output_path: Path) -> str:
        """返回 provider_task_id；mock 可立即写文件。"""
        ...

    def submit_video(
        self, *, prompt: str, first_frame_uri: str, output_path: Path
    ) -> str: ...

    def poll(self, *, provider_task_id: str) -> Literal["running", "succeeded", "failed"]:
        ...


def get_media_provider() -> MediaProvider: ...

def build_video_prompt(
    *,
    shot: dict,
    first_frame_uri: str,
    storyboard_shot: dict,
    revision_note: str | None = None,
) -> dict:
    """返回 {schema_version:'1', prompt:str, ...}；默认 mock，不强制真 LLM。"""
```

行为：
- mock：写占位文件到 `output_path`，`poll` 恒 `succeeded`
- real：`httpx` POST 到配置的 base URL；缺 Key 抛明确 `RuntimeError`；5xx 有限退避（最多 2 次重试）后失败
- `get_media_provider()` 按 `MEDIA_MODE` 切换

- [ ] **Step 1: 测试**

```python
def test_mock_provider_writes_image(tmp_path):
    from ai_video.media.providers.mock import MockMediaProvider
    p = MockMediaProvider()
    out = tmp_path / "a.png"
    task_id = p.submit_image(prompt="cat", output_path=out)
    assert out.exists()
    assert p.poll(provider_task_id=task_id) == "succeeded"


def test_build_video_prompt_schema():
    from ai_video.media.prompts import build_video_prompt
    data = build_video_prompt(
        shot={"shot_number": 1},
        first_frame_uri="file://x",
        storyboard_shot={"visual_description": "猫走路"},
    )
    assert data["schema_version"] == "1"
    assert "prompt" in data


def test_real_provider_requires_key(monkeypatch):
    monkeypatch.setenv("MEDIA_MODE", "real")
    # 清 settings cache 后 get_media_provider / submit 应报缺 Key
```

- [ ] **Step 2: 实现**

- [ ] **Step 3: 提交**

```bash
git commit -m "feat: 实现可切换 mock/real 的 Media Provider 与视频提示词"
```

---

### 任务 4：领域服务 — Shot/Slot/Asset/Job 与活动状态

**Files:**
- Modify: `src/ai_video/domain/services.py`
- Modify: `src/ai_video/domain/schemas.py`（`ProgressRead` 可选增加 shots 字段；若不加则 API 单独列表即可）
- Test: `tests/test_shot_domain_services.py`

**Interfaces:**
- `ACTIVE_RUN_STATUSES` 增加 `AWAITING_SHOT_REVIEW`
- `set_run_stage`：`SHOT_APPROVED` / `FAILED` 等写 `finished_at`；`CONTENT_APPROVED` 若仍被调用也应写 finished——但主路径 approve 内容后应保持 `RUNNING`，不要进 `CONTENT_APPROVED` 终态
- `media_job_idempotency_key(workflow_run_id, kind: Literal["image","video"], generation: int) -> str`  
  → `{workflow_run_id}:shot1:{kind}:gen{generation}`
- `get_or_create_generation_job(session, *, project_id, workflow_run_id, job_type, idempotency_key, provider) -> tuple[GenerationJob, bool]`  
  （泛化现有 `get_or_create_mock_media_job`；可保留旧函数作薄封装）
- `create_shot(...)` / `get_shot` / `list_shots_for_project`
- `get_or_create_first_frame_slot(session, *, project_id, shot_id) -> tuple[ReferenceSlot, bool]`
- `create_asset(...)` / `get_asset`
- `bind_slot_asset(session, slot, asset_id) -> None`（status→ready）
- `mark_shot_status(session, shot, status, *, approved_video_asset_id=None)`

- [ ] **Step 1–4: TDD 实现幂等键、slot 复用、ACTIVE 含 awaiting_shot_review，提交**

```bash
git commit -m "feat: 支持 Shot/Slot/Asset 服务与媒体 Job 幂等键"
```

---

### 任务 5：工作流状态、媒体节点与主图重接

**Files:**
- Modify: `src/ai_video/workflow/state.py`
- Modify: `src/ai_video/workflow/nodes.py`
- Modify: `src/ai_video/workflow/graph.py`
- Modify: `tests/test_workflow_unit.py`

**Interfaces / State 增量：**

```python
class GraphState(TypedDict):
    # ... 保留内容字段 ...
    shot_id: NotRequired[str]
    first_frame_slot_id: NotRequired[str]
    image_job_id: NotRequired[str]
    video_job_id: NotRequired[str]
    video_prompt_artifact_id: NotRequired[str]
    first_frame_asset_id: NotRequired[str]
    video_asset_id: NotRequired[str]
    media_generations: NotRequired[dict[str, int]]  # keys: first_frame|video
    shot_revision_note: NotRequired[str | None]
```

**节点行为：**

| 节点 | 行为 |
|---|---|
| `await_content_review` approve | 批准内容链；事件 `content_approved`；stage=`materialize_shot_1`；status=`RUNNING`；`Command(goto="materialize_shot_1")`。**删除**对 `mark_content_approved` 的 goto |
| `materialize_shot_1` | 读 storyboard content_json.shots[0]；幂等创建 `Shot(shot_number=1)`；写 `shot_id` |
| `ensure_first_frame_slot` | get_or_create first_frame slot；写 `first_frame_slot_id`；slot→generating |
| `submit_image_job` | 幂等 Job；调用 MediaProvider.submit_image；持久化 Job 后再外部提交 |
| `await_image_job` | 若已 succeeded 安全重放；否则 poll/完成；创建 image Asset；写 `first_frame_asset_id` |
| `bind_first_frame_asset` | slot.selected_asset_id + ready |
| `build_video_prompt` | mock prompt → Artifact(`video_prompt`)；写 id |
| `submit_video_job` | 幂等 video Job + submit |
| `await_video_job` | 完成 → video Asset；写 `video_asset_id`；shot→awaiting_review |
| `await_shot_review` | `interrupt`；approve→`mark_shot_approved`；reject `first_frame`→bump gen、goto `submit_image_job`（或 `ensure_first_frame_slot` 后 submit）；reject `video`→bump video gen、goto `build_video_prompt` |
| `mark_shot_approved` | shot approved + `approved_video_asset_id`；Run/Project=`shot_approved`；事件 `shot_approved`；已是该状态则 no-op |

删除或停用主路径 `mark_content_approved` 节点（可从 graph 移除；类上方法可删或保留但不再连边）。

`ReviewCommand` / 新 `ShotReviewCommand` 的 `Literal` goto 目标必须包含媒体节点名。

图边：内容链不变至 `await_content_review`；媒体段线性边；`mark_shot_approved` → END。`await_shot_review` 用 Command 动态边。

- [ ] **Step 1: 改写单元测试**

```python
def test_happy_path_shot_approved():
    # invoke → content interrupt → approve → 应跑完媒体（mock）→ shot interrupt
    # resume shot approve → project.status == SHOT_APPROVED
    # assert Shot / Slot ready / image+video Asset 存在


def test_reject_video_keeps_first_frame():
    # 到 shot review → reject redo_from=video → 再 approve
    # first_frame_asset_id 不变；video_asset_id / video_job 代际增加


def test_reject_first_frame_regenerates_both():
    # reject redo_from=first_frame → approve
    # image 与 video generation 均增加


def test_image_job_idempotent_on_replay():
    # 同一 gen 下二次进入 submit_image_job 不新建 Job
```

同步改写原断言 `content_approved` 终态的测试：内容 approve 后应变为进入媒体或已到 `awaiting_shot_review`。

- [ ] **Step 2: 实现节点与图**

- [ ] **Step 3: `pytest tests/test_workflow_unit.py -v` 全绿并提交**

```bash
git commit -m "feat: 主图续接单镜媒体闭环至 shot_approved"
```

---

### 任务 6：API — 镜头读接口与 shot-reviews

**Files:**
- Modify: `src/ai_video/api/routes.py`
- Modify: `tests/test_api_integration.py`（本任务可先补路由级用例，完整闭环放任务 7）

**行为：**

| 方法 | 路径 | 行为 |
|---|---|---|
| GET | `/api/v1/projects/{id}/shots` | 列表 |
| GET | `/api/v1/shots/{shot_id}` | 详情；404 |
| GET | `/api/v1/shots/{shot_id}/reference-slots` | slots |
| GET | `/api/v1/assets/{asset_id}` | 详情 |
| POST | `/api/v1/projects/{id}/shot-reviews` | 仅当 `awaiting_shot_review`；resume；持久化 ReviewDecision(`target_type=shot`) |

`POST .../reviews`：仅当 `awaiting_review`（内容）；若处于 `awaiting_shot_review` → **409**。  
`POST .../shot-reviews`：若处于内容 `awaiting_review` → **409**。  
`ShotReviewCreate` 校验失败 → 422。  
`progress`：反映媒体阶段与终态 `shot_approved`；`generation_jobs` 应出现 image/video。

- [ ] **Step 1: 测试错关口 409 与 shot-review 422**

```python
def test_shot_review_on_content_gate_conflicts():
    # 跑到 awaiting_review 后 POST shot-reviews → 409


def test_content_review_on_shot_gate_conflicts():
    # 跑到 awaiting_shot_review 后 POST reviews → 409
```

- [ ] **Step 2: 实现路由**

- [ ] **Step 3: 提交**

```bash
git commit -m "feat: 添加镜头/素材查询与 shot-reviews API"
```

---

### 任务 7：集成测试改写 + README

**Files:**
- Modify: `tests/test_api_integration.py`
- Modify: `tests/test_workflow_unit.py`（若仍有终态断言遗漏）
- Modify: `README.md`
- Modify: `.env.example`（确认完整）

**必须覆盖（mock）：**

1. Happy → `shot_approved`；Shot、Slot ready、image+video Asset、Jobs  
2. reject `video` → 重跑视频段 → 通过；first_frame 保留  
3. reject `first_frame` → 重跑图+视频 → 通过  
4. 镜头审处进程重启后 resume（同 B：新 TestClient/app 或等价）  
5. image/video submit 幂等（可通过 events/jobs 数量或 idempotency_key 断言）  
6. 回归内容链 reject/approve 与 409  

真媒体：`@pytest.mark.media`，默认 skip。

README 更新：终态 `shot_approved`、`MEDIA_MODE`、镜头审端点、与内容审分流说明。

- [ ] **Step 1–3: 改写测试 → `pytest tests -q` 全绿 → 提交**

```bash
git commit -m "feat: 对齐集成测试与 README 至 shot_approved 闭环"
```

---

### 任务 8：DoD 扫尾

- [x] 全量 `pytest tests -q` 通过  
- [x] 确认主路径无 `mark_content_approved` 终态边；成功为 `shot_approved`  
- [x] 确认默认 mock；`.env.example` 含 MEDIA/IMAGE/VIDEO  
- [x] 更新切片 C spec 状态为「已实现/待合并」  
- [x] 提交：

```bash
git commit -m "docs: 完成切片 C DoD 验收说明"
```

---

## Plan Self-Review

**Spec coverage：**
- §2 主图续接 / 镜头驳回 / 状态 / Graph State → 任务 5  
- §3 数据模型 → 任务 2、4  
- §4 Media Provider → 任务 3  
- §5 API 分流 → 任务 6、7  
- §6 错误处理 → 任务 4–7（Job failed、422、409、graph 异常沿用 A/B）  
- §7 测试与 DoD → 任务 7–8  

**Placeholder scan：** 无 TBD；关键签名与幂等键格式已写死。  

**Type consistency：** `redo_from` 镜头档与 `media_generations` 键统一为 `first_frame`|`video`；Job kind `image`|`video`；终态枚举值 `shot_approved` / `awaiting_shot_review` 全文一致。

---

## Execution Handoff

Plan complete and saved to `docs/superpowers/plans/2026-12-08-ai-video-shot-media-slice.md`.

**Two execution options:**

1. **Subagent-Driven（推荐）** — 每任务新开子代理，任务间审查  
2. **Inline Execution** — 本会话按 executing-plans 连续执行  

Which approach?
