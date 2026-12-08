# AI 视频生成系统 — 切片 B：内容创作闭环设计规格

> **日期：** 2026-12-08  
> **状态：** 已实现，待合并；实施计划见 `docs/superpowers/plans/2026-12-08-ai-video-content-slice.md`
> **前置：** 切片 A（骨架验证）已合并至 `master`  
> **依据：** `AI视频生成系统_需求分析与系统设计说明书.md`、切片 A spec  
> **Superpowers 阶段：** brainstorming → design（本文件）→ writing-plans（审阅通过后）

## 1. 目标与范围

### 1.1 目标

在切片 A 已验证的 LangGraph 持久化、人工 interrupt、Artifact 与失败恢复之上，交付**内容创作主链路**：

- 将一句话需求展开为多类型内容 Artifact
- 一次内容总审（批准 / 驳回并指定重做起点）
- 默认 mock 内容生成，配置可切换 OpenAI 兼容真 LLM
- 终态停在 **`content_approved`**，不进入媒体生产

### 1.2 已确认约束

| 项 | 决策 |
|---|---|
| 实现路径 | 方案 1：在现有主图上替换内容段、去掉媒体尾巴 |
| 模型 | `CONTENT_LLM_MODE=mock`（默认）或 `real` |
| 审核 | 一次总审；reject 时 **必填** `redo_from` |
| 调研 | 无真实搜索；结构化 Research Artifact（含 sources 占位与事实/推断区分） |
| 终点 | `content_approved`（不跑 mock 媒体 Job） |
| 验收面 | API + pytest；无前端 |

### 1.3 非目标

- 真实联网搜索
- Shot / ReferenceSlot / Asset 表与镜头工作台
- 生图 / 生视频 / TTS / FFmpeg
- 分阶段多 interrupt 审核
- 前端、Redis、多模型市场
- 通用 Agent 协商平台

## 2. 主图与 Artifact

### 2.1 节点序列

```text
create_or_load_context
  → understand_brief          # creative_brief
  → research                  # research
  → story                     # story_outline
  → script                    # script
  → dialogue                  # dialogue
  → storyboard                # storyboard（镜头列表 JSON；本切片不落 Shot 表）
  → await_content_review      # LangGraph interrupt
  → mark_content_approved     # 终态 content_approved
```

相对切片 A：

- 删除主路径上的 `submit_mock_media_job`、`await_media_completion`、`mark_ready_for_compose`
- 终态由 `ready_for_compose` 改为 **`content_approved`**

### 2.2 驳回与局部重做

- resume payload：`{ "decision": "approve"|"reject", "comment": str|null, "redo_from": str|null }`
- `reject` 时 `redo_from` 必填，取值：
  `brief` | `research` | `story` | `script` | `dialogue` | `storyboard`
- 映射到节点：`brief→understand_brief`，其余同名节点
- 从 `redo_from` 对应节点起（含自身）重跑至总审；该起点及下游旧 Artifact 标记 `superseded`（或 `rejected`）；上游保持不变
- `approve`：当前轮次内容链 Artifact 标记 `approved`，进入 `mark_content_approved`

### 2.3 Artifact 类型

| `artifact_type` | 内容要点 |
|---|---|
| `creative_brief` | 创作简报、约束、默认画幅/时长等 |
| `research` | 要点、sources（可占位）、事实 vs 推断 |
| `story_outline` | 主线、冲突、结构、情感弧 |
| `script` | 结构化剧本 |
| `dialogue` | 旁白/对白/独白段落 |
| `storyboard` | 有序镜头列表（时长、画面描述、与台词关联字段） |

状态机沿用切片 A：`draft` | `pending_review` | `approved` | `rejected` | `superseded`。

规则：

- 进入总审前，本轮内容链产物应为 `pending_review`（可在 storyboard 完成后统一标记）
- 通过则批量 `approved`
- 驳回重做时，自 `redo_from` 起下游先失效再生成新版本

### 2.4 Graph State

仅存引用：`project_id`、`workflow_run_id`、各步骤 `*_artifact_id`、`revision_note`、`redo_from` 等；正文在业务库 Artifact。

## 3. Agent Runtime 与 Provider

