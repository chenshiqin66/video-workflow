# AI 视频生成系统 — 切片 G：最小前端工作台设计规格

> **日期：** 2026-12-09  
> **状态：** 已批准；实施计划见 `docs/superpowers/plans/2026-12-09-ai-video-workbench-slice.md`  
> **前置：** 切片 A–F（内容链 + 多镜视觉 + 按镜声音 + 成片；成功终态 `composed`）  
> **依据：** 需求说明书第 9 章工作台（本切片只做单项目向导，不拆多工作台）；F 规格「其后：前端工作台、导出下载」  
> **Superpowers：** brainstorming → design（本文件）→ writing-plans（审阅通过后）

## 1. 目标与范围

### 1.1 目标

在本机用浏览器走完一条 mock 成片路径，不必手搓 HTTP：

1. 填写标题和需求，创建项目并立刻开 Run  
2. 内容待审时阅读成果并批准 / 驳回  
3. 镜头待审时预览当前视频并按镜批准 / 驳回  
4. 声音未齐或成片失败时可重试 TTS、手动 `POST /compose`  
5. `composed` 后播放并下载成片  
6. 刷新 `/p/{project_id}` 回到当前阶段  

实现路径：**薄客户端向导 + 最小后端补洞**。页面轮询已有 `GET /progress`；后端只加文件流和待审预览编号。

### 1.2 已确认约束

| 项 | 决策 |
|---|---|
| 形态 | 单项目向导；同一页按状态换区；无项目列表、无独立审核中心 |
| 进度 | 短轮询 `GET /progress`，间隔 2 秒；标签页不可见时暂停。无 SSE、无长轮询 |
| 前端 | Vite + React + TypeScript，目录 `apps/web` |
| 开发 | Vite 把 `/api` 转到 FastAPI（默认 `http://127.0.0.1:8000`） |
| 生产 | 存在 `apps/web/dist` 时由 FastAPI 托管；非 API 路径回 `index.html` |
| 路由 | `/` 新建；`/p/{project_id}` 向导；无效编号提示后回 `/` |
| 鉴权 | 无 |
| 文件 | `GET /api/v1/assets/{asset_id}/file`；Range；`?download=1` 下载 |
| 待审预览 | `ShotRead.preview_video_asset_id`；不读 graph interrupt |
| 验收 | pytest + 前端单测；实现后浏览器走通 mock；不上 Playwright |
| 语言 | 界面文案简体中文 |

### 1.3 非目标

- 说明书里的总控台 / 内容工作区 / 镜头工作台 / 审核中心分页  
- 编辑成果正文、上传或更换参考图、暂停/取消 Run  
- 登录、SSE、WebSocket、Redis Worker、对象存储  
- 预览首帧图、按镜对白音轨（成片除外）  
- 聚合 `GET .../workbench`  
- 整盘挂载 `STORAGE_ROOT`  
- 修复 F 遗留：`join_shots` 与合成同一事务、FFmpeg 时长 0  
- 回改内容链、`shot-reviews`、`audio-retry`、成片门槛语义  

## 2. 页面与阶段

### 2.1 路由

- `/`：标题 + `source_prompt`。提交：`POST /api/v1/projects`，成功后立刻 `POST /api/v1/projects/{id}/runs`，再跳到 `/p/{id}`。`target_duration` / 画幅 / 分辨率 / 帧率 / 语言用后端默认，本切片不露出。  
- `/p/{project_id}`：向导。`GET /projects/{id}` 404 则提示并回 `/`。  
- 不提供项目列表。打开已有项目靠地址栏或书签。

### 2.2 主界面

顶栏：标题、`project.status`、`current_stage`、`audio_status`、`composition_status`。  
主区：只渲染当前该做的事（下表）。  
底栏：`workflow_run.last_error`，以及 `failed` 镜 / `audio_failed` 镜的简短列表。

轮询期间主区可同时列出 `generation_jobs` 里非终态任务（类型 + 状态），避免「只有转圈」。

### 2.3 状态 → 主区

以 **`progress.status`（即项目状态）** 为准，不用前端自造阶段枚举。

