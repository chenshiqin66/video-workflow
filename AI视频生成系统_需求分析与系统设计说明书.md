# AI 视频生成系统：需求分析与系统设计说明书

> **文档版本：** 1.0  
> **编写日期：** 2026-12-08  
> **文档用途：** 提供给 Coding Agent，作为编写实施计划（Plan）和后续开发的产品与技术依据。  
> **项目性质：** 全新项目（Greenfield）。  
> **核心技术方向：** LangGraph + 专业 Agent Runtime + Media Workers。

---

## 0. 给 Coding Agent 的执行说明

### 0.1 项目边界

这是一个全新项目。不得假设存在任何可复用的旧 Agent、旧工作流引擎、旧 Electron 应用或既有业务代码。不要迁移、兼容或复刻其他项目中的 LongTaskAgent，也不要将其作为本项目的基础。

本说明书是当前已确认的产品和架构基线。Coding Agent 应在此基础上：

1. 检查当前代码仓库及运行环境，确认是否为空仓库，以及已经存在的技术约束。
2. 基于本说明书编写一份可执行的 `PLAN.md`，拆分阶段、模块、任务依赖、测试策略和验收条件。
3. 对技术细节进行必要的官方文档核验，尤其是 LangGraph 当前版本的持久化、人工中断、并行执行和恢复 API。
4. 先完成最小端到端垂直切片，再逐步扩展功能，不要一次性搭建庞大的通用 Agent 平台。
5. 如果遇到本说明书没有规定的实现细节，优先采用简单、可测试、易维护的方案，并在 `PLAN.md` 或架构决策记录中说明理由。只有存在真正阻断开发的业务歧义时才提出问题。

### 0.2 不可偏离的架构原则

- **LangGraph 管理项目业务流程**，包括阶段顺序、分支、并行、等待人工审核、局部返工和恢复。
- **专业 Agent 负责创作任务**，不负责重新编排整个项目。
- **普通服务和 Worker 负责确定性媒体任务**，例如生图、生视频、语音合成、下载、转码和最终合成。
- **项目成果以结构化 Artifact 保存**，Agent 之间通过 Artifact ID 传递成果，不通过聊天历史传递项目事实。
- **业务数据、媒体文件、工作流检查点分别存储**，LangGraph State 不作为项目文件仓库。
- **采用模块化单体 + 异步 Worker**，第一版不拆成大量微服务。
- **不建设通用可视化节点编排器**，工作流由代码定义。
- **不建设通用多 Agent 协商平台**，专业 Agent 通过明确的输入输出契约协作。
- **所有外部媒体生成调用都必须具备任务 ID、状态记录、幂等保护和可恢复能力**。

### 0.3 第一版暂不建设的内容

除非实现核心流程确实需要，不要主动扩展为以下系统：

- 通用 Agent 创建、发布、市场或多租户平台。
- 面向用户的可视化节点/连线工作流编辑器。
- Agent 之间无边界的自主协商、A2A 协议体系或万能 Supervisor Agent。
- 一开始就采用微服务、Kubernetes 或复杂分布式部署。
- 同时引入 LangGraph 与 Temporal 两套业务工作流引擎。
- 完整的专业级非线性视频剪辑软件或复杂时间线编辑器。
- 企业级数字资产管理、版权管理、复杂素材版本治理系统。
- 为每个简单 LLM 调用都创建一个自主 Agent。

---

# 1. 项目概述

## 1.1 产品定位

本项目是一个根据用户一句话创作意图，自动完成内容创作、视觉与声音生产、人工审核及最终视频合成的 AI 视频生产系统。

用户提供一句自然语言需求，系统负责将其转化为可生产的视频项目，并通过专业创作 Agent 和媒体生成 Worker 完成各阶段任务。用户在关键内容和成片质量关口进行审核、修改或批准。

本产品不是单一聊天机器人，也不是只负责调用视频生成 API 的简单前端。它是一条具有明确阶段、可并行子任务、异步媒体任务、人工介入和断点恢复能力的内容生产流水线。

## 1.2 核心输入与输出

**输入：**

- 用户的一句话视频创作需求。
- 用户可选提供的补充约束，例如目标时长、画幅、风格、受众、语气、输出语言等。
- 用户上传或项目中已有的参考资料（可选）。

**输出：**

- 一部完成剪辑和合成的最终视频文件。
- 与视频相关的项目成果：调研资料、故事大纲、剧本、台词、分镜、提示词、参考素材、镜头视频、配音音频、审核记录等。

视频时长、画幅、分辨率、帧率、语言等不在架构层面写死，应在项目配置中定义；第一版可采用产品默认值，但必须保持配置可扩展。

## 1.3 产品目标

1. 用户只需提供一句话，即可启动从创意到成片的生产流程。
2. 背景调研、故事构思、剧本、台词和分镜等内容创作任务有清晰的成果交付和审核关系。
3. 系统能够将分镜拆分为多个镜头任务，并针对每个镜头独立准备参考素材、生成视频和审核。
4. 同一项目中的多个镜头能够并行生产，并受到服务商并发限制和系统资源限制的控制。
5. 视觉生产与声音生产能够在满足依赖条件后并行执行。
6. 用户能够在关键阶段暂停流程、修改成果、驳回镜头并局部返工。
7. 发生程序重启、外部服务失败或任务超时后，系统能够从持久化状态恢复，而不是丢失整个项目。
8. 全流程有清晰的进度、任务状态、异常信息和成本/调用记录。

## 1.4 成功标准

第一版至少应能稳定完成一条端到端路径：

`一句话输入 → 调研 → 故事 → 剧本 → 台词 → 分镜 → 人工审核 → 参考素材准备 → 多镜头视频生成 → 镜头人工审核 → 配音 → 最终合成 → 成片交付`

第一版不以支持海量用户或极高并发为目标；优先保证流程正确、产物可追踪、失败可恢复、局部可重做。

---

# 2. 用户与核心使用流程

## 2.1 主要用户

第一版主要面向单个创作者或小型创作团队。用户不需要理解 Agent、Graph、Worker、API 等技术概念，只需要管理创作意图和产出质量。

## 2.2 典型用户流程

1. 用户输入一句话，创建视频项目。
2. 系统解析创作要求，整理缺失信息和默认约束。
3. 系统执行背景调研并生成结构化资料。
4. 系统构思故事主线、冲突、情感弧线和叙事结构。
5. 系统撰写剧本，再设计旁白、对白或独白。
6. 系统根据台词和画面意图生成分镜，包含镜头时长、画面描述和镜头顺序。
7. 用户审核故事/剧本/台词/分镜。用户可以批准、修改或要求重做。
8. 系统分析视觉需求，建立公共参考素材和镜头专属参考素材需求。
9. 对每个镜头检查参考素材：可复用已有素材；缺少的素材按需生成或由用户上传。
10. 参考素材就绪后，系统自动生成该镜头的视频提示词并提交视频生成任务。
11. 镜头视频生成完成后进入审核中心，用户可以通过、驳回或提出修改意见。
12. 视频镜头审核与声音生产可以并行进行。
13. 所有镜头通过审核且声音素材就绪后，系统准备最终合成。
14. 用户确认合成，系统完成音画合成、字幕、音乐和成片质量检查。
15. 用户预览并导出最终视频。

## 2.3 用户控制原则