### 3.1 统一任务接口

```text
run_content_step(
  role,
  project_id,
  workflow_run_id,
  input_artifact_ids,
  constraints,
) -> AgentTaskOutput
```

- `role`：`brief` | `research` | `story` | `script` | `dialogue` | `storyboard`
- 输出经 Pydantic/JSON Schema 校验；失败后最多再试 1 次（共 2 次尝试）
- Agent **不**修改工作流路由；只写 Artifact
- 上下文只注入必要上游 Artifact

### 3.2 Provider

| 模式 | 配置 | 行为 |
|---|---|---|
| mock | `CONTENT_LLM_MODE=mock`（默认） | 确定性 fixture，基于 prompt 与上游摘要 |
| real | `CONTENT_LLM_MODE=real`，以及 `CONTENT_LLM_API_KEY`、`CONTENT_LLM_BASE_URL`、`CONTENT_LLM_MODEL` | OpenAI 兼容 Chat Completions + 结构化输出 |

- 缺 Key 却为 `real`：首次调用（或应用启动校验）返回明确错误
- 本切片只实现一个 OpenAI 兼容适配器

### 3.3 幂等

各内容节点使用稳定 `created_by_task_id`：`{workflow_run_id}:{role}:gen{generation}`。  
`generation` 从 0 起；每次因 `redo_from` 触及该 role 时加 1。同一 `(run, role, generation)` 重放只复用已有 Artifact，不新建。

## 4. API 与状态

### 4.1 保留

- `POST/GET /api/v1/projects`
- `GET .../progress`
- `POST .../runs`（active run 409；失败 run 可重开）
- `GET .../artifacts`、`GET /api/v1/artifacts/{id}`
- `GET .../events`
- `POST .../reviews`

### 4.2 变更

- `POST .../reviews`：reject 时 **必填** `redo_from`，否则 **422**
- `progress` / 项目状态：阶段覆盖新节点；成功终态 **`content_approved`**
- 主路径不再创建 `GenerationJob`；`GET /generation-jobs/{id}` 可保留但不作为 B 验收依赖
- 可选：`GET .../artifacts?type=` 过滤（实现成本低则做）

### 4.3 枚举扩展

`ProjectStatus` / `WorkflowRunStatus` 增加 `content_approved`；可保留 `ready_for_compose` 枚举供后续切片，但 B 主路径不进入。

## 5. 错误处理

| 类型 | 行为 |
|---|---|
| Schema 校验失败 | 有限重试后 Run=`failed` + `last_error` |
| 真 LLM 超时/5xx | 有限退避后失败；半成品不得 `approved` |
| 总审等待 | interrupt；`awaiting_review` |
| reject 缺 `redo_from` | 422 |
| graph.invoke 异常 | 延续 A：落 FAILED、事件、不写成功 ReviewDecision |

## 6. 测试与 DoD

### 6.1 必须（mock）

1. Happy path → 六类 Artifact 齐全 → approve → `content_approved`
2. reject `redo_from=story` → 故事及下游新生、上游保留 → 再 approve
3. 总审处进程重启后 resume
4. Provider 单元：mock schema 合法；real 客户端用 httpx mock
5. 回归：409 active run；失败后可新开 run；内容节点重放幂等

真 LLM：`@pytest.mark.llm`，默认 skip。

### 6.2 DoD

- [x] 内容主图跑通至 `content_approved`
- [x] 默认 mock 测试全绿；模式可配置切换
- [x] reject + `redo_from` 可用
- [x] 主路径无媒体 Job
- [x] README / `.env.example` 已更新
- [x] 本 spec 审阅通过并产出 implementation plan

## 7. 与说明书及切片 A 的关系

- 对应说明书内容创作阶段 + Phase 2 的主体，调研不做真搜索（本切片明确裁剪）
- 复用 A 的 Checkpointer、审核恢复、失败落库、thread_id 校验
- 后续切片 C 再挂 Shot 表与媒体生产，从 `content_approved` 继续

## 8. 后续切片（不在本文实现）

1. Shot + ReferenceSlot + 单镜头媒体闭环  
2. 多镜头并行与限流  
3. 声音 + FFmpeg  
4. 前端工作台  
