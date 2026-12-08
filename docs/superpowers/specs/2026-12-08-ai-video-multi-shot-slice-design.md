# AI 视频生成系统 — 切片 D：多镜并行与限流设计规格

> **日期：** 2026-12-08  
> **状态：** 已实现/待合并；实施计划见 `docs/superpowers/plans/2026-12-08-ai-video-multi-shot-slice.md`  
> **前置：** 切片 A（骨架）、切片 B（内容链）、切片 C（单镜媒体闭环，终态曾为 `shot_approved`）  
> **依据：** 需求说明书 Phase 4 主体；切片 C spec  
> **Superpowers：** brainstorming → design（本文件）→ writing-plans → 实现

## 1. 目标与范围

### 1.1 目标

在内容总审通过后，于**同一主图**上将 storyboard **全部镜头**（受硬上限约束）纳入媒体生产：

1. 物化多条 `Shot`（截断至上限）  
2. 每镜独立：`first_frame` Slot → 图 Job/Asset → 视频提示词 → 视频 Job/Asset → 镜头审  
3. 进程内并发上限限流  
4. 汇合后成功终态 **`shots_approved`**；部分 Job 失败则为 **`partial_failed`**

### 1.2 已确认约束

| 项 | 决策 |
|---|---|
| 实现路径 | 方案 1：主图 fan-out（LangGraph `Send` 或等价）+ 每镜媒体子链 + 汇合 |
| Provider | 默认 `MEDIA_MODE=mock`；可 `real`（沿用 C） |
| 镜头范围 | storyboard 全镜；`MAX_SHOTS_PER_PROJECT=8`（默认），超出截断 |
| 审核 | 每镜可并行待审；`shot-reviews` **必填** `shot_id` |
| 限流 | 进程内 `MEDIA_MAX_CONCURRENCY`（默认 2）；无 Redis Worker |
| Job 失败 | 该镜 `failed`，其他镜继续；汇合后可 `partial_failed` + 单镜 retry |
| Slot | 每镜仍仅 1 个必需 `first_frame`，无上传 UI |
| 验收 | API + pytest；无前端 |

### 1.3 非目标

- 公共素材库、跨镜共享 ReferenceSlot、AssetUsage 复杂治理  
- 镜头生产工作台 / 审核中心前端  
- 独立 Redis/队列 Worker  
- TTS、FFmpeg、声音与视觉并行（留给后续切片）  
- 回退内容链行为（B 的内容 `redo_from` 保持）

## 2. 主图与并行

### 2.1 媒体段流程

内容 `await_content_review`：

- `reject` → 同切片 B  
- `approve` → 写内容链 `approved` + 事件 `content_approved`，Run 保持进行中，然后：

```text
materialize_all_shots          # 按 storyboard 创建 Shot，截断至 MAX_SHOTS
  → fan-out Send(shot_i)       # 每镜一条并行分支
      ensure_first_frame_slot
      → submit_image_job       # 受 MEDIA_MAX_CONCURRENCY 约束
      → await_image_job
      → bind_first_frame_asset
      → build_video_prompt
      → submit_video_job       # 同上限流
      → await_video_job
      → await_shot_review     # 每镜独立 interrupt
      → shot_branch_done       # approve；或 reject 后同镜 redo 再汇入
  → join_shots
      → 全部 approved → mark_shots_approved
      → 存在 failed 且无进行中/待审 → mark_partial_failed
```

切片 C 的单镜线性链（`materialize_shot_1` … `mark_shot_approved`）由本切片替换；**主路径不再写入 `shot_approved`**（枚举可保留以兼容旧数据/测试清理）。

### 2.2 镜头驳回（按镜）

- 端点：`POST /api/v1/projects/{id}/shot-reviews`  
- Body **必填** `shot_id`；缺省或无效 → **422**  
- 仅恢复**该镜**对应 interrupt；镜非待审 / 错关口 → **409**  
- reject 时 **必填** `redo_from` ∈ `first_frame` | `video`，否则 **422**  
- `first_frame`：该镜从 `submit_image_job`（或等价安全入口）重跑；图/视频 gen 递增  
- `video`：该镜从 `build_video_prompt` 或 `submit_video_job` 重跑；保留该镜 first_frame Asset  
- **不影响**其他镜的生产或待审状态  

### 2.3 状态约定