- 用户负责创作方向、关键内容质量和最终审核。
- 系统负责执行计划、任务调度、素材准备、生成任务、状态跟踪和自动恢复。
- 不要求用户逐个批准普通的中间生成任务；默认允许参考图生成完成后自动进入下一步。
- 在内容质量和成片质量的关键关口保留人工审核。
- 用户的修改应尽可能触发局部重做，不得无理由重跑整个项目。

---

# 3. 业务流程设计

## 3.1 总体业务流程

项目主流程由代码定义，建议分为四个业务阶段：

### A. 内容创作阶段

`需求理解 → 背景调研 → 故事构思 → 剧本撰写 → 台词设计 → 分镜设计 → 人工审核`

该阶段以内容质量为核心。专业 Agent 可以在单个任务内部进行有限的思考、工具调用、质量评估和修改，但不能自行跳过项目阶段或启动后续媒体生产。

### B. 视觉生产阶段

`视觉规划 → 公共素材准备 → 镜头专属素材准备 → 镜头提示词生成 → 镜头视频生成 → 镜头审核`

该阶段以确定性任务执行、并行调度、素材关联和异常恢复为核心。

### C. 声音生产阶段

`读取已审核台词 → 旁白/对白语音合成 → 音频检查与整理 → 声音素材就绪`

声音生产在台词审核通过后即可开始，不必等待所有镜头视频生成完毕。

### D. 最终合成与交付阶段

`等待视觉与声音素材齐备 → 生成合成计划 → 人工确认 → FFmpeg 合成 → 质量检查 → 交付`

## 3.2 项目主图

项目主图负责跨阶段协调，不应承载每个镜头内部的所有细节。

```mermaid
flowchart TD
    A[创建项目 / 输入一句话] --> B[需求理解]
    B --> C[背景调研]
    C --> D[故事构思]
    D --> E[剧本撰写]
    E --> F[台词设计]
    F --> G[分镜设计]
    G --> H{内容审核}
    H -->|修改| I[定位受影响成果并重新执行]
    I --> G
    H -->|通过| J[启动媒体生产]
    J --> K[视觉生产子图]
    J --> L[声音生产子图]
    K --> M{全部镜头审核通过?}
    M -->|否| K
    M -->|是| N[等待声音就绪]
    L --> N
    N --> O[准备最终合成]
    O --> P{用户确认合成}
    P -->|否| O
    P -->|是| Q[视频合成]
    Q --> R[成片质量检查]
    R --> S[交付]
```

实现时可按实际需要把主图拆成多个子图或节点，但必须保留上述业务职责和阶段边界。

## 3.3 内容创作子流程

| 顺序 | 环节 | 执行类型 | 输入 | 输出 |
|---|---|---|---|---|
| 1 | 需求理解 | LLM 任务节点 | 用户原始需求、项目配置 | 结构化创作简报 |
| 2 | 背景调研 | 专业 Agent | 创作简报 | 调研资料、来源记录、事实要点 |
| 3 | 故事构思 | 专业 Agent | 调研资料、创作简报 | 故事大纲、叙事结构、情感弧线 |
| 4 | 剧本撰写 | 专业 Agent | 故事大纲、调研资料 | 完整剧本 |
| 5 | 台词设计 | 专业 Agent 或受控 LLM 节点 | 已审核剧本 | 旁白、对白、独白及时间/段落信息 |
| 6 | 分镜设计 | 专业 Agent | 台词、视觉方向、目标时长 | 结构化 Shot 列表 |
| 7 | 内容审核 | 人工审核节点 | 当前成果及质量摘要 | 批准、修改意见或驳回 |

要求：

- 背景调研涉及真实人物、历史或事实内容时，必须保存来源信息，并将事实、推断和创作性表达尽量区分。
- 故事、剧本、台词和分镜必须以 Artifact 形式保存。
- 内容审核不通过时，优先定位被修改的成果以及受影响的下游成果，不应从需求理解阶段无差别重跑。
- 台词与分镜必须建立明确关联，能够追溯某个镜头来源于哪段台词。

## 3.4 视觉生产子流程

视觉生产分为项目级视觉规划和镜头级生产两部分。

### 3.4.1 项目级视觉规划

Visual Director 或受控 LLM 节点根据已审核分镜，生成：

- 统一视觉风格规范。
- 角色清单和人物视觉要求。
- 场景清单和场景视觉要求。
- 关键物件清单。
- 公共参考素材需求。
- 每个镜头的参考素材需求。

公共素材包括可能被多个镜头引用的人物三视图、固定场景、重要物件等。

### 3.4.2 镜头级生产

每个镜头作为一个独立生产任务，建议按以下步骤执行：

1. 读取镜头内容、台词、时长、画面描述和视觉规范。
2. 读取该镜头所需 Reference Slots。
3. 为每个 Slot 查找已有可用素材。
4. 已存在合适素材则建立引用关系；不存在则创建生图任务或提示用户上传。
5. 需要生成的多个参考素材可并行执行。
6. 检查必需插槽是否全部就绪。
7. 构建/生成适用于当前视频模型的提示词和生成参数。
8. 将提示词、参考素材 ID 和参数提交给视频生成服务。
9. 等待外部任务完成，保存视频 Asset。
10. 创建人工 Review，等待用户批准或驳回。
11. 驳回时保留原提示词、素材和视频结果，按用户反馈局部重做。
12. 通过后将镜头标记为可参与最终合成。

### 3.4.3 公共素材与镜头专属素材

**公共素材：** 项目中可被多个镜头引用的素材，例如人物三视图、固定场景、关键道具。

**镜头专属素材：** 为某个具体镜头准备的首帧、尾帧、特殊构图或临时道具图等。

两类素材都统一存储为 Asset。区别通过素材归属、用途和 AssetUsage 关系体现，不建立互相隔离的两套文件系统。

规则：

- 公共素材可以被多个 Shot 的 ReferenceSlot 引用。
- 镜头专属素材默认只服务对应 Shot，但不限制以后被其他镜头复用。
- 镜头引用素材时只建立关系，不复制文件。
- 更换被多个镜头引用的公共素材时，必须提示受影响镜头；第一版可由用户确认是否批量更新。
- 第一版只实现轻量级素材引用和修改提醒，不做复杂素材版本依赖管理。

### 3.4.4 Reference Slot 设计

ReferenceSlot 表示某个镜头或项目需要的一项参考素材用途，不等同于 Asset 文件本身。

每个 Slot 至少包含：

- `slot_id`
- `project_id`
- `shot_id`（公共素材需求可以为空）
- `slot_type`：character_turnaround、character_reference、scene、prop、first_frame、last_frame、style_reference、other 等
- `description`：该参考图的作用和期望内容
- `required`：是否为生成视频的必需素材
- `status`：missing、searching、generating、ready、failed、skipped
- `selected_asset_id`：当前选中的素材
- `generation_prompt_artifact_id`：如需生成，关联生图提示词成果

ReferenceSlot 应支持以下操作：

- 从项目素材中选择。
- AI 生成图片。
- 上传图片。
- 替换当前图片。
- 查看素材用途和被哪些镜头引用。

用户在镜头工作台中点击“AI 生成”时，应在当前镜头上下文中打开轻量生成面板；生成完成后自动填入对应 Slot，不要求用户跳转到独立素材管理工作流。

## 3.5 声音生产子流程

声音生产在台词审核通过后即可开始，与视觉生产并行。

职责包括：

