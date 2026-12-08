# AI 视频生成系统 — 切片 C：单镜头媒体闭环设计规格

> **日期：** 2026-12-08  
> **状态：** 已实现/待合并；实施计划见 `docs/superpowers/plans/2026-12-08-ai-video-shot-media-slice.md`  
> **切片 D 已取代成功终态：** 主路径不再以 `shot_approved` 结束。单镜通过只写事件 `shot_approved`；项目与 Run 的成功终态是 `shots_approved`（只有 1 镜时也一样）。下文保留切片 C 当时的设计。  
> **前置：** 切片 A（骨架）、切片 B（内容创作至 `content_approved`）  
> **依据：** 需求说明书；切片 A/B specs  
> **Superpowers：** brainstorming → design（本文件）→ writing-plans → 实现

## 1. 目标与范围

### 1.1 目标

在内容总审通过后，于**同一主图**上完成 **storyboard 第 1 镜** 的媒体闭环：

1. 物化 `Shot`  
2. 建立必需 `ReferenceSlot(first_frame)`  
3. 生图 Job → Asset → 绑定 Slot  
4. 生成视频提示词 → 生视频 Job → Asset  
5. 镜头人工审核 → 终态 **`shot_approved`**

### 1.2 已确认约束

| 项 | 决策 |
|---|---|
| 实现路径 | 方案 1：主图续接 + 进程内 Media Task |
| Provider | `MEDIA_MODE=mock`（默认）或 `real` |
| 镜头范围 | 仅第 1 个 storyboard shot |
| Slot | 仅 1 个必需 `first_frame`，自动生成，无上传 UI |
| 衔接 | 内容 `approve` 后自动进入媒体段 |
| 验收 | API + pytest；无前端 |

### 1.3 非目标

- 多镜头串行/并行、限流编排  
- 公共素材库、AssetUsage 复杂治理、用户上传/选图 API  
- TTS、FFmpeg 合成、前端  
- 独立 Redis Worker 进程  
- 内容阶段行为回退（B 的内容链与内容 `redo_from` 保持）

## 2. 主图续接

### 2.1 媒体段节点

内容 `await_content_review`：

- `reject` → 同切片 B（内容 `redo_from`）  
- `approve` → 先写入内容链 `approved` 与事件 `content_approved`（可在审核节点内完成，**不再**以 `mark_content_approved` 为终态），然后进入：

```text
materialize_shot_1
  → ensure_first_frame_slot
  → submit_image_job
  → await_image_job
  → bind_first_frame_asset
  → build_video_prompt
  → submit_video_job
  → await_video_job
  → await_shot_review
  → mark_shot_approved
```

切片 B 的 `mark_content_approved` 节点已从主图和 `WorkflowNodes` 删除（内容通过只写 `content_approved` 事件，不把 Run 停在该状态）。Run/Project 成功终态以 `shot_approved` 为准。

### 2.2 镜头驳回

- 端点：`POST /api/v1/projects/{id}/shot-reviews`  
- reject 时 **必填** `redo_from` ∈ `first_frame` | `video`，否则 **422**  
- `first_frame`：从 `submit_image_job`（或等价安全入口）重跑至镜头审；使旧图/视频 Job 代际递增  
- `video`：从 `build_video_prompt` 或 `submit_video_job` 重跑；保留 first_frame Asset  

### 2.3 状态

- 中间可保留事件/`content_approved` 标记表示内容已过  
- 项目与 active Run 的**成功终态**：`shot_approved`  
- 镜头审等待：`awaiting_shot_review`（与内容 `awaiting_review` 区分）

### 2.4 Graph State 增量

增加 `shot_id`、`first_frame_slot_id`、`image_job_id`、`video_job_id`、`video_prompt_artifact_id`、`first_frame_asset_id`、`video_asset_id`、媒体 `generation` 计数等引用字段；不存二进制。

## 3. 数据模型

### 3.1 Shot

- `id`, `project_id`, `shot_number`（本切片固定 1）  
- 来自 storyboard 的描述字段（时长、画面描述等）  
- `status`（至少：`pending` / `generating` / `awaiting_review` / `approved` / `rejected` 等精简子集）  
- `approved_video_asset_id`（可空）  
- `sort_order`, 时间戳  

