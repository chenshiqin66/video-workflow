# 切片 G：最小前端工作台 Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** 本机浏览器走完 mock 成片：新建项目、内容审、按镜审、必要时手动成片、播放并下载；刷新 `/p/{id}` 不丢阶段。

**Architecture:** 薄客户端轮询 `GET /progress`。后端只补 `preview_video_asset_id` 与 `GET /assets/{id}/file`，以及可选托管 `apps/web/dist`。不改审核/重试/成片语义，不自动 `POST /compose`。

**Tech Stack:** 现有 FastAPI + pytest；Vite + React + TypeScript；Vitest。无 SSE、无鉴权、无 Playwright。

## Global Constraints

- 规格：`docs/superpowers/specs/2026-12-09-ai-video-workbench-slice-design.md`（已批准）
- 轮询 2 秒；`document.hidden` 时暂停；标签页可见才拉
- 前端不得在轮询里擅自 `POST /compose`
- `awaiting_shot_review` 时继续轮询
- 文件越界 / 缺失一律 404
- `<video src>` 只用 `/api/v1/assets/{id}/file`
- 界面简体中文；代码标识符英文；TDD
- DB `127.0.0.1`；pytest 用 `.\.venv\Scripts\python.exe -m pytest`
- 执行用 git worktree `feat/workbench-slice-g`；**批准本 plan 前不写业务代码**
- 不修 F 的合成事务债；不改 `shot-reviews` / `audio-retry` / `compose_if_ready`

---

## File Structure

```text
src/ai_video/domain/schemas.py          # ShotRead.preview_video_asset_id
src/ai_video/domain/services.py         # preview 计算、serialize_shot、resolve_asset_path
src/ai_video/api/routes.py              # GET file；shots 用 serialize_shot
src/ai_video/api/main.py                # 托管 dist / 回 index.html
apps/web/                               # Vite 应用
  src/stage.ts                          # 状态 → 主区
  src/api.ts
  src/pages/Home.tsx
  src/pages/Wizard.tsx
  vite.config.ts
tests/test_preview_video.py
tests/test_asset_file.py
tests/test_spa_fallback.py
apps/web/src/stage.test.ts
README.md / .gitignore
```

`Shot` 表不加列。`preview_video_asset_id` 是只读计算字段；路由不能直接返回 ORM（否则该字段恒为 null）。

---

### 任务 1：`preview_video_asset_id`

**Files:**
- Modify: `src/ai_video/domain/schemas.py`（`ShotRead`）
- Modify: `src/ai_video/domain/services.py`
- Modify: `src/ai_video/api/routes.py`（`read_project_shots`、`read_shot`、`build_progress` 已在 services）
- Test: `tests/test_preview_video.py`

**Produces:**
- `ShotRead.preview_video_asset_id: uuid.UUID | None = None`
- `preview_video_asset_id_for_shot(session: Session, shot: Shot) -> uuid.UUID | None`
- `serialize_shot(session: Session, shot: Shot) -> ShotRead`

- [ ] **Step 1: 写失败测试**

`tests/test_preview_video.py`：

```python
import uuid

import pytest

from ai_video.db import SessionLocal, init_db
from ai_video.domain.enums import GenerationJobStatus, MediaType, ShotStatus
from ai_video.domain.schemas import ShotRead
from ai_video.domain.services import (
    create_asset,
    create_project,
    create_shot,
    get_or_create_generation_job,
    mark_job_succeeded,
    mark_shot_status,
    media_job_idempotency_key,
    preview_video_asset_id_for_shot,
    serialize_shot,
    start_run,
)


@pytest.fixture()
def session():
    init_db()
    value = SessionLocal()
    try:
        yield value
        value.commit()
    finally:
        value.rollback()
        value.close()


def test_shot_read_preview_defaults_none():
    shot = ShotRead(
        id=uuid.uuid4(),
        project_id=uuid.uuid4(),
        shot_number=1,
        status=ShotStatus.PENDING,
        sort_order=0,
        created_at=__import__("datetime").datetime.now(
            __import__("datetime").timezone.utc
        ),
        updated_at=__import__("datetime").datetime.now(
            __import__("datetime").timezone.utc
        ),
    )
    assert shot.preview_video_asset_id is None


def test_preview_uses_latest_succeeded_video_when_unapproved(session):
    project = create_project(session, title="p", source_prompt="s")
    run = start_run(session, project.id)
    shot = create_shot(
        session,
        project_id=project.id,
        shot_number=1,
        sort_order=0,
        status=ShotStatus.AWAITING_REVIEW,
    )
    key = media_job_idempotency_key(run.id, 1, "video", 0)
    job, _ = get_or_create_generation_job(
        session,
        project_id=project.id,
        workflow_run_id=run.id,
        job_type="video",
        idempotency_key=key,
        provider="mock",
    )
    mark_job_succeeded(session, job, "/tmp/a.mp4")
    asset = create_asset(
        session,
        project_id=project.id,
        media_type=MediaType.VIDEO,
        storage_uri="/tmp/a.mp4",
        created_by_job_id=job.id,
    )
    session.flush()
    assert shot.approved_video_asset_id is None
    assert preview_video_asset_id_for_shot(session, shot) == asset.id
    assert serialize_shot(session, shot).preview_video_asset_id == asset.id


def test_preview_equals_approved_video(session):
    project = create_project(session, title="p", source_prompt="s")
    shot = create_shot(
        session,
        project_id=project.id,
        shot_number=1,
        sort_order=0,
        status=ShotStatus.APPROVED,
    )
    approved = uuid.uuid4()
    mark_shot_status(
        session, shot, ShotStatus.APPROVED, approved_video_asset_id=approved
    )
    assert preview_video_asset_id_for_shot(session, shot) == approved
```