- 根据台词区分旁白、人物对白、独白等类型。
- 生成或选择对应语音参数。
- 提交 TTS 任务。
- 保存音频文件及其元数据。
- 检查音频时长、静音、失败或缺段情况。
- 形成可供最终合成使用的音频素材清单。

第一版不要求建立复杂的多轨音频编辑器，但必须能够将语音片段与对应台词/镜头关联。

## 3.6 最终合成流程

启动最终合成必须满足：

- 所有必需镜头均已通过审核。
- 所需旁白/对白音频已完成。
- 必需背景音乐或其他音频素材已就绪，或明确允许缺省。
- 镜头顺序和时序信息完整。
- 所有被引用的媒体文件均可读取。

系统先生成 Composition Plan，内容包括镜头顺序、视频片段、音频片段、字幕、音乐、画幅、分辨率、帧率和转场等。用户确认后由合成 Worker 执行。

第一版采用 FFmpeg 完成基本剪辑、拼接、音画合成、字幕、背景音乐和导出；不建设专业级时间线编辑器。

---

# 4. Agent 体系与执行规范

## 4.1 Agent 设计原则

本系统采用“专业角色 + 明确任务契约 + 受限工具权限”的方式组织 Agent。

每个专业 Agent：

- 有明确的职责和目标。
- 有清晰的输入 Artifact 和项目约束。
- 只访问完成当前任务所需要的上下文。
- 只使用授权工具。
- 产出符合定义 Schema 的结果。
- 能报告 completed、needs_input 或 failed。
- 不拥有整个项目的流程控制权。

Agent 不允许自行跳过项目阶段、修改全局工作流状态或擅自启动其他专业 Agent。需要调用其他业务阶段时，由 LangGraph 决定。

## 4.2 第一版专业角色清单

| Agent / 模块 | 职责 | 类型 | 主要输出 |
|---|---|---|---|
| Research Agent | 搜索、阅读、整理背景资料和事实来源 | 专业 Agent | Research Artifact |
| Story Architect Agent | 设计故事主线、冲突、结构和情感弧线 | 专业 Agent | Story Outline Artifact |
| Script Writer Agent | 根据故事大纲撰写完整剧本 | 专业 Agent | Script Artifact |
| Dialogue Agent | 设计连贯旁白、对白和独白 | 专业 Agent 或受控 Agent | Dialogue Artifact |
| Storyboard Agent | 根据台词设计镜头拆分和镜头信息 | 专业 Agent | Storyboard Artifact / Shot 列表 |
| Visual Director | 定义统一视觉方向、角色/场景/物件需求 | 专业 Agent 或受控 LLM 节点 | Visual Plan Artifact |
| Video Prompt Builder | 将镜头描述、参考图用途和视频模型要求组合为视频提示词 | 受控 LLM 节点 | Video Prompt Artifact |
| Quality Evaluator | 按明确标准检查成果并输出问题 | 评估模块/Agent | Evaluation Artifact |

不要为了形式统一而把所有表格中的模块都实现为自主 Agent。对于输入输出明确、无须工具探索的内容转换，优先使用普通 LLM 任务节点。

## 4.3 统一任务契约

所有 Agent 应遵循统一的任务执行接口。建议使用 Pydantic 定义请求与响应模型；字段可按项目实际需要扩展。

```python
from typing import Any, Literal
from pydantic import BaseModel, Field


class AgentTaskInput(BaseModel):
    task_id: str
    project_id: str
    objective: str
    input_artifact_ids: list[str] = Field(default_factory=list)
    constraints: dict[str, Any] = Field(default_factory=dict)
    output_schema: str


class AgentTaskOutput(BaseModel):
    task_id: str
    status: Literal["completed", "needs_input", "failed"]
    output_artifact_ids: list[str] = Field(default_factory=list)
    summary: str = ""
    issues: list[str] = Field(default_factory=list)
    error_message: str | None = None
```

接口约束：

- `input_artifact_ids` 只传本任务必需的成果引用，不传完整项目历史。
- Agent 通过 Artifact Service 读取成果，不直接访问不受限制的项目文件路径。
- Agent 的输出成果由 Artifact Service 保存，并返回 ID。
- Agent 的工具权限由角色配置控制。
- `needs_input` 表示需要用户补充信息或处理，不等同于程序失败。
- Agent 不直接修改其他 Agent 的成果；修改应创建新 Artifact 版本或新的 Artifact。

## 4.4 Agent 内部执行边界

Agent 可以在其任务内部：

- 进行有限的推理和计划。
- 使用授权的搜索、读取、分析或内容处理工具。
- 进行有限轮次的自我检查与修改。
- 输出结构化成果、问题和需要用户处理的事项。

Agent 不可以：

- 重新规划项目整体阶段。
- 自行触发其他业务阶段或媒体任务。
- 无限循环或不受限制地调用工具。
- 把完整项目资料无差别塞入自身上下文。
- 将未审核的草稿当作已审核成果传递给下游。

## 4.5 Agent Runtime

Agent Runtime 是应用内部的专业 Agent 执行模块，负责：

- Agent 注册与角色配置。
- Prompt/Skill 加载。
- 模型调用适配。
- 工具注入与权限约束。
- 上下文构造。
- 结构化输出校验。
- 有限轮次执行与超时控制。
- 执行日志、模型调用记录和错误归一化。

LangChain 可以用于 Agent 构建、模型和工具集成；也允许通过模型厂商 SDK 直接调用模型。不得为了使用 LangChain 而把整个业务系统绑定到某一种 Agent 抽象。

---

# 5. 系统架构设计

## 5.1 总体架构

采用模块化单体（Modular Monolith）+ 独立异步 Worker 的部署方式。

```mermaid
flowchart TD
    UI[前端：项目工作台 / 镜头工作台 / 审核中心] --> API[FastAPI 应用服务]
    API --> WF[LangGraph 工作流编排层]
    WF --> AR[Agent Runtime]
    WF --> MS[Media Task Service]
    AR --> LLM[模型与工具适配器]
    MS --> Q[任务队列]
    Q --> MW[媒体 Worker]
    Q --> CW[合成 Worker]
    MW --> IMG[生图服务适配器]
    MW --> VID[生视频服务适配器]
    MW --> TTS[语音服务适配器]
    CW --> FFMPEG[FFmpeg]
    API --> DB[(PostgreSQL)]
    WF --> CK[(PostgreSQL Checkpointer)]
    AR --> DB
    MS --> DB
    MW --> OBJ[(对象存储)]
    CW --> OBJ
    API --> OBJ
    API --> REDIS[(Redis / 队列与通知)]
```

## 5.2 架构分层

### A. 前端交互层

提供项目创建、内容审核、镜头生产、镜头审核、合成预览和状态查看等功能。

### B. API / 应用服务层

使用 FastAPI（推荐）提供：

- 项目与成果 API。
- 工作流启动、暂停、恢复和取消接口。
- 人工审核接口。
- 素材上传、访问和引用接口。
- Generation Job 查询与管理接口。
- Composition Job 管理接口。
- SSE 或 WebSocket 状态推送。

### C. 工作流编排层

使用 LangGraph：

- 定义 Project Workflow 主图。
- 定义 Content Creation 子流程。
- 定义 Visual Production 子流程。
- 定义 Shot Production 子流程。
- 定义 Voice Production 子流程。
- 定义 Composition 子流程。
- 管理条件分支、并行执行、人工中断和恢复。

并非每个子流程都必须独立编译成一张图。以可维护性和测试便利为原则，避免过度拆分。

