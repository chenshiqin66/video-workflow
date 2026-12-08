# AI 视频生成系统 — 切片 E：按镜声音闭环设计规格

> **日期：** 2026-12-08  
> **状态：** 自检完成，待用户审阅  
> **前置：** 切片 A–D（内容链 + 多镜视觉，终态 `shots_approved` / `partial_failed`）  
> **依据：** 需求说明书声音生产阶段；「台词通过后即可配音，不必等全部镜头视频」  
> **Superpowers：** brainstorming → design（本文件）→ writing-plans（审阅通过后）

## 1. 目标与范围

### 1.1 目标

内容总审通过后，在**同一主图**上与视觉生产 **并行** 完成按镜 TTS：

1. 每镜解析对白文本（dialogue Artifact + `dialogue_ref`）  
2. 有文本 → speech Job → audio Asset  
3. 无文本 → `audio_skipped`（非失败）  
4. 声音就绪与视觉终态 **解耦**；成片汇合留给切片 F（FFmpeg）

### 1.2 已确认约束

| 项 | 决策 |
|---|---|
| 挂点 | 内容 `approve` 后并行；不把 TTS 串在 `shots_approved` 之后 |
| 实现路径 | 方案 1：父图 fan-out 视觉 `shot_branch` **与** `audio_branch` |
| 粒度 | 按镜一条音轨 |
| 人工审 | **本切片不审声音** |
| 空对白 | `audio_skipped` |
| Provider | 默认 `AUDIO_MODE=mock`；可 `real` |
| 限流 | `AUDIO_MAX_CONCURRENCY`（默认 2），不与 `MEDIA_MAX_CONCURRENCY` 抢槽 |
| 验收 | API + pytest；无前端 |

### 1.3 非目标

- 声音人工审、上传配音、多说话人时间轴  
- FFmpeg / 成片 / 视觉+声音联合终态  
- Redis Worker、前端  
- 改变 D 的视觉审、`shot_id` resume、`shots_approved` 语义  

## 2. 主图并行

### 2.1 流程

内容 `await_content_review` `approve` 后（与 D 相同：写内容 `approved` + `content_approved` 事件）：

```text
materialize_all_shots
  → Send ×N  shot_branch     # 视觉，同 D
  → Send ×N  audio_branch    # 本切片，无 interrupt
```

`audio_branch`：

```text
resolve_dialogue_text
  → 无文本 → audio_skipped，分支结束
  → 有文本 → submit_speech_job → await_speech_job → bind audio Asset（audio_ready）
  → Job 失败 → audio_failed，不失败视觉分支
```

- 视觉仍 `join_shots` → `shots_approved` / `partial_failed`。  
- 声音全部 `ready` 或 `skipped` → 事件 `audio_ready`；存在 `audio_failed` → 事件 `audio_partial_failed`（名称可实现时微调，语义不变）。  
- **禁止**因声音失败改写已成立的视觉 Run 终态。

### 2.2 Run 状态

- `awaiting_shot_review` / `shots_approved` / `partial_failed` **仍只反映视觉**。  
- 声音用 progress 汇总字段，避免与镜头审门闩抢状态。

### 2.3 限流

- `AUDIO_MAX_CONCURRENCY` 仅包裹 speech **submit**。  
- await/poll 不占槽。

## 3. 数据模型

### 3.1 Shot 增量

- `audio_status`: `pending` | `generating` | `ready` | `skipped` | `failed`  
- `audio_asset_id`: 可空 UUID  

视觉 `Shot.status` 含义不变。

### 3.2 Asset / Job

- `MediaType` 增加 `audio`  
- Job：`job_type=speech`  
- 幂等键：`{workflow_run_id}:shot{n}:speech:gen{g}`  

### 3.3 对白解析

- 读当前非 superseded 的 dialogue Artifact。  
- 用镜 `dialogue_ref` 定位片段；缺 ref 或空文本 → skipped。  
- 不在本切片重写 dialogue schema（若 mock 结构不足以按镜切分，plan 中用最小约定：按 `shot_number` 或 `dialogue_ref` 字段匹配）。

## 4. Audio Provider

| 模式 | 配置 | 行为 |
|---|---|---|
| mock | `AUDIO_MODE=mock` | 占位音频写入 `storage/`，Job 成功 |
| real | `AUDIO_MODE=real` + `AUDIO_API_*` | HTTP 适配器；缺 Key 明确失败 |

沿用 C 的 submit/await 分节点、先落 Job。真 Provider 跨进程 poll 局限同 C，默认验收 mock。

## 5. API

```text
POST /api/v1/shots/{shot_id}/audio-retry   # 仅 audio_status=failed；否则 409
```

- Shot 读模型带出 `audio_status`、`audio_asset_id`。  
- `progress` 增加 `audio_status` 汇总 + 每镜声音字段。  
- **无** `audio-reviews`。  
- 镜头审端点与门闩不变。

`.env.example`：

```env
AUDIO_MODE=mock
AUDIO_API_KEY=
AUDIO_API_BASE_URL=
AUDIO_API_MODEL=
AUDIO_MAX_CONCURRENCY=2
```

## 6. 错误处理

| 类型 | 行为 |
|---|---|
| 单镜 TTS 失败 | 镜 `audio_failed`；视觉与其他镜继续 |
| 无对白 | `audio_skipped` |
| audio-retry 非 failed | 409 |
| 真 TTS 缺 Key / 有限重试后失败 | 该镜 `audio_failed` |
| 内容 redo 后新 run | 新幂等键；旧 speech Job 不复用 |
| 未归因图异常 | 能落到单镜则镜 failed；否则同 D |

## 7. 测试与 DoD

### 7.1 必须（mock）

1. Happy：≥2 镜；有对白 → audio Asset `ready`；无对白 → `skipped`；视觉 `shots_approved`；progress 声音汇总 `ready`  
2. 声音可在视觉仍 `awaiting_shot_review` 时完成（不阻塞镜头审）  
3. 一镜 TTS 失败 → `audio_failed`；视觉仍可通过；`audio-retry` 后该镜 `ready`  
4. 回归：`shot-reviews`+`shot_id`、关口 409、视觉 `partial_failed`  
5. `@pytest.mark.audio` 真 TTS 默认 skip  

### 7.2 DoD

- [ ] 内容过后视觉/声音并行 fan-out；声音无人工审  
- [ ] 按镜 speech Job/Asset 或 skipped  
- [ ] 视觉终态语义不变；progress 可看声音  
- [ ] audio-retry 仅 failed  
- [ ] 测试绿；README / `.env.example`  
- [ ] 本 spec 审阅通过并产出 plan  

## 8. 与前后切片关系

- 接在 D 的视觉 fan-out 旁路，不替换 `join_shots`。  
- 切片 F：视觉齐 + 声音齐 → Composition / FFmpeg。  
- 其后：前端工作台。  

## 9. 自检纪要

- 声音失败不降级 `shots_approved`，避免两条并行链互相污染终态。  
- 无审声音，避免第三套 interrupt 与 `awaiting_shot_review` 抢门闩。  
- 空对白 skipped，避免 mock 分镜大量假失败。  