| 条件 | Project / active Run |
|---|---|
| 内容已过、媒体进行中（无待审） | `running`（可辅以事件区分阶段） |
| 存在至少一镜 `awaiting_review` | `awaiting_shot_review` |
| 全部镜头 `approved` | **`shots_approved`**（成功终态） |
| 至少一镜 `failed`，且无镜仍在 generating / awaiting_review | **`partial_failed`** |
| 未归因单镜的图级崩溃 | `failed`（同 A/B） |

- 事件 `content_approved` 仍可表示内容关已过。  
- C 的成功终态 `shot_approved`：**主路径停写**；对外多镜（含仅 1 镜的项目）统一 `shots_approved`。

### 2.4 Graph State

- 全局：`project_id`、`workflow_run_id`、内容链 artifact ids 等保留。  
- 每镜分支局部：`shot_id`、`shot_number`、slot/job/asset/`video_prompt` ids、`media_generations`（键 `first_frame`|`video`）。  
- 不在 state 存二进制。  
- **实现约束（writing-plans 必须核验）：** 多 interrupt 并行时，resume 必须能按 `shot_id` 精确命中一条分支；若当前 LangGraph 版本无法安全实现，须在 plan 中写明降级方案（例如：生产并行、审核串行化），**不得**编码到一半再砍范围。

### 2.5 限流

- 配置：`MEDIA_MAX_CONCURRENCY`（默认 `2`）。  
- 作用域：进程内信号量（或等价），包裹 image/video 的 **submit**（及 mock 即时执行路径）。  
- await/poll、审核 interrupt **不**占用该并发槽（避免人工等待堵死队列）。

## 3. 数据模型

### 3.1 Shot

- 沿用 C 表结构；**增加** `(project_id, shot_number)` **唯一约束**。  
- `shot_number`：来自 storyboard，物化时 1…N（N≤`MAX_SHOTS_PER_PROJECT`）。  
- `status`：至少 `pending` | `generating` | `awaiting_review` | `approved` | `rejected` | **`failed`**。  
- `approved_video_asset_id` 在镜头 approve 时写入。

### 3.2 ReferenceSlot / Asset / Artifact

- 与 C 相同：每镜一个必需 `first_frame`；`video_prompt` Artifact 按镜创建。  
- 不做跨镜共享 Slot。

### 3.3 GenerationJob

- 幂等键：

```text
{workflow_run_id}:shot{n}:image:gen{g}
{workflow_run_id}:shot{n}:video:gen{g}
```

- 不再使用写死的 `shot1` 作为唯一形态（C 单镜键在迁移/兼容上可忽略；新主路径一律 `shot{n}`）。

### 3.4 物化与截断

- `materialize_all_shots` 读取 storyboard `shots` 列表，按顺序取前 `MAX_SHOTS_PER_PROJECT` 条创建/复用 Shot。  
- 若原列表更长：写事件 `shots_truncated`（payload 含 `original_count`、`kept_count`）。

## 4. Media Provider

- 沿用切片 C 的 mock/real 切换与 submit/await 分节点、先落 Job 再外部提交。  
- 本切片增量：所有 submit 路径遵守 `MEDIA_MAX_CONCURRENCY`。  
- 真 Provider 的跨进程 poll 局限（C 已记录）本切片不扩大为 Redis；默认验收仍为 mock。

## 5. API

### 5.1 变更与新增

```text
POST /api/v1/projects/{project_id}/shot-reviews
     # body: decision, comment?, redo_from?, shot_id  (shot_id 必填)

POST /api/v1/shots/{shot_id}/retry
     # 仅 status=failed；重新 fan-out 该镜媒体段；否则 409

GET  /api/v1/projects/{project_id}/shots          # 沿用，须反映多镜状态
GET  /api/v1/shots/{shot_id}
GET  /api/v1/shots/{shot_id}/reference-slots
GET  /api/v1/assets/{asset_id}
```

`ShotReviewCreate`：在 C 的 `redo_from` 规则上增加 **必填** `shot_id`（approve/reject 均需要，以便定位 interrupt）。

### 5.2 审核分流

| 关口 | 端点 | Run 状态门闩 |
|---|---|---|
| 内容 | `POST .../reviews` | `awaiting_review` |
| 镜头 | `POST .../shot-reviews` | `awaiting_shot_review`（且目标镜为待审） |