### 3.2 ReferenceSlot

- `id`, `project_id`, `shot_id`  
- `slot_type = first_frame`  
- `required = true`  
- `status`: `missing` | `generating` | `ready` | `failed` …  
- `selected_asset_id`  
- 可选：`generation_prompt_artifact_id`  

### 3.3 Asset

- `id`, `project_id`, `media_type` (`image`|`video`)  
- `storage_uri`, 基础元数据  
- 本切片不做完整版本平台  

### 3.4 GenerationJob

复用现表；`job_type` 区分 image/video；幂等键示例：

- `{workflow_run_id}:shot1:image:gen{n}`  
- `{workflow_run_id}:shot1:video:gen{n}`  

### 3.5 Artifact

新增类型：`video_prompt`（及如需要的 `image_prompt`）。

## 4. Media Provider

### 4.1 模式

| 模式 | 配置 | 行为 |
|---|---|---|
| mock | `MEDIA_MODE=mock` | 占位文件写入 `storage/`，Job 成功 |
| real | `MEDIA_MODE=real` + `IMAGE_*` / `VIDEO_*` | 单一可配置 HTTP 适配器；缺 Key 明确报错 |

另：`IMAGE_API_KEY/BASE_URL/MODEL`、`VIDEO_API_KEY/BASE_URL/MODEL`。

### 4.2 执行约束

- 进程内执行；**submit 与 await 分节点**  
- 先持久化 Job 再外部提交  
- 超时/5xx 有限退避；await 对已 succeeded 可安全重放  
- `build_video_prompt` 默认 mock（可复用内容 LLM 开关，非必须真模型）

## 5. API

### 5.1 新增

```text
GET  /api/v1/projects/{project_id}/shots
GET  /api/v1/shots/{shot_id}
GET  /api/v1/shots/{shot_id}/reference-slots
GET  /api/v1/assets/{asset_id}
POST /api/v1/projects/{project_id}/shot-reviews
```

### 5.2 审核分流

| 关口 | 端点 | 等待状态 |
|---|---|---|
| 内容 | `POST .../reviews` | `awaiting_review` |
| 镜头 | `POST .../shot-reviews` | `awaiting_shot_review` |

错关口或状态不匹配 → **409**。  
`progress` 展示媒体阶段与终态 `shot_approved`。

本切片不做 upload / select-asset 写接口。

## 6. 错误处理

| 类型 | 行为 |
|---|---|
| Job 失败 | Run=`failed` + `last_error`；本切片优先支持新开 run |
| 镜头 reject 缺 redo_from | 422 |
| 真 Provider 失败 | 有限重试后 failed |
| graph.invoke 异常 | 同 A/B：FAILED、不写成功 ReviewDecision |

## 7. 测试与 DoD

### 7.1 必须（mock）

1. Happy → `shot_approved`，有 Shot、Slot ready、image+video Asset  
2. reject `video` → 重跑视频段 → 通过；first_frame 保留  
3. reject `first_frame` → 重跑图+视频 → 通过  
4. 镜头审处重启 resume  
5. image/video submit 幂等  
6. 回归内容链与 409  

真媒体：`@pytest.mark.media`，默认 skip。

### 7.2 DoD

- [x] 主图内容审后进入单镜闭环，终态 `shot_approved`  
- [x] Shot / ReferenceSlot / Asset / Job 主路径可用  
- [x] 默认 mock 测试绿；`MEDIA_MODE` 可切换  
- [x] 内容审与镜头审 API 分流正确  
- [x] README / `.env.example` 更新  
- [x] 本 spec 审阅通过并产出 plan  

## 8. 与前后切片关系

- 接在 B 的 `content_approved` 路径之后（approve 后继续，而非停住）  
- 切片 D：多镜并行与限流；已取代本节的成功终态，对外统一为 `shots_approved`  
- 其后：声音、FFmpeg、前端  

## 9. 自检纪要

- 终态明确为 `shot_approved`，与内容 `content_approved` 事件可并存但对外成功终态以前者为准  
- 镜头 `redo_from` 仅两档，避免范围膨胀  
- 幂等键绑定 `shot1` + gen 代数，与内容 `gen{n}` 模式一致  
