# AI 视频生成系统 — 切片 A：骨架验证设计规格

> **日期：** 2026-12-08  
> **状态：** 已实现；实施计划已执行，切片 A 于 2026-12-08 通过 DoD 验收
> **依据：** `AI视频生成系统_需求分析与系统设计说明书.md`  
> **Superpowers 阶段：** brainstorming → design（本文件）→ writing-plans（审阅通过后）

## 1. 目标与范围

### 1.1 目标

交付一条**可测试的薄垂直切片**，验证说明书中最高风险的编排能力，而不是完整成片能力：

- LangGraph 主流程编排
- PostgreSQL Checkpointer 持久化
- 人工审核 interrupt / resume
- 媒体副作用节点与等待节点分离及幂等
- 业务库（Project / Artifact / Job / Review）与 Graph State 分离

### 1.2 已确认约束

| 项 | 决策 |
|---|---|
| 切片定位 | 骨架验证（方案 1：薄垂直切片单体） |
| 验收面 | 仅 API + pytest，无前端 |
| 基础设施 | Docker Compose 仅 PostgreSQL；本地目录模拟对象存储；无 Redis / 独立 Worker |
| 内容节点 | 全 mock / fixture，不调用真实 LLM |
| 媒体任务 | 进程内 mock GenerationJob |

### 1.3 非目标（本切片明确不做）

- React / 任何前端页面
- 真实 LLM、生图、生视频、TTS Provider
- Redis、任务队列框架、独立 Worker 进程
- MinIO / 云对象存储
- Shot、ReferenceSlot、Asset、CompositionJob 完整模型与 API
- 多镜头并行、SSE/WebSocket、用户鉴权体系
- FFmpeg 真合成与成片导出
- 通用 Agent 平台、可视化编排器

成功标准是**编排可靠性被证明**，不是“看起来能生成视频”。

## 2. 架构

### 2.1 运行时拓扑

```text
FastAPI (API + 启动/恢复工作流)
    ├── LangGraph 主图 ──► PostgreSQL Checkpointer
    ├── 业务服务 (Project / Artifact / Review / Job / Event) ──► PostgreSQL
    ├── Mock Agent Runtime (fixture Artifact)
    └── Mock Media Task Service (进程内，写 GenerationJob + 本地文件)
            └── storage/ (本地对象存储根目录，gitignore)
```

- Compose 只启动 Postgres；API 默认本机运行（可选容器化，非必须）。
- 模块化单体；`packages/` 表示逻辑边界，不要求一开始可独立发布。

### 2.2 逻辑目录

```text
apps/api/           # FastAPI 入口与路由
packages/domain/    # 模型、枚举、仓储接口与实现
packages/workflow/  # LangGraph 主图与节点
packages/agents/    # mock runtime / fixtures
infra/docker/       # compose + Postgres
storage/            # 本地对象存储（gitignore）
tests/              # pytest，以集成测试为主
docs/superpowers/   # specs 与后续 plans
```

### 2.3 职责边界

| 单元 | 做什么 | 不做什么 |
|---|---|---|
| FastAPI | HTTP 契约、启动 run、提交审核并 resume | 不内嵌业务长逻辑 |
| LangGraph | 阶段顺序、interrupt、分支回退 | 不存大段内容或媒体二进制 |
| Domain services | 业务事实 CRUD、状态枚举、幂等创建 Job | 不直接调用外部付费 API（本切片为 mock） |
| Mock Agent Runtime | 按契约返回结构化 Artifact | 不编排项目阶段 |
| Mock Media | 创建/推进 GenerationJob、写占位文件 | 不决定是否进入合成或审核 |

## 3. 主图设计

### 3.1 节点序列

```text
create_or_load_context
  → understand_brief              # mock → CreativeBrief Artifact
  → produce_content_bundle        # mock → content stub Artifact(s)
  → await_content_review          # LangGraph interrupt
  → submit_mock_media_job         # 副作用：创建 GenerationJob（幂等）
  → await_media_completion        # 只读 Job；可安全重放
  → mark_ready_for_compose        # 占位终态，不执行 FFmpeg
```

### 3.2 分支与重做

- **approve：** 离开 interrupt，进入 `submit_mock_media_job`。
- **reject：** 写入 `ReviewDecision`；相关 Artifact 标记 `rejected` 或 `superseded`；回到 `produce_content_bundle`（局部重做，不从 brief 无差别重跑）。
- Graph State 仅存引用：`project_id`、`workflow_run_id`、`artifact_ids`、`job_ids`、`review_id`、阶段枚举与必要决策摘要。

### 3.3 副作用分离

- `submit_mock_media_job`：唯一允许“创建外部/假外部任务”的节点；必须先落库再“提交”。
- `await_media_completion`：只查询 `GenerationJob`；已成功则前进；禁止在此节点新建 Job。
- 幂等键示例：`{workflow_run_id}:mock_media:v1`。同一键已存在 Job 时复用，禁止第二条。

## 4. 数据模型（切片裁剪）

### 4.1 本切片实体

**Project**

- `id`, `title`, `source_prompt`, `status`
- 可选配置：`target_duration`, `aspect_ratio`, `resolution`, `frame_rate`, `language`（给默认值）
- `created_at`, `updated_at`
- 创作简报以 Artifact 为准；Project 上可冗余短摘要，非权威源

**WorkflowRun**

- `id`, `project_id`, `thread_id`, `status`, `current_stage`
- `started_at`, `finished_at`, `last_error`
- 约束：**同一项目仅允许一个 active run**
- **约定：** `thread_id == str(workflow_run.id)`，不再维护第二套 ID 映射