错关口 → **409**。  
`progress`：列出每镜状态、相关 Jobs；终态展示 `shots_approved` / `partial_failed`。

### 5.3 配置

`.env.example` 增加：

```env
MEDIA_MAX_CONCURRENCY=2
MAX_SHOTS_PER_PROJECT=8
```

（`MEDIA_MODE` 与 `IMAGE_*` / `VIDEO_*` 沿用 C。）

## 6. 错误处理

| 类型 | 行为 |
|---|---|
| 单镜 Job 失败（有限重试后） | 镜=`failed`；他镜继续；不因此整 Run=`failed` |
| 汇合时有 failed、无进行中/待审 | Run/Project=`partial_failed` |
| 项目仍为 `partial_failed` 时 `POST /runs` | **409**。失败镜头的媒体与 checkpoint 都在原运行上，不能新开运行；须先 `POST /shots/{id}/retry` |
| `retry` 非 failed 镜 | 409 |
| `retry` 时最新运行不是该镜媒体所属的 `partial_failed` 运行 | **409**（存在更新的无关运行） |
| `retry` 已把镜头改为 pending、运行改为 running 后 `graph.invoke` 失败 | 镜头收回 `failed`，运行收回 `partial_failed`，再返回 **500**，以便再次 retry |
| 镜头审缺 `shot_id` / 非法 `redo_from` | 422 |
| 镜不存在、非待审、重复审 | 409 |
| 超 `MAX_SHOTS` | 截断 + `shots_truncated`，不报错中断 |
| 未归因单镜的 graph 异常 | Run=`failed`；不写成功 ReviewDecision |

## 7. 测试与 DoD

### 7.1 必须（mock）

1. Happy：≥2 镜全部通过 → `shots_approved`；每镜 Slot ready + image/video Asset + Jobs  
2. 两镜同时待审，分别带 `shot_id` 通过  
3. 一镜 reject `video`，另一镜可先通过且不受影响  
4. 注入一镜 Job 失败 → 该镜 `failed`，另一镜可完成 → `partial_failed`；`retry` 后可再汇合成功  
5. `MEDIA_MAX_CONCURRENCY=1` 下多镜仍能正确完成（行为正确；可选断言未超额并行）  
6. storyboard >8 → 只物化 8 + `shots_truncated`  
7. 回归：内容链、内容/镜头关口 409、幂等键含 `shot{n}`  
8. 真媒体：`@pytest.mark.media` 默认 skip  

### 7.2 DoD

- [x] 主图 fan-out 多镜媒体 + 汇合；成功终态 `shots_approved`  
- [x] 单镜失败隔离 + `partial_failed` + failed 镜 retry  
- [x] `MEDIA_MAX_CONCURRENCY` / `MAX_SHOTS_PER_PROJECT` 配置生效；默认 mock  
- [x] `shot-reviews` 必填 `shot_id`；关口分流正确  
- [x] 上述测试绿；README / `.env.example` 更新  
- [x] 本 spec 审阅通过并产出 plan（含多 interrupt resume 核验结论）  

### 7.3 验收说明（2026-12-08）

- `pytest tests -q --basetemp tests/.tmp-pytest`：125 passed，1 skipped（`@pytest.mark.media` 默认跳过）。
- 主图没有 `materialize_shot_1` / `mark_shot_approved`。全部镜头 `approved` 时，`join_shots` 把 Run/Project 写成 `shots_approved`。
- 单镜通过仍写事件 `shot_approved`，这是该镜里程碑，不是项目成功终态。枚举值保留，用来兼容旧数据。  

## 8. 与前后切片关系

- **取代**切片 C 的「仅第 1 镜 + 终态 `shot_approved`」主路径语义；C 的 Shot/Slot/Asset/Media Provider 实现复用并扩展。  
- 切片 E：按镜 TTS 与视觉并行（独立 `audio_status`）；其后 FFmpeg 成片、前端。  

## 9. 自检纪要

- 成功终态统一为 `shots_approved`，避免「单镜一套、多镜一套」双终态。  
- 限流只占 submit 槽，避免人工审核占满并发。  
- 多 interrupt 按 `shot_id` resume 列为 plan 硬前置，防止实现中期被迫降级却无文档。  
- 幂等键从 `shot1` 升级为 `shot{n}`，与全镜范围一致。  