- [ ] **Step 2: 跑测确认失败**

Run: `.\.venv\Scripts\python.exe -m pytest tests/test_preview_video.py -q`

Expected: `preview_video_asset_id_for_shot` / `serialize_shot` 未定义，或 `ShotRead` 无该字段。

- [ ] **Step 3: 最小实现**

`ShotRead` 增加 `preview_video_asset_id: uuid.UUID | None = None`。

```python
def preview_video_asset_id_for_shot(
    session: Session, shot: Shot
) -> uuid.UUID | None:
    if shot.approved_video_asset_id is not None:
        return shot.approved_video_asset_id
    marker = f":shot{shot.shot_number}:video:"
    job = session.scalar(
        select(GenerationJob)
        .where(
            GenerationJob.project_id == shot.project_id,
            GenerationJob.job_type == "video",
            GenerationJob.status == GenerationJobStatus.SUCCEEDED,
            GenerationJob.idempotency_key.contains(marker),
        )
        .order_by(GenerationJob.created_at.desc(), GenerationJob.id.desc())
        .limit(1)
    )
    if job is None:
        return None
    asset = session.scalar(
        select(Asset).where(
            Asset.created_by_job_id == job.id,
            Asset.media_type == MediaType.VIDEO,
        )
    )
    return None if asset is None else asset.id


def serialize_shot(session: Session, shot: Shot) -> ShotRead:
    data = ShotRead.model_validate(shot)
    return data.model_copy(
        update={
            "preview_video_asset_id": preview_video_asset_id_for_shot(
                session, shot
            )
        }
    )
```

`build_progress` 的 shots 改为 `[serialize_shot(session, item) for item in shots]`。

`read_project_shots` / `read_shot` 返回 `serialize_shot`，404 逻辑不变。

- [ ] **Step 4: 跑测确认通过**

Run: `.\.venv\Scripts\python.exe -m pytest tests/test_preview_video.py tests/test_shot_domain_services.py -q`

Expected: PASS

- [ ] **Step 5: 提交**

```bash
git add src/ai_video/domain/schemas.py src/ai_video/domain/services.py src/ai_video/api/routes.py tests/test_preview_video.py
git commit -m "feat: 镜头待审预览视频编号"
```

---

### 任务 2：素材文件接口

**Files:**
- Modify: `src/ai_video/domain/services.py`（`resolve_asset_file_path`）
- Modify: `src/ai_video/api/routes.py`
- Test: `tests/test_asset_file.py`

**Consumes:** `get_asset`

**Produces:**
- `resolve_asset_file_path(storage_root: str, storage_uri: str) -> Path | None`
- `GET /api/v1/assets/{asset_id}/file`
- `GET /api/v1/assets/{asset_id}/file?download=1`

- [ ] **Step 1: 写失败测试**

`tests/test_asset_file.py`：用 `tmp_path` 作 `STORAGE_ROOT`（`monkeypatch.setenv` + `get_settings.cache_clear()`）。在根内写 `clip.mp4`（至少 32 字节），`create_asset` 指向该文件。`TestClient`：

1. `GET /api/v1/assets/{id}/file` → 200，body 等于文件内容。  
2. `?download=1` → `Content-Disposition` 含 `attachment`。  
3. `headers={"range": "bytes=0-3"}` → 206 或 200，且返回的字节是文件前缀。  
4. `storage_uri` 指到 `tmp_path` **之外** 的真实文件 → 404。  
5. 随机 UUID → 404。