**Artifact**

- `id`, `project_id`, `artifact_type`, `title`, `version_number`
- `status`: `draft` | `pending_review` | `approved` | `rejected` | `superseded`
- `content_json`（本切片以 JSONB 为主）, `schema_version`
- `created_by_task_id`, `created_at`

**GenerationJob**

- `id`, `project_id`, `workflow_run_id`
- `job_type`（本切片固定 mock 媒体类型）
- `status`: `created` | `queued` | `submitted` | `running` | `succeeded` | `failed`（按需子集）
- `idempotency_key`（唯一）
- `provider`, `provider_task_id`（假 ID）
- 请求摘要、结果 URI（指向 `storage/`）、时间戳、错误信息

**ReviewDecision**

- `id`, `project_id`, `workflow_run_id`
- `target_type` / `target_id`（内容关口；可指向 Artifact 或 run-stage）
- `decision`: `approve` | `reject`
- `comment`, `created_at`

**WorkflowEvent**

- `id`, `project_id`, `workflow_run_id`
- `event_type`, `payload_json`, `created_at`
- 用于 progress 与排障

### 4.2 延后实体

Shot、ReferenceSlot、Asset、AssetUsage、CompositionJob — 后续切片再建。本切片用**单个 mock GenerationJob** 代表“媒体生产已发生”。

## 5. API 契约

```text
POST   /api/v1/projects
GET    /api/v1/projects/{project_id}
GET    /api/v1/projects/{project_id}/progress
POST   /api/v1/projects/{project_id}/runs
POST   /api/v1/projects/{project_id}/reviews
GET    /api/v1/projects/{project_id}/artifacts
GET    /api/v1/artifacts/{artifact_id}
GET    /api/v1/generation-jobs/{job_id}
GET    /api/v1/projects/{project_id}/events
```

### 5.1 行为要点

- `POST /runs`：若已有 active run，返回 **HTTP 409**，响应体包含现有 `workflow_run_id`；不创建第二个 active run。
- `POST /reviews`：body 含 `decision`（`approve`|`reject`）与可选 `comment`；写 `ReviewDecision` 后 resume graph。仅当 Run 处于 `awaiting_review` 时接受，否则 409。
- 进度以**业务库**为准对外展示；Checkpointer 负责执行恢复。
- Project / WorkflowRun 在切片 A 使用的状态子集：`created` → `running` → `awaiting_review` → `running` → `ready_for_compose`；失败为 `failed`；驳回重做时保持 `running`/`awaiting_review` 循环。
- 本切片不做 pause/cancel/SSE/镜头/合成 API。
- 鉴权：本切片**无鉴权**；正式用户体系后置。

## 6. 错误处理与恢复

| 类型 | 行为 |
|---|---|
| 等待审核 | interrupt；Project/Run → `awaiting_review`；progress 可查 |
| 用户驳回 | 记录决策；Artifact 失效/取代；回到 `produce_content_bundle` |
| 瞬时基础设施失败 | 有限重试；仍失败则 Run=`failed` + `last_error`；不自动重提媒体 |
| mock 契约失败 | 立即失败并记事件；不进入审核 |
| submit 重放 | 幂等键命中已有 Job → 复用 |

恢复路径：

1. 审核：API reviews → resume。
2. 进程重启：同 DB + 同 `thread_id` 继续；对外进度读业务库。
3. await 节点重放：只读 Job，已成功则前进。

## 7. 测试与 Definition of Done

### 7.1 必须覆盖的集成测试

1. Happy path：创建 → 运行 → 待审 → approve → Job 成功 → 终态 `ready_for_compose`
2. Reject path：reject → 新 content Artifact（旧版 `superseded`/`rejected`）→ 再审 → approve → `ready_for_compose`
3. Restart resume：interrupt 处新 app 实例 + 同 DB → 仍可审核 resume
4. Idempotent submit：submit 二次进入仍只有 1 条 GenerationJob
5. API 契约：progress / artifacts / events 可读且稳定；重复 `POST /runs` 得 409

另：幂等键、状态枚举、fixture schema 的单元测试。

### 7.2 DoD

- [x] `docker compose -f infra/docker/docker-compose.yml up -d` 可启动 Postgres
- [x] 上述 API 可用
- [x] 主图 7 节点含 interrupt 跑通
- [x] 核心集成测试通过
- [x] README 说明：起库、跑 API、跑测试
- [x] 本 design spec 已审阅通过；implementation plan 已执行

## 8. 与说明书的关系

- 遵守说明书 **0.2 架构原则** 与 **0.3 暂不建设** 清单。
- 对应说明书 **Phase 0** 的核心验证，并带上 Phase 1 中 Artifact/Review 的最小子集。
- 说明书第 18 节未决项在本切片中的落地：
  - 任务队列 / Redis：**本切片不引入**
  - 对象存储：**本地目录**
  - Checkpointer：实施计划中核验当前 LangGraph Postgres Checkpointer 包与版本
  - 真 Provider：**本切片全部 mock**

## 9. 后续切片（本文件不展开实现）

在骨架验证通过后，建议顺序：

1. 内容创作真 LLM / 多 Artifact 类型
2. Shot + ReferenceSlot + 单镜头真/半真媒体闭环
3. 多镜头并行与限流
4. 声音 + FFmpeg 合成
5. 前端工作台与稳定性

每个后续切片应重新走 spec → plan → implement，避免一次吞下整份说明书。
