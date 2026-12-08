# AI 视频生成系统 — 切片 F：成片合成设计规格

> **日期：** 2026-12-08  
> **状态：** 自检完成，待用户审阅  
> **前置：** 切片 A–E（内容链 + 多镜视觉 + 按镜声音；视觉终态 `shots_approved` / `partial_failed`）  
> **依据：** 需求说明书成片阶段；E 规格「视觉齐 + 声音齐 → Composition / FFmpeg」  
> **Superpowers：** brainstorming → design（本文件）→ writing-plans（审阅通过后）

## 1. 目标与范围

### 1.1 目标

在视觉全部通过、每镜声音为 `ready` 或 `skipped` 时，把各镜视频与对白音轨合成一条成片：

1. `join_shots` 视觉成功汇合后 **自动试一次** `compose_if_ready`  
2. 声音未齐则停在 `shots_approved`，稍后 `POST .../compose` 补跑  
3. 成功终态 **`composed`**（事件 `compose_succeeded`）；合成失败 **不** 降级视觉终态

### 1.2 已确认约束

| 项 | 决策 |
|---|---|
| 齐套门槛 | 全部物化镜视觉 `approved`，且 `audio_status` ∈ `ready` \| `skipped` |
| `partial_failed` | **不成片** |
| 触发 | 方案甲：汇合后自动试一次；未齐则 `POST /compose` |
| 成功终态 | `composed`（新）。`ready_for_compose` 主路径不写 |
| 合成失败 | 保持 `shots_approved`；progress `composition_status=failed`；可再 POST |
| 人工审 | **本切片不审成片** |
| Provider | 默认 `COMPOSE_MODE=mock`；可 `ffmpeg` |
| 实现 | `join_shots` 成功分支调用与 API **同一** `compose_if_ready`；无合成子图、无 interrupt |
| 齐套信号 | **只读镜头行**，不读 `audio_ready` 事件 |
| 验收 | API + pytest；无前端 |

### 1.3 非目标

- 成片人工审、前端工作台  
- 残片拼接、多机位、字幕烧录、配乐  
- Redis Worker  
- 回改内容链、视觉 `shot-reviews`、`audio-retry` 语义  
- 把 TTS 或合成串成第三条人工审门闩  

## 2. 主图

### 2.1 流程

```text
join_shots
  → 视觉 partial_failed / 图失败：结束（不成片）
  → 视觉全部 approved：先写 shots_approved，再 compose_if_ready
       → 声音已齐且合成成功 → composed + 事件 compose_succeeded
       → 声音未齐 → 保持 shots_approved，结束
       → 合成失败 → 保持 shots_approved + composition failed，结束
```

`POST /compose` 再次调用 **同一** `compose_if_ready`（抬高 compose generation）。不要 `Send` 合成子图，不要为等待声音增加 interrupt。

同一轮 approve 镜头审后，调用方可能只看到最终 `composed`（自动合成成功），看不到中间的 `shots_approved`。这是预期。

### 2.2 状态

| 情况 | Project / active Run |
|---|---|
| 视觉齐、声音未齐，或合成失败 | `shots_approved` |
| 合成成功 | **`composed`** |
| 视觉有失败镜 | `partial_failed` |
| 未归因图崩溃 | `failed`（同 D） |

- `shots_approved` 时：禁止 `POST /runs`（沿用 D）；允许 `POST .../compose`。  
- `composed` 时：`POST /runs` 与再次 `POST .../compose` 均为 **409**。  
- `ready_for_compose` 枚举可保留兼容，本切片主路径不写入。

### 2.3 门槛（只读库）

对本次物化的每条 Shot：

- `status == approved`  
- `audio_status` 为 `ready` 或 `skipped`  
- `ready` 必须有 `audio_asset_id`；`approved` 必须有 `approved_video_asset_id`

任一不满足：自动路径静默跳过合成（不写 `compose_failed`）；POST 路径 **409**。

`skipped`：按该镜 `duration_seconds` 生成等长静音；时长缺失或 ≤0 则该镜音轨长度 0，**整片仍可成功**，事件 payload 记录该镜。

## 3. 数据模型

### 3.1 progress