### D. Agent Runtime

提供受控专业 Agent 执行，不承担项目级流程路由。

### E. Media Task Service 与 Workers

为生图、生视频、TTS、文件下载、转码及视频合成提供确定性执行能力。

### F. 数据与基础设施

- PostgreSQL：业务数据、任务数据、审核记录、事件记录。
- LangGraph PostgreSQL Checkpointer：工作流检查点。
- 对象存储：图片、视频、音频和较大的成果文件。
- Redis/任务队列：媒体任务派发、并发协调或短期事件通知。
- FFmpeg：媒体处理和最终视频合成。

## 5.3 推荐技术栈

| 层 | 推荐方案 | 说明 |
|---|---|---|
| 前端 | React + TypeScript | 工作台和交互界面 |
| 后端 | Python + FastAPI | API、业务服务和编排入口 |
| 工作流 | LangGraph | 主流程、子流程、人工介入、恢复 |
| Agent 集成 | LangChain 按需 + 模型 SDK | 不强制所有 Agent 使用 LangChain |
| 数据库 | PostgreSQL | 业务事实和元数据 |
| Checkpointer | LangGraph PostgreSQL Checkpointer | 工作流持久化 |
| 文件存储 | S3 兼容对象存储 / MinIO | 图片、音频、视频和大文件 |
| 任务队列 | Redis + Worker 框架 | 媒体任务异步执行；具体库由实施计划评估 |
| 媒体处理 | FFmpeg | 拼接、转码、字幕和音画合成 |
| 状态推送 | SSE 优先，必要时 WebSocket | 展示执行进度和事件 |
| 测试 | pytest + 前端测试框架 | 单元、集成和端到端测试 |

技术版本应在实施时核验官方兼容矩阵并锁定依赖版本，不要在说明书中臆定未来版本号。

## 5.4 LangGraph 与任务队列的边界

LangGraph 是**业务工作流编排器**；任务队列是**媒体执行任务分发器**。

LangGraph 决定：

- 什么时候创建媒体任务。
- 哪些镜头可以并行。
- 哪些任务必须等待。
- 任务完成后进入什么业务阶段。
- 人工审核结果如何改变流程。

Media Task Service / Worker 决定：

- 如何提交模型服务请求。
- 如何传递参数和素材引用。
- 如何记录外部供应商任务 ID。
- 如何轮询或接收回调。
- 如何下载和保存结果。
- 如何处理超时、限流和重试。

Worker 不拥有项目级流程决策权，不允许自行跳过审核或直接触发最终合成。

第一版不引入 Temporal。不要同时维护 LangGraph 和 Temporal 两套业务工作流状态。未来如出现大规模分布式调度、跨服务长事务等明确需求，再单独评估。

---

# 6. 工作流状态与异步执行设计

## 6.1 工作流状态（Graph State）原则

Graph State 只保存跨节点执行需要的最小结构化信息，例如：

- `project_id`
- `workflow_run_id`
- `current_stage`
- `approved_artifact_ids`
- `shot_ids`
- `generation_job_ids`
- `review_ids`
- 必要的流程决策和错误摘要

不应将以下内容长期塞入 Graph State：

- Base64 图片或视频。
- 大型媒体文件二进制内容。
- 完整搜索网页内容和大段原文。
- 完整历史工具输出。
- 可通过 Artifact ID / Asset ID 重新读取的大型数据。

遵循“状态存引用，文件存对象，业务事实存数据库”的原则。

## 6.2 工作流持久化

- 每个项目运行实例必须拥有稳定的 `workflow_run_id`。
- 为 LangGraph 定义稳定且唯一的 `thread_id`，并明确它与 Project、WorkflowRun 的映射。
- 使用 PostgreSQL Checkpointer 保存 Graph 执行检查点。
- 项目业务状态仍由业务数据库维护，不能只依赖 Checkpointer。
- 应支持服务重启后查询项目当前状态并恢复未完成流程。
- 必须通过集成测试验证人工中断后恢复、程序重启后恢复和重复调用保护。

## 6.3 人工中断与恢复

以下阶段需要支持人工审核或输入：

- 内容成果审核：故事/剧本/台词/分镜（可按产品策略组合审核界面，但必须保留审批记录）。
- 镜头视频审核：每个镜头视频通过或驳回。
- 最终合成前确认。
- 缺少关键用户输入或素材时的待处理状态。

推荐使用 LangGraph interrupt/checkpointer 等能力实现暂停与恢复，但必须遵循当前版本官方对 interrupt 重放语义的要求。

**重要实现要求：** 外部副作用操作（例如提交生视频任务）与等待人工/外部事件应拆分为不同节点或采用经过验证的安全模式。不得在恢复时因节点重放而重复提交收费任务。

## 6.4 媒体任务生命周期

建议统一的 GenerationJob 状态：

- `created`：任务已创建。
- `queued`：等待 Worker 执行。
- `submitted`：已提交给外部服务，拿到外部任务 ID。
- `running`：外部服务正在执行。
- `succeeded`：已取得并保存结果。
- `failed`：任务失败。
- `retry_waiting`：等待重试。
- `cancel_requested`：已提出取消请求。
- `cancelled`：任务已取消。
- `needs_attention`：自动恢复失败，需要人工处理。

不同媒体供应商的状态必须映射到本地统一状态，不得让业务工作流直接依赖某一家服务商的原始状态字符串。

## 6.5 幂等、重试和异常处理

所有外部媒体调用必须：

- 有本地唯一 `job_id`。
- 有幂等键或等效的重复提交保护。
- 保存供应商、外部任务 ID、提交时间、请求摘要和结果引用。
- 对网络错误、限流等瞬时错误采用有限次数的退避重试。
- 对内容违规、参数错误、额度不足等不可重试错误明确标记并报告。
- 对超时任务提供状态查询或人工处理路径。
- 对已完成任务的重复通知做到幂等。

如果供应商不支持幂等键，必须在本地任务表中先持久化提交意图，并在重启后先检查该任务是否已经提交，避免重复付费。

## 6.6 并发和限流

- 多镜头并行数量由配置控制。
- 生图、生视频、TTS 可以分别设置并发上限。
- 应支持按模型/供应商配置限流，避免触发服务商配额限制。
- 单个镜头内部多个参考素材可并行准备。
- 不得因为一个镜头失败而取消其他无关镜头。
- 对同一个 Shot 同时只允许存在一个当前有效的视频生成执行分支，除非用户显式要求并行生成多个候选版本。

---

# 7. 核心数据模型

以下为逻辑数据模型，Coding Agent 应据此设计 SQLAlchemy/Pydantic 模型和迁移文件。具体字段可依据实现需要补充，但不应改变对象职责。

## 7.1 Project

表示一个完整视频项目。

建议字段：

- `id`
- `title`
- `source_prompt`
- `creative_brief_json`
- `status`
- `target_duration`
- `aspect_ratio`
- `resolution`
- `frame_rate`
- `language`
- `created_at`
- `updated_at`

## 7.2 WorkflowRun

表示一次项目工作流运行。

建议字段：

- `id`
- `project_id`
- `thread_id`
- `status`
- `current_stage`
- `started_at`
- `finished_at`
- `last_error`

项目可以有多次 WorkflowRun，但第一版应明确同一项目是否允许多个运行实例并行；默认建议同一项目只允许一个活动主运行，局部重做由该运行或专门的子运行管理。

## 7.3 Artifact