| 项目状态 | 主区 |
|---|---|
| `created` / `running` | 等待：轮询；列出进行中任务 |
| `content_approved` | 按 `running` 处理（过渡态，图会继续进媒体） |
| `awaiting_review` | 内容审：展示 `artifacts` 中 `pending_review` 的条目（`title` + 格式化 `content_json`）。通过：`decision=approve`。驳回：必选 `redo_from` ∈ `brief` / `research` / `story` / `script` / `dialogue` / `storyboard`，可选评论 |
| `awaiting_shot_review` | 镜头审：列出全部物化镜。`awaiting_review` 的镜：`<video>` 指向 `preview_video_asset_id` 的 file URL；通过 / 驳回（驳回 `redo_from` ∈ `first_frame` / `video`）。**继续轮询**：其他镜可能仍在生成。已批准镜只显示状态，可播 `preview_video_asset_id` |
| `shots_approved` | 见 §2.4 |
| `composed` | `<video>` 播 `composition_asset_id`；下载按钮 `?download=1`。禁止再审、再成片、再开 Run |
| `partial_failed` | 失败镜按钮调用 `POST /shots/{id}/retry`。文案说明：不能成片、不能新开 Run |
| `failed` | 只展示 `last_error`。不提供新开 Run（现 API 在该终态 409） |
| `ready_for_compose` / `shot_approved` | 兼容旧值：有成片素材则按 `composed` 展示，否则按 `running` 等待，不新写这些状态 |

### 2.4 `shots_approved` 分流

自动合成**只在** `join_shots` 当时试一次。前端**不得**在轮询里擅自 `POST /compose`，除非用户点了按钮。

| 条件 | 主区 |
|---|---|
| 任一镜 `audio_status=failed` | 该镜 `POST .../audio-retry`；继续轮询 |
| 声音未齐（存在 `pending` / `generating` / `failed`） | 等待声音；不显示合成按钮（POST 会 409） |
| 声音均 `ready` 或 `skipped`，且 `composition_status=idle` 或 `failed` | 显示错误（若 failed）和「合成成片」→ `POST /compose` |
| `composition_status=ready` | 按 `composed` 对待（正常情况下项目状态已是 `composed`） |

`skipped` 镜不要求用户操作。

## 3. 后端补洞

### 3.1 文件

```text
GET /api/v1/assets/{asset_id}/file
GET /api/v1/assets/{asset_id}/file?download=1
```

- 素材不存在、磁盘文件不存在、`storage_uri` 解析后不在 `STORAGE_ROOT` 内：一律 **404**（不 403）。  
- `Content-Type`：`Asset.mime_type`；为空时 `video`→`video/mp4`，`audio`→`audio/wav`，`image`→`image/png`，`composition`→`video/mp4`。  
- 视频与音频（含 composition）支持 HTTP Range。  
- 默认 `Content-Disposition: inline`；`download=1` 为 `attachment`，文件名可用 `{asset_id}` 加扩展名。  
- 浏览器 `<video src>` / 下载链接**只**用该 URL，禁止把 `storage_uri` 当浏览器地址。  
- 无鉴权：猜到 UUID 即可读文件。本切片接受为本地单用户限制。

### 3.2 `preview_video_asset_id`

`ShotRead` 增加可空字段 `preview_video_asset_id`（默认 `null`，旧测试不传也可）。

计算（只读库，写入 `build_progress` / `GET /shots` 同一套）：

1. 若 `approved_video_asset_id` 非空 → 用之。  
2. 否则：在本项目中找 `job_type=video`、`status=succeeded`、幂等键包含 `:shot{shot_number}:video:` 的任务，按 `created_at`、`id` 取最新一条，再取其 `created_by_job_id` 对应的视频 Asset。  
3. 找不到 → `null`。生成中可以仍显示上一版（步骤 2 的上一成功任务）。

不把 LangGraph interrupt payload 里的 `video_asset_id` 暴露给前端。

### 3.3 静态托管