- `composition_status`：`idle` \| `ready` \| `failed`  
  - `idle`：尚未成功、也尚未失败（含声音未齐未尝试）  
  - `ready`：已有成功成片 Asset（此时 Run 应为 `composed`）  
  - `failed`：最近一次合成失败，Run 仍为 `shots_approved`  
- `composition_asset_id`：可空 UUID  

不把合成失败做成第三套 Run 终态。

### 3.2 Asset / Job

- `MediaType` 增加 `composition`  
- Job：`job_type=compose`  
- 幂等键：`{workflow_run_id}:compose:gen{g}`  
- 输出：`storage/{project_id}/compose/{job_id}.mp4`  

### 3.3 合成器

| 模式 | 配置 | 行为 |
|---|---|---|
| mock | `COMPOSE_MODE=mock` | 写占位 mp4；Job 成功 |
| ffmpeg | `COMPOSE_MODE=ffmpeg` + `FFMPEG_PATH` | 按镜：视频 +（音轨或等长静音），再按 `shot_number` 拼接；缺可执行文件明确失败 |

真 FFmpeg 跨进程/本机安装局限本切片不扩大为 Redis；默认验收 mock。

## 4. API

```text
POST /api/v1/projects/{project_id}/compose
```

| 条件 | HTTP |
|---|---|
| 视觉不是 `shots_approved`（含 `composed` / `partial_failed` / `failed` / 进行中） | 409 |
| 声音未齐 | 409 |
| 合成成功 | 200，body 含 `composition_asset_id`、Run `composed` |
| 合成业务失败（FFmpeg/mock 抛错、输出空） | **200**，body 标明失败；Run 仍 `shots_approved`；`composition_status=failed` |
| 未捕获进程异常 | 500；尽量保持 `shots_approved`，并记失败 |

无成片审核接口。progress / 项目读模型带出合成字段。

`.env.example`：

```env
COMPOSE_MODE=mock
FFMPEG_PATH=ffmpeg
```

## 5. 错误处理

| 类型 | 行为 |
|---|---|
| 自动试合成时声音未齐 | 保持 `shots_approved`；**不**写 `compose_failed` |
| POST 时声音未齐或视觉不对 | 409 |
| 合成执行失败 | 事件 `compose_failed`；`composition_status=failed`；generation 递增后可再 POST |
| `partial_failed` | 不成片 |
| 已 `composed` 再合成或新开 Run | 409 |
| 未归因图异常 | Run=`failed`（同 D） |

## 6. 测试与 DoD

### 6.1 必须（mock）

1. Happy：≥2 镜视觉通过且声音齐 → 自动成片 → `composed` + composition Asset + Job 幂等键含 `:compose:gen`  
2. 一镜 TTS 先失败：视觉 `shots_approved`、无成片；`audio-retry` 后 `POST compose` → `composed`  
3. `partial_failed` 不能成片（自动与 POST 均不）  
4. 注入合成失败 → 仍 `shots_approved` + `composition_status=failed`，再 POST 成功 → `composed`  
5. 回归：`shot-reviews`+`shot_id`、待审期 `audio-retry`、关口 409、声音失败不降级视觉终态  
6. `@pytest.mark.compose` 真 FFmpeg 默认 skip  

### 6.2 DoD

- [ ] `join_shots` 成功后自动试合成；未齐不失败视觉  
- [ ] `POST /compose` 与自动路径同一门槛函数  
- [ ] 成功 `composed`；失败保持 `shots_approved`  
- [ ] 齐套只读 Shot 行；skipped 补静音  
- [ ] 测试绿；README / `.env.example`  
- [ ] 本 spec 审阅通过并产出 plan  

## 7. 与前后切片关系

- 接在 E 的视觉终态之后，不替换 `join_shots` 的视觉判定。  
- 其后：前端工作台、真成片调参、导出下载。  

## 8. 自检纪要

- 合成失败不写成 `failed` / `partial_failed`，避免与图崩溃、单镜视频失败混同。  
- 不订阅 `audio_ready` 事件：该事件在 `audio_partial_failed` 之后不会因 retry 翻新。  
- 不用合成子图 + `Send`：全项目一次任务，却会撞上终态 Run 的 checkpoint 坑。  
- `composed` 后禁止新开 Run，避免两套成片。  