表示项目中的正式成果，例如调研报告、故事大纲、剧本、台词、分镜、视觉规划、提示词和质量报告。

建议字段：

- `id`
- `project_id`
- `artifact_type`
- `title`
- `version_number`
- `status`（draft、pending_review、approved、rejected、superseded）
- `storage_uri` 或 `content_json`
- `schema_version`
- `created_by_task_id`
- `created_at`

原则：小型结构化成果可以存 JSONB；大型文档或附件可存对象存储。需要可追踪的修改记录，但第一版不建设完整版本管理平台。

## 7.4 Shot

表示一个镜头，是视觉视频生产和审核的基本单元。

建议字段：

- `id`
- `project_id`
- `shot_number`
- `title`
- `dialogue_segment_id` 或 `source_artifact_id`
- `duration_seconds`
- `visual_description`
- `camera_direction`
- `motion_description`
- `video_prompt_artifact_id`
- `status`
- `approved_video_asset_id`
- `sort_order`
- `created_at`
- `updated_at`

镜头顺序必须可确定，并可按用户审核后的分镜顺序用于合成。

## 7.5 ReferenceSlot

表示项目或镜头需要的参考素材用途。

建议字段：

- `id`
- `project_id`
- `shot_id`（nullable，项目级公共需求为空）
- `slot_type`
- `description`
- `required`
- `status`
- `selected_asset_id`
- `generation_prompt_artifact_id`
- `created_at`
- `updated_at`

## 7.6 Asset

表示实际文件及其元数据。

建议字段：

- `id`
- `project_id`
- `asset_type`（image、video、audio、document、other）
- `storage_uri`
- `mime_type`
- `file_size`
- `width`
- `height`
- `duration_seconds`
- `metadata_json`
- `created_by_job_id`
- `created_at`

Asset 不应直接内嵌二进制数据到业务表。

## 7.7 AssetUsage

表示 Asset 被什么业务对象引用。

建议字段：

- `id`
- `asset_id`
- `project_id`
- `shot_id`（nullable）
- `reference_slot_id`（nullable）
- `usage_type`
- `created_at`

该关系支持一个公共素材被多个镜头引用。

## 7.8 GenerationJob

统一管理生图、生视频、TTS 等异步任务。

建议字段：

- `id`
- `project_id`
- `shot_id`（nullable）
- `reference_slot_id`（nullable）
- `task_type`（image_generation、video_generation、tts、media_processing）
- `provider`
- `model`
- `status`
- `idempotency_key`
- `provider_task_id`
- `input_json`
- `result_asset_id`
- `attempt_count`
- `max_attempts`
- `error_code`
- `error_message`
- `submitted_at`
- `completed_at`
- `created_at`
- `updated_at`

`input_json` 只保存参数摘要和 Artifact/Asset ID，不保存大型文件内容。

## 7.9 ReviewDecision

表示某个 Artifact、Shot 或 Composition 的人工审核结果。

建议字段：

- `id`
- `project_id`
- `target_type`（artifact、shot、composition）
- `target_id`
- `status`（pending、approved、rejected、changes_requested）
- `feedback`
- `reviewed_at`
- `reviewer_id`（第一版单用户可简化，但字段设计应可扩展）

## 7.10 CompositionJob

表示最终合成任务。

建议字段：

- `id`
- `project_id`
- `status`
- `composition_plan_json`
- `output_asset_id`
- `error_message`
- `created_at`
- `completed_at`

## 7.11 WorkflowEvent

记录项目阶段和重要业务事件，便于进度展示、追踪和排障。

建议字段：

- `id`
- `project_id`
- `workflow_run_id`
- `event_type`
- `entity_type`
- `entity_id`
- `payload_json`
- `created_at`

事件示例：stage_started、artifact_created、review_requested、review_approved、generation_submitted、generation_completed、generation_failed、shot_approved、composition_started、composition_completed。

---

# 8. 状态机设计

状态必须按不同对象分别管理，不要用单一 `status` 字段混合表达所有业务状态。

## 8.1 Project 状态

建议：

- `draft`
- `active`
- `waiting_for_review`
- `waiting_for_input`
- `media_production`
- `compositing`
- `completed`
- `failed`
- `cancelled`

## 8.2 Shot 状态

建议：

- `pending`
- `waiting_for_assets`
- `preparing_assets`
- `ready_for_video`
- `video_queued`
- `video_generating`
- `pending_review`
- `revision_requested`
- `approved`
- `blocked`

“已合成”不建议覆盖 Shot 的审核状态。是否已被某个 Composition 使用，可由 Composition 与 Shot 的关联或独立字段表示。

## 8.3 ReferenceSlot 状态

- `missing`
- `searching`
- `generating`
- `ready`
- `failed`
- `skipped`

只有 `required=false` 的插槽才允许在没有素材的情况下跳过。

## 8.4 Review 状态

- `pending`
- `approved`
- `rejected`
- `changes_requested`

“驳回”与“要求修改”可以在 UI 上合并为重新生成操作，但数据库应保留用户反馈和结果。

## 8.5 状态变更原则

- 状态只能通过明确的业务服务或工作流节点变更。
- 状态变更必须记录 WorkflowEvent。
- 非法状态跳转必须被拒绝并记录。
- 重新生成不能直接删除以前的 Job、Asset 和 Review 记录。
- 人工批准必须明确关联当时审核的 Artifact 版本或视频 Asset，避免后来内容改变却沿用旧批准。

---

# 9. 前端产品与交互要求

第一版不做复杂视频剪辑软件，重点是让用户高效控制生产过程。

## 9.1 主要页面

### A. 项目概览 / 生产总控台

展示：

- 项目总体阶段。
- 项目生产进度。
- 内容创作阶段状态。
- 视觉生产状态。
- 声音生产状态。
- 待审核事项。
- 失败和需要处理的任务。
- 最终合成状态。

提供启动、暂停、继续、取消等操作，但按钮状态必须基于真实后端状态。

### B. 内容创作工作区

展示调研、故事、剧本、台词和分镜成果。

要求：

- 能查看当前成果及其审核状态。
- 能编辑或提交修改意见。
- 能批准、驳回或要求重新生成。
- 能查看成果所引用的上游 Artifact。
- 用户修改上游成果后，系统提示可能受影响的下游成果。

### C. 镜头生产工作台

采用“镜头列表 + 当前镜头内容/视频预览 + 参考素材与生成配置”的工作区结构。

左侧镜头列表展示：镜头编号、台词摘要、时长、缩略图和状态。

中间区域展示：镜头描述、台词、提示词、视频预览及生成结果。

右侧区域展示：Reference Slots、当前素材、生成/选择/上传入口和视频生成参数。

交互要求：

- 选中镜头后，用户可以在当前工作区完成参考图选择和生成。
- 缺失参考图时，不跳转到独立素材管理流程。
- 参考图生成完成后自动填入对应 Slot。
- 显示哪些素材是公共素材，哪些是镜头专属素材。
- 支持单镜头重新生成视频。
- 显示任务真实状态和失败原因。

### D. 镜头审核中心

提供网格浏览和单镜头连续审核。

至少支持：

- 视频预览。
- 通过。
- 不通过/要求修改。
- 输入反馈。
- 根据反馈重新生成当前镜头。
- 通过后自动切换下一个待审核镜头。
- 查看当前视频使用的提示词和参考素材。

审核操作必须关联当前审核的视频 Asset，不能仅关联 Shot ID。