- `/api/v1/*` 行为不变。  
- 若 `apps/web/dist` 存在：挂静态文件；其馀非 API、非 `file` 的 GET 回 `index.html`。  
- `dist` 不存在时：API 照常；`GET /` 返回 200 纯文本，说明前端未构建、开发请起 Vite。不 500。

不改审核、重试、成片请求体与状态机。

## 4. 前端结构

```text
apps/web/
  src/
    api.ts              # fetch 封装，前缀 /api/v1
    stage.ts            # status → 主区枚举；单测覆盖
    pages/Home.tsx
    pages/Wizard.tsx    # 轮询 + 各区
    main.tsx
  vite.config.ts        # server.proxy['/api']
  package.json
```

- 轮询：可见标签页每 2 秒 `GET /progress`；`document.hidden` 时停。失败保留上一帧 progress，顶栏提示「进度暂时读不到」。  
- 409 / 422：展示接口 `detail`（字符串或 FastAPI 校验结构的可读摘要），不跳走、不清 progress。  
- 素材 404：播放器显示「无法播放」，审核按钮仍可用。  
- 连点两次批准：第二次 409，提示已处理。  
- 不在前端复制 `redo_from` 合法性以外的业务规则（合法集合用于禁用提交）。

## 5. 错误处理

| 类型 | 行为 |
|---|---|
| 轮询网络/5xx | 保留上一帧；继续隔 2 秒重试 |
| 审核/重试/成片 409、422 | 提示 `detail`，留在当前区 |
| 创建项目或开 Run 失败 | 留在 `/`，展示错误，不跳转 |
| 文件 404 | 无法播放；不阻断审核 |
| 无效 `project_id` | 提示后回 `/` |
| 已 `composed` 误点审/成片 | 按钮不渲染；若仍请求则展示 409 |

前端不得把 `partial_failed` 显示成可成片，不得在声音未齐时发送 `POST /compose`。

## 6. 测试与 DoD

### 6.1 后端 pytest（必须）

1. `GET .../file`：存在的 mock 文件 200；`download=1` 为 attachment；视频/mp4 接受 Range。  
2. 越界 `storage_uri`（指向 `STORAGE_ROOT` 之外）→ 404。  
3. 待审镜：`preview_video_asset_id` 非空且不等于未批准时的 `approved_video_asset_id`（此时后者为 null）。  
4. 批准后：`preview_video_asset_id == approved_video_asset_id`。  
5. 旧 `ShotRead` 字段回归：progress 仍含 `shots` / `audio_status` / `composition_*`。

### 6.2 前端单测（必须）

1. `status` → 主区映射表（含 `content_approved`→等待，`shots_approved`+声音失败→重试区）。  
2. 驳回未选 `redo_from` 不得发出请求。

### 6.3 浏览器（实现完成后必做，不入库套件）

mock 模式：新建 → 内容过 → 各镜过 → 成片能播能下；待审能看到视频；失败镜或声音失败能重试；刷新 `/p/{id}` 不丢阶段。

### 6.4 DoD

- [ ] `apps/web` 用 npm 脚本开发（`npm install` / `npm run dev` / `npm run build`）；README 写清先起 API 再起 Vite  
- [ ] 文件接口 + `preview_video_asset_id`  
- [ ] 向导覆盖 §2.3 / §2.4  
- [ ] 生产构建可被 FastAPI 托管；刷新深链不 404  
- [ ] pytest 与前端单测绿；现有 API 套件回归绿  
- [ ] 本 spec 审阅通过并产出 plan  

## 7. 与前后切片关系

- 不替换 F 的 `composed` / `compose_if_ready`。导出即本切片的 `?download=1`。  
- 其后可做：SSE、多项目列表、说明书分工作台、鉴权、真 FFmpeg 调参。  

## 8. 自检纪要

- 待审视频不在 `approved_video_asset_id` 上，必须单独 `preview_video_asset_id`，否则向导无法审片。  
- 声音晚于视觉齐套时，前端要点「合成成片」，不能幻想自动合成会再跑一次。  
- `awaiting_shot_review` 时不得停止轮询，否则后完成的镜不会出现。  
- 文件接口对越界路径返回 404 而不是 403，避免用状态码探盘。  