路径解析函数单测：根内相对路径成功；`../` 逃逸返回 `None`。

- [ ] **Step 2: pytest 确认失败**

Run: `.\.venv\Scripts\python.exe -m pytest tests/test_asset_file.py -q`

Expected: 404 或函数未定义。

- [ ] **Step 3: 最小实现**

```python
def resolve_asset_file_path(storage_root: str, storage_uri: str) -> Path | None:
    root = Path(storage_root).resolve()
    raw = Path(storage_uri)
    candidate = raw if raw.is_absolute() else root / raw
    try:
        resolved = candidate.resolve()
    except OSError:
        return None
    if not resolved.is_relative_to(root):
        return None
    if not resolved.is_file():
        return None
    return resolved
```

路由：`get_asset` 空 → 404；`resolve_asset_file_path(get_settings().storage_root, asset.storage_uri)` 空 → 404。`FileResponse`。`mime` 按规格：有 `mime_type` 用之，否则 `video`/`composition`→`video/mp4`，`audio`→`audio/wav`，`image`→`image/png`。`download=1` 时 `Content-Disposition: attachment; filename="{asset_id}.mp4"`（按 mime 换扩展名：wav/png/mp4）。

Starlette `FileResponse` 已支持 Range，不要自己拼字节除非测试证明需要。

- [ ] **Step 4: 跑测确认通过**

Run: `.\.venv\Scripts\python.exe -m pytest tests/test_asset_file.py tests/test_preview_video.py -q`

Expected: PASS

- [ ] **Step 5: 提交**

```bash
git add src/ai_video/domain/services.py src/ai_video/api/routes.py tests/test_asset_file.py
git commit -m "feat: 按素材编号输出文件"
```

---

### 任务 3：托管前端构建结果

**Files:**
- Modify: `src/ai_video/api/main.py`
- Test: `tests/test_spa_fallback.py`

**Produces:**
- `web_dist_dir() -> Path`：仓库根下 `apps/web/dist`
- `GET /` 无 dist → 200 纯文本，含「前端未构建」
- dist 内有 `index.html` 时：`GET /p/{uuid}` → 200 且 body 为该 html

- [ ] **Step 1: 写失败测试**

无 dist：`client.get("/")` status 200，`"前端未构建" in text`。  
`tmp_path / "index.html"` 写入 `SPA_OK`，monkeypatch `web_dist_dir` 指向 `tmp_path`：`client.get("/p/00000000-0000-0000-0000-000000000001")` 200 且 `"SPA_OK" in text`。  
`client.get("/api/v1/projects/00000000-0000-0000-0000-000000000001")` 仍为 404 JSON（不是 html）。

- [ ] **Step 2: pytest 确认失败**

Run: `.\.venv\Scripts\python.exe -m pytest tests/test_spa_fallback.py -q`

- [ ] **Step 3: 最小实现**

在 `create_app()` 的 `include_router` 之后注册 catch-all GET。`full_path` 以 `api/` 开头则不要吞掉（让 FastAPI 原 404）。静态文件若存在则先返回文件。不要把 catch-all 放在 router 之前。

- [ ] **Step 4: 跑测确认通过**

Run: `.\.venv\Scripts\python.exe -m pytest tests/test_spa_fallback.py tests/test_api_integration.py::test_create_project -q`

Expected: PASS（创建项目 API 未被 html 劫持）

- [ ] **Step 5: 提交**

```bash
git add src/ai_video/api/main.py tests/test_spa_fallback.py
git commit -m "feat: FastAPI 托管前端深链"
```

---

### 任务 4：Vite 骨架与阶段映射单测

**Files:**
- Create: `apps/web/package.json`、`apps/web/tsconfig.json`、`apps/web/tsconfig.node.json`、`apps/web/vite.config.ts`、`apps/web/index.html`、`apps/web/src/main.tsx`、`apps/web/src/vite-env.d.ts`、`apps/web/src/stage.ts`、`apps/web/src/stage.test.ts`
- Modify: `.gitignore`（`node_modules/`，已有 `dist/`）

**Produces:**
- `panelFor(status: string): Panel`
- `canSubmitReject(redoFrom: string | null | undefined): boolean`
- `shouldShowComposeButton(args): boolean` — 仅当 `status==="shots_approved"` 且声音全 `ready|skipped` 且 `compositionStatus` 为 `idle|failed`
- `shouldKeepPolling(status: string): boolean` — `composed`/`failed` 仍可停；`awaiting_shot_review` 必须 true