### E. 成片合成与交付

展示：

- 已通过镜头数量。
- 尚未通过的镜头。
- 音频素材是否齐备。
- 合成参数和预计输出配置。
- Composition Plan 摘要。
- 合成确认按钮。
- 合成进度、成片预览和导出入口。

第一版不提供复杂的自由拖拽时间线；镜头顺序来自已审核分镜，允许后续扩展简单的顺序调整能力。

## 9.2 自动化与人工关口

默认自动执行：

- 缺失参考图生成。
- 参考图生成后填入 Slot。
- 素材齐备后提交镜头视频生成。
- 多镜头并行派发。
- 视频生成后创建待审核项目。
- 镜头通过后加入合成候选序列。

默认需要人工操作：

- 内容创作成果的关键审核。
- 镜头视频审核。
- 最终合成前确认。

不应要求用户审核每一张普通参考图；但用户可以主动进入镜头工作台检查和替换参考图。

---

# 10. API 与模块边界

以下是建议的 API 资源边界，不要求路径完全一致，但业务能力必须存在。

## 10.1 项目

- `POST /projects`：创建项目。
- `GET /projects/{project_id}`：获取项目详情。
- `GET /projects/{project_id}/progress`：获取项目总进度。
- `POST /projects/{project_id}/runs`：启动工作流。
- `POST /projects/{project_id}/pause`：暂停可暂停的流程。
- `POST /projects/{project_id}/resume`：恢复流程。
- `POST /projects/{project_id}/cancel`：取消项目运行。

## 10.2 成果与审核

- `GET /projects/{project_id}/artifacts`：列出成果。
- `GET /artifacts/{artifact_id}`：读取成果。
- `POST /artifacts/{artifact_id}/reviews`：提交审核结果。
- `POST /artifacts/{artifact_id}/revision`：提交修改意见或编辑内容。

## 10.3 镜头与参考素材

- `GET /projects/{project_id}/shots`：获取镜头列表。
- `GET /shots/{shot_id}`：获取镜头详情。
- `GET /shots/{shot_id}/reference-slots`：获取参考插槽。
- `POST /reference-slots/{slot_id}/select-asset`：选择已有素材。
- `POST /reference-slots/{slot_id}/generate`：请求生成参考图。
- `POST /reference-slots/{slot_id}/upload`：上传素材。
- `POST /shots/{shot_id}/generate-video`：提交视频生成。
- `POST /shots/{shot_id}/reviews`：提交镜头审核结果。
- `POST /shots/{shot_id}/regenerate`：按反馈重新生成。

## 10.4 媒体任务

- `GET /generation-jobs/{job_id}`：读取任务状态。
- `POST /generation-jobs/{job_id}/cancel`：取消任务（若供应商支持）。
- `POST /webhooks/providers/{provider}`：供应商回调入口（如供应商支持）。

## 10.5 合成

- `POST /projects/{project_id}/composition/prepare`：生成合成计划。
- `POST /composition-jobs/{job_id}/approve`：确认开始合成。
- `GET /composition-jobs/{job_id}`：查询合成状态。

## 10.6 实时状态

优先使用 SSE 推送阶段状态、任务状态和审核待办；如前端交互确实需要双向实时通信，再采用 WebSocket。

---

# 11. 外部模型与服务适配

## 11.1 模型调用抽象

系统应将 LLM、图片生成、视频生成、TTS 服务通过适配器隔离。

不允许业务流程节点直接散落调用某个供应商的专有 SDK。推荐结构：

- `LLMProvider`：文本模型调用。
- `ImageGenerationProvider`：图片生成。
- `VideoGenerationProvider`：视频生成。
- `SpeechProvider`：语音合成。
- `MediaProcessor`：本地媒体处理。

具体 Provider 可按第一版实际使用的模型实现，不需要一开始支持所有供应商。

## 11.2 Provider 统一要求

各适配器至少提供：

- 输入参数模型。
- 提交任务接口。
- 返回本地统一 Job 信息和外部任务 ID。
- 查询任务状态接口，或处理回调。
- 取消接口（供应商支持时）。
- 结果下载/读取接口。
- 统一错误分类。

## 11.3 配置和密钥

- API Key 等敏感配置不得硬编码或提交到仓库。
- 使用环境变量或安全配置存储。
- 日志不得输出完整密钥、授权头或敏感请求内容。
- 第一版不必建设复杂模型市场或模型选择系统，但 Provider 接口应避免与单一供应商深度耦合。

---

# 12. 质量控制与内容依赖

## 12.1 内容质量

每类 Artifact 应有对应质量标准。例如：

- 调研：来源可追溯、事实与推断区分、关键时间线完整。
- 故事：主线明确、冲突清楚、情感弧线成立。
- 剧本：结构完整、叙事连贯、时长合理。
- 台词：自然、连贯、可朗读、情绪与内容匹配。
- 分镜：镜头可执行、画面描述明确、时长与台词匹配。

Quality Evaluator 负责提供结构化评估，但不可替代用户对核心创作成果的最终审核。

## 12.2 依赖与局部返工

必须记录下游成果所依赖的上游 Artifact、Shot、Asset 和 Prompt。

例子：

- 分镜引用台词版本 V2。
- 镜头 08 引用分镜某条记录。
- 镜头 08 视频引用提示词 Artifact 和若干参考 Asset。
- 最终合成引用通过审核的视频 Asset、声音 Asset 和字幕成果。

当上游内容改变时：

1. 识别受影响的下游成果。
2. 标记其状态为 stale/needs_update 或等效状态。
3. 提示用户受影响范围。
4. 只重新执行需要更新的任务。

第一版只实现必要的依赖引用和失效提示，不实现复杂的自动依赖图编辑器。

## 12.3 重新生成的约束

- 重新生成新结果时保留旧结果和原审核记录。
- 新结果生成后创建新的审核对象。
- 新结果未通过前，不自动替换已批准的视频 Asset。
- 用户明确批准新结果后，更新 Shot 当前采用的视频 Asset。
- 最终合成只使用当前有效且已批准的素材。

---

# 13. 非功能需求

## 13.1 可靠性

- 服务重启后，项目和媒体任务状态不得丢失。
- 外部任务回调允许重复到达，处理必须幂等。
- Worker 崩溃后，任务应能重新领取或进入需要处理状态。
- 一个镜头失败不应导致整个项目已完成镜头的结果丢失。
- 关键状态变化必须持久化。

## 13.2 可观测性

每个 Project、WorkflowRun、Agent Task、GenerationJob、Review 和 CompositionJob 应有可关联 ID。

至少记录：

- 开始和结束时间。
- 当前阶段和节点。
- Agent 使用的模型及调用次数。
- Token 或费用信息（供应商能提供时）。
- 外部任务 ID。
- 重试次数。
- 错误代码和错误摘要。
- 输出 Artifact / Asset ID。

日志需要避免记录密钥和不必要的敏感数据。

## 13.3 性能

- 前端不应通过高频全量刷新查询所有任务。
- 状态变化应通过 SSE 或合理频率轮询展示。
- 图片/视频文件通过对象存储 URL 或受控下载接口访问。
- 大型素材不经过 Graph State 或普通 JSON API 传输。
- 并发参数可配置，默认值由实际供应商配额和开发测试确定。

## 13.4 安全