`Panel`：`"wait" | "content_review" | "shot_review" | "audio_or_compose" | "composed" | "partial_failed" | "failed"`

映射：`created`/`running`/`content_approved`/`ready_for_compose`/`shot_approved` → `wait`（`ready_for_compose`/`shot_approved` 若调用方已有 composition 则 Wizard 另判，纯 `panelFor` 仍 wait）；`awaiting_review` → `content_review`；`awaiting_shot_review` → `shot_review`；`shots_approved` → `audio_or_compose`；`composed` → `composed`；`partial_failed` → `partial_failed`；`failed` → `failed`。

- [ ] **Step 1: 写 `stage.test.ts` 失败用例**

```ts
import { describe, expect, it } from "vitest";
import {
  canSubmitReject,
  panelFor,
  shouldKeepPolling,
  shouldShowComposeButton,
} from "./stage";

describe("panelFor", () => {
  it("maps statuses", () => {
    expect(panelFor("running")).toBe("wait");
    expect(panelFor("content_approved")).toBe("wait");
    expect(panelFor("awaiting_review")).toBe("content_review");
    expect(panelFor("awaiting_shot_review")).toBe("shot_review");
    expect(panelFor("shots_approved")).toBe("audio_or_compose");
    expect(panelFor("composed")).toBe("composed");
    expect(panelFor("partial_failed")).toBe("partial_failed");
    expect(panelFor("failed")).toBe("failed");
  });
});

describe("guards", () => {
  it("rejects without redo_from", () => {
    expect(canSubmitReject(null)).toBe(false);
    expect(canSubmitReject("video")).toBe(true);
  });
  it("keeps polling during shot review", () => {
    expect(shouldKeepPolling("awaiting_shot_review")).toBe(true);
    expect(shouldKeepPolling("composed")).toBe(false);
  });
  it("compose button only when audio ready and not composed", () => {
    expect(
      shouldShowComposeButton({
        status: "shots_approved",
        audioStatuses: ["ready", "skipped"],
        compositionStatus: "idle",
      })
    ).toBe(true);
    expect(
      shouldShowComposeButton({
        status: "shots_approved",
        audioStatuses: ["pending"],
        compositionStatus: "idle",
      })
    ).toBe(false);
    expect(
      shouldShowComposeButton({
        status: "composed",
        audioStatuses: ["ready"],
        compositionStatus: "ready",
      })
    ).toBe(false);
  });
});
```

- [ ] **Step 2: `npx vitest run` 确认失败**（先放测试与空 `stage.ts` 导出抛错或空实现）

- [ ] **Step 3: 实现 `stage.ts`；`vite.config.ts` 的 `server.proxy["/api"] = "http://127.0.0.1:8000"`**

`package.json` scripts：`"dev": "vite"`、`"build": "tsc -b && vite build"`、`"test": "vitest run"`。依赖：`react`、`react-dom`、`react-router-dom`；开发依赖：`vite`、`@vitejs/plugin-react`、`typescript`、`vitest`、`@types/react`、`@types/react-dom`。锁文件提交。

`main.tsx` 先只渲染 `hello`，任务 5 再接路由。

- [ ] **Step 4: `npm test` 通过**

- [ ] **Step 5: 提交**

```bash
git add apps/web .gitignore
git commit -m "feat: 工作台阶段映射与 Vite 骨架"
```

---

### 任务 5：首页、向导壳、轮询、内容审与镜头审

**Files:**
- Create: `apps/web/src/api.ts`、`apps/web/src/types.ts`、`apps/web/src/pages/Home.tsx`、`apps/web/src/pages/Wizard.tsx`、`apps/web/src/App.tsx`
- Modify: `apps/web/src/main.tsx`

**Consumes:** `panelFor`、`canSubmitReject`、`shouldKeepPolling`；后端 `/projects`、`/runs`、`/progress`、`/reviews`、`/shot-reviews`

**Produces:** 可运行的向导（mock 下能过内容审和镜头审）

`api.ts`：`jsonFetch`；`createProject({title, source_prompt})`；`startRun`；`getProgress`；`postReview`；`postShotReview`。错误把 FastAPI `detail` 变成字符串。

`assetFileUrl(id: string, download = false)` → `/api/v1/assets/${id}/file` + 可选 `?download=1`。

`Home.tsx`：标题 + 需求；提交中禁用按钮；成功 `navigate(/p/${id})`。