- 所有上传文件应校验类型、大小和可访问权限。
- 外部回调应校验签名或采用安全凭证。
- API Key 和密钥通过安全配置管理。
- 文件访问应检查项目权限，禁止通过猜测 Asset ID 访问其他项目文件。
- 对 Agent 工具设置最小权限。
- 不允许 Agent 任意执行本机 shell 或访问任意文件路径，除非明确设计隔离沙箱并经过安全评估。

## 13.5 可测试性

- Provider 必须可通过 Mock/Fake 实现替换。
- Agent 必须能够使用固定输入和 Fake LLM 测试结构化输出。
- Graph 必须能够使用 Fake Agent 和 Fake Worker 测试分支与恢复。
- 视频合成应有小型固定测试素材，验证输出文件存在、可解码、时长和音轨符合预期。

---

# 14. 测试与验收标准

## 14.1 单元测试

至少覆盖：

- Agent 输入输出 Schema 校验。
- Artifact 创建、读取、版本递增和审核状态。
- Shot 状态转换规则。
- ReferenceSlot 状态转换规则。
- GenerationJob 状态映射。
- 幂等键和重复任务保护。
- Provider 错误归一化。
- Composition Plan 生成。

## 14.2 集成测试

至少覆盖：

1. 创建项目并启动 LangGraph 主流程。
2. Agent 产出的 Artifact 能被下一阶段按 ID 读取。
3. 内容审核中断后，提交批准可以恢复工作流。
4. 审核驳回后，可以按反馈重新执行指定阶段。
5. 多个 Shot 被动态并行派发。
6. 一个 Shot 的参考素材缺失时自动建立生图 Job。
7. 参考图生成完成后自动填入对应 ReferenceSlot。
8. 参考素材齐备后提交视频 Job。
9. 外部视频任务回调重复到达时不会重复创建结果或推进两次状态。
10. 视频审核通过后，该视频被标记为可合成。
11. 视频审核不通过时只重新执行对应镜头，不影响其他镜头。
12. 声音生产能够与视觉生产并行。
13. 所有依赖齐备且用户确认后，触发合成 Job。
14. 应用重启后能够读取状态并恢复未完成工作流。
15. 已提交的外部视频任务在恢复后不会重复提交。

## 14.3 端到端验收

使用 Fake Provider 或测试 Provider 完成以下流程：

- 创建一个包含至少 3 个 Shot 的项目。
- 其中至少一个 Shot 引用公共素材。
- 至少一个 Shot 需要临时生成首帧或其他参考图。
- 多个 Shot 并行生成视频。
- 至少一个 Shot 审核通过，另一个 Shot 审核驳回并重新生成。
- 声音生产与视频生成并行完成。
- 全部镜头通过后生成合成计划。
- 用户确认后合成一个可播放的 MP4。
- 全流程状态、Artifact、Asset、GenerationJob、ReviewDecision 均可追溯。

## 14.4 第一版完成定义（Definition of Done）

- [ ] 项目可从一句话创建。
- [ ] 内容创作阶段能够依次执行并保存 Artifact。
- [ ] 内容成果支持人工审核和局部返工。
- [ ] 分镜能生成结构化 Shot 列表。
- [ ] 视觉规划能生成公共素材和镜头专属素材需求。
- [ ] ReferenceSlot 可选择、上传或生成图片。
- [ ] 镜头可以并行执行媒体生产。
- [ ] 视频生成异步任务具备状态跟踪、回调/轮询和幂等保护。
- [ ] 镜头支持人工审核、驳回和局部重新生成。
- [ ] 声音生产可与视觉生产并行。
- [ ] 最终合成有明确前置条件和用户确认。
- [ ] FFmpeg 能生成可播放的最终视频。
- [ ] 服务重启后能够恢复工作流和查询任务。
- [ ] 核心路径有自动化测试。
- [ ] README 包含本地启动、环境变量、数据库迁移、测试和部署说明。

---

# 15. 分阶段实施计划建议

Coding Agent 应根据仓库实际情况另行生成详细 `PLAN.md`。建议按以下顺序分期实施。

## Phase 0：项目骨架与技术验证

目标：验证核心依赖能够在当前环境组合运行。

任务：

- 建立前后端基础目录结构。
- 建立 FastAPI 服务。
- 建立 PostgreSQL 连接和迁移机制。
- 建立 LangGraph 最小图及 PostgreSQL Checkpointer。
- 建立基础日志和配置管理。
- 建立前端应用骨架。
- 编写本地开发和测试说明。

验收：能够创建一条简单 Graph Run，持久化检查点并在重启后读取。

## Phase 1：项目、Artifact 和人工审核基础

目标：建立整个业务系统的核心数据基础。

任务：

- 实现 Project、WorkflowRun、Artifact、ReviewDecision、WorkflowEvent。
- 实现 Artifact Service。
- 实现项目创建和查询 API。
- 实现成果展示与人工审核的最小界面。
- 建立统一 AgentTaskInput / AgentTaskOutput 契约。

验收：Fake Agent 可以生成 Artifact，用户可以审核，审核决定被持久化。

## Phase 2：内容创作主流程

目标：完整跑通内容创作阶段。

任务：

- 实现需求理解节点。
- 实现 Research Agent（可先接入一个搜索/资料来源 Provider）。
- 实现 Story Architect、Script Writer、Dialogue、Storyboard。
- 实现内容审核中断与恢复。
- 实现 Artifact 依赖和有限的下游失效提示。

验收：一句话输入可通过 Fake/真实模型完成内容阶段，分镜能生成结构化 Shot 列表。

## Phase 3：媒体任务基础设施与单镜头闭环

目标：打通一个镜头的参考素材准备和视频生成。

任务：

- 实现 Asset、ReferenceSlot、AssetUsage、GenerationJob。
- 实现对象存储适配。
- 实现 Media Task Service 和 Worker。
- 实现 Image Provider 和 Video Provider 接口及 Fake Provider。
- 实现异步状态更新、回调/轮询、幂等和重试。
- 实现单镜头参考素材准备、提示词构建、视频生成与审核。

验收：一个镜头可自动准备参考图并生成视频，用户可以审核并局部重做。

## Phase 4：多镜头并行视觉生产

目标：实现真正的镜头生产队列。

任务：

- 实现项目级视觉规划。
- 实现公共素材和镜头专属素材。
- 实现动态多镜头并行派发。
- 实现并发上限和供应商限流。
- 实现镜头生产工作台和审核中心。
- 实现素材更换提示和镜头局部重做。

验收：一个包含多个 Shot 的项目可以并行完成视觉生产，一个镜头失败或驳回不会影响其他镜头。

## Phase 5：声音生产与最终合成

目标：打通从镜头和声音到成片的完整交付。

任务：

- 实现 Speech Provider 和语音任务。
- 实现声音生产子流程。
- 实现 Composition Plan。
- 实现 FFmpeg 合成 Worker。
- 实现最终确认、成片预览和导出。

验收：视觉和声音生产并行完成，审核通过后可以合成可播放 MP4。

## Phase 6：稳定性与体验完善

目标：提升项目持续运行能力和可观察性。

任务：

- 完善错误分类、重试和异常处理页面。
- 完善项目进度、任务事件和执行日志。
- 验证服务重启和任务恢复。
- 验证重复回调、重复请求和幂等保护。
- 优化成本、并发和媒体存储。
- 完善部署文档和备份策略。

---

# 16. 建议的代码模块划分

推荐先采用单仓库，目录结构可参考如下；Coding Agent 可以依据具体框架稍作调整，但应保持职责清晰。