`Wizard.tsx`：
- `useParams` 取 `projectId`
- `setInterval` 2000ms 调 `getProgress`；`document.visibilityState !== "visible"` 则 skip
- `shouldKeepPolling` 为 false 时清 interval（`composed`/`failed`）；**`awaiting_shot_review` 不停**
- 顶栏：标题、status、stage、audio_status、composition_status
- `content_review`：列出 `artifacts.filter(a => a.status === "pending_review")`；批准按钮；驳回需选择 `redo_from`
- `shot_review`：每镜一行；待审 `<video src={assetFileUrl(preview_video_asset_id)} controls />`；批准 / 驳回 `first_frame|video`
- 409/422 显示在主区顶部，不清 progress

路由：`BrowserRouter`，`/` → Home，`/p/:projectId` → Wizard。无效项目：progress 或 GET project 404 则提示并 `navigate("/")`。

- [ ] **Step 1: 不强制新单测**（阶段规则已在任务 4）。本任务以 `npm test` 仍绿 + 类型通过为门闩。

- [ ] **Step 2: 实现上述文件。轮询里禁止调用 compose。**

- [ ] **Step 3: `npm test` 与 `npx tsc -b --noEmit` 通过**

- [ ] **Step 4: 提交**

```bash
git add apps/web
git commit -m "feat: 向导轮询与内容镜头审核"
```

---

### 任务 6：成片区、失败重试、下载；README；集成验收

**Files:**
- Modify: `apps/web/src/pages/Wizard.tsx`、`apps/web/src/api.ts`
- Modify: `README.md`
- Modify: `tests/test_api_integration.py`（Happy 路径 progress 的某镜在待审时 `preview_video_asset_id` 非空；成片后 file 200）

**Consumes:** `shouldShowComposeButton`；`POST /compose`、`POST /shots/{id}/retry`、`POST /shots/{id}/audio-retry`

- [ ] **Step 1: 先写集成失败断言**

在已有走到 `awaiting_shot_review` 的辅助路径上：对 `status==awaiting_review` 的镜，`preview_video_asset_id` 非空。  
Happy 走到 `composed` 后：`GET /api/v1/assets/{composition_asset_id}/file` 200。

- [ ] **Step 2: pytest 若已因任务 1/2 通过则继续 UI；若红则修序列化/file 与集成的衔接**

- [ ] **Step 3: Wizard 补区**

- `audio_or_compose`：`audio_failed` 镜显示「重试声音」；`shouldShowComposeButton` 为真时显示「合成成片」（**只在 click 时** `POST /compose`）；声音未齐显示等待，不发 compose。  
- `partial_failed`：失败镜「重试镜头」。  
- `composed`：`<video src={assetFileUrl(composition_asset_id)} />` + 下载链接 `download=1`。不渲染审/成片按钮。  
- `failed`：展示 `last_error`。  
- 底栏失败镜列表。

README 增加「前端工作台」：先起 Postgres 与 `uvicorn`，再 `cd apps/web && npm install && npm run dev`；生产 `npm run build` 后只开 API，浏览器打开 API 源。说明无登录、文件 UUID 可猜。

- [ ] **Step 4: 跑全量**

Run: `.\.venv\Scripts\python.exe -m pytest tests -q`  
Run: `cd apps/web && npm test`

Expected: 既有 skip 允许；新测通过。

浏览器（实现者必做，不入库）：mock 新建 → 内容过 → 各镜过 → 成片能播能下；刷新 `/p/{id}`；待审有画面。

- [ ] **Step 5: 提交**

```bash
git add apps/web README.md tests/test_api_integration.py
git commit -m "feat: 成片预览下载与工作台说明"
```

- [ ] **Step 6: 规格状态改为已实现/待合并**（`docs/superpowers/specs/2026-12-09-ai-video-workbench-slice-design.md` 文首）

```bash
git add docs/superpowers/specs/2026-12-09-ai-video-workbench-slice-design.md
git commit -m "docs: 切片G规格已实现待合并"
```

---

## 规格覆盖自检

| 规格 | 任务 |
|---|---|
| 单项目向导、路由、轮询 2s | 4–5 |
| 状态→主区、content_approved 当 wait | 4 |
| 不自动 POST compose；声音未齐无按钮 | 4、6 |
| 待审继续轮询 | 4–5 |
| preview_video_asset_id | 1、6 |
| GET file / Range / download / 越界 404 | 2、6 |
| FastAPI 托管 dist | 3 |
| 失败重试、composed 播放下载 | 6 |
| pytest + vitest；无 Playwright | 全程 |
| 无鉴权/SSE/列表/参考图工作台 | 不实现 |

无 TBD。标识符与规格一致：`preview_video_asset_id`、`shouldShowComposeButton`、`serialize_shot`。