```text
project-root/
├── backend/
│   ├── app/
│   │   ├── api/                 # FastAPI 路由和请求响应模型
│   │   ├── core/                # 配置、日志、异常、依赖注入
│   │   ├── domain/              # 业务实体、状态与规则
│   │   ├── services/
│   │   │   ├── projects/        # 项目业务服务
│   │   │   ├── artifacts/       # Artifact 服务
│   │   │   ├── assets/          # Asset / ReferenceSlot 服务
│   │   │   ├── reviews/         # 审核服务
│   │   │   ├── generation/      # GenerationJob 服务
│   │   │   └── composition/     # 合成服务
│   │   ├── workflows/
│   │   │   ├── project_graph.py
│   │   │   ├── content_graph.py
│   │   │   ├── visual_graph.py
│   │   │   ├── shot_graph.py
│   │   │   ├── voice_graph.py
│   │   │   └── composition_graph.py
│   │   ├── agents/
│   │   │   ├── runtime.py
│   │   │   ├── contracts.py
│   │   │   ├── registry.py
│   │   │   ├── research/
│   │   │   ├── story/
│   │   │   ├── script/
│   │   │   ├── dialogue/
│   │   │   ├── storyboard/
│   │   │   └── visual_director/
│   │   ├── providers/
│   │   │   ├── llm/
│   │   │   ├── image/
│   │   │   ├── video/
│   │   │   └── speech/
│   │   ├── workers/
│   │   │   ├── media_worker.py
│   │   │   └── composition_worker.py
│   │   ├── storage/             # PostgreSQL、对象存储、Checkpointer
│   │   └── schemas/             # Pydantic DTO / JSON Schema
│   ├── migrations/
│   ├── tests/
│   └── pyproject.toml
├── frontend/
│   ├── src/
│   │   ├── app/
│   │   ├── pages/
│   │   ├── features/
│   │   │   ├── projects/
│   │   │   ├── creative-workspace/
│   │   │   ├── shot-workspace/
│   │   │   ├── review-center/
│   │   │   └── composition/
│   │   ├── components/
│   │   └── api/
│   └── package.json
├── infra/
│   ├── docker-compose.yml
│   └── scripts/
├── docs/
├── .env.example
├── README.md
└── PLAN.md
```

---

# 17. 技术实施注意事项

## 17.1 LangGraph State 不等于业务数据库

Graph State 应保持轻量；业务状态、Artifact、Asset 和 Job 都由业务服务及数据库管理。Checkpointer 负责恢复工作流执行，不替代业务数据存储。

## 17.2 外部任务提交要和等待分离

建议把“创建/提交外部媒体任务”和“等待任务完成/接收事件”设计成清晰分离的步骤。需要特别核验 LangGraph interrupt 和恢复时节点重放的语义，确保重启或恢复时不会再次提交相同的收费任务。

## 17.3 文件存储必须抽象

不要把本地磁盘绝对路径当作数据库中永久有效的文件标识。统一通过 Storage Service 生成 storage URI；本地开发可使用本地目录或 MinIO，部署时可切换到兼容对象存储。

## 17.4 生成结果必须可追踪

每个视频结果都要知道：来自哪个项目、哪个镜头、哪个 GenerationJob、使用哪个提示词 Artifact、引用了哪些 Asset、采用了哪些模型参数，以及是否已通过审核。

## 17.5 不要过度抽象

第一版不需要实现任意 Agent 动态编排、任意节点热插拔、任意 Provider 自动发现等通用平台能力。先把本产品定义的创作和生产流程做好。

---

# 18. 需要 Coding Agent 在 Plan 阶段确认的事项

以下事项尚未在产品层面限定具体实现，Coding Agent 应结合实际代码、官方文档和依赖兼容性在 `PLAN.md` 中做出推荐，并记录理由：

1. 任务队列具体采用哪一种 Python Worker 框架，以及 Redis 是否作为第一版必需依赖。
2. 对象存储第一版采用本地开发存储、MinIO 还是其他 S3 兼容服务。
3. LangGraph Checkpointer 的具体安装包、版本和迁移策略。
4. 视频/图片/TTS 第一版具体接入哪些供应商，以及它们的回调或轮询能力。
5. 前端是否需要桌面端封装；默认先实现 Web 工作台，除非仓库或交付环境已有明确要求。
6. SSE 与 WebSocket 的最终选择；默认优先 SSE。
7. 内容成果的 JSON Schema 细节，尤其是 Storyboard、Dialogue 和 Shot 的字段设计。
8. 生视频任务的供应商限制、并发上限、超时、重试和取消能力。
9. 最终合成的默认字幕、音乐、转场和画幅策略。

上述事项不应阻止先完成系统骨架和 Fake Provider 端到端流程。

---

# 19. 官方技术资料

Coding Agent 在确定具体实现和版本时，应以官方文档为准，并核验文档与当前安装版本一致。

- [LangGraph：Thinking in LangGraph](https://docs.langchain.com/oss/python/langgraph/thinking-in-langgraph) —— 将业务流程拆分为节点、设计状态、处理错误和人工输入。
- [LangGraph：Python Learn](https://docs.langchain.com/oss/python/learn) —— LangChain 与 LangGraph 的能力边界及学习入口。
- [LangGraph 官方文档](https://docs.langchain.com/oss/python/langgraph/overview) —— Graph API、持久化、人工介入、并行等能力的最新说明。

不得仅凭旧版教程或未经核实的代码片段实现关键的 Checkpointer、interrupt、Send/并行派发和恢复机制。

---

# 20. 最终架构决策摘要（供 Coding Agent 快速读取）

| 决策项 | 已确认方案 |
|---|---|
| 项目性质 | 全新项目，不复用旧 LongTaskAgent |
| 产品形态 | 一句话输入，最终输出完整视频 |
| 系统架构 | 模块化单体 + 异步 Worker |
| 项目编排 | LangGraph |
| Agent 构建 | LangChain 按需使用，允许直接使用模型 SDK |
| Agent 组织 | 专业角色、受控任务、结构化输入输出 |
| 项目主流程 | 代码定义的 Project Workflow |
| 子流程 | 内容创作、视觉生产、镜头生产、声音生产、最终合成 |
| 媒体生成 | 独立 Media Task Service + Worker |
| 多镜头生产 | 动态并行，受并发和配额控制 |
| 参考素材 | 公共素材 + 镜头专属素材，通过 ReferenceSlot 和 AssetUsage 关联 |
| 人工审核 | 内容阶段、镜头视频阶段、最终合成前 |
| 失败处理 | 任务级重试、幂等、局部返工，不重跑无关任务 |
| 持久化 | PostgreSQL 业务数据 + LangGraph Checkpointer + 对象存储 |
| 任务队列 | 第一版采用简单独立 Worker 队列，具体框架由 Plan 确认 |
| 视频处理 | FFmpeg |
| 前端 | React + TypeScript（推荐） |
| 后端 | Python + FastAPI（推荐） |
| 不做 | 通用节点编排器、万能 Supervisor、A2A 平台、微服务大拆分、Temporal 双引擎、专业级剪辑器 |
| 开发策略 | 先做端到端垂直切片，再分阶段扩展 |

**最终原则：LangGraph 管业务流程；专业 Agent 创作内容；Media Workers 执行媒体任务；数据库和对象存储保存业务事实与成果；用户控制创作方向和质量。**
