# 切片 B：内容创作闭环 Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** 将主图从「brief + content_bundle + mock 媒体」升级为完整内容链（brief→research→story→script→dialogue→storyboard）+ 一次总审，终态 `content_approved`；默认 mock，可配置 OpenAI 兼容真 LLM。

**Architecture:** 在现有 FastAPI + LangGraph + Postgres 单体上扩展枚举与 Agent Runtime；用可切换 Provider 驱动各内容节点；审核 resume 支持必填 `redo_from` 局部重做；删除主路径媒体节点。

**Tech Stack:** 现有栈 +（可选）`httpx` 调用 OpenAI 兼容 API；测试默认 mock。

## Global Constraints

- 严格遵循 `docs/superpowers/specs/2026-12-08-ai-video-content-slice-design.md`
- 默认 `CONTENT_LLM_MODE=mock`；`real` 需 Key/Base URL/Model
- reject 时 `redo_from` 必填，否则 HTTP 422
- 终态 `content_approved`；主路径不创建 GenerationJob
- 无真实搜索、无 Shot 表、无前端
- 中文文档与用户沟通；代码标识符英文
- TDD；Windows 下 DB 主机用 `127.0.0.1`
- 幂等键：`{workflow_run_id}:{role}:gen{generation}`

---

## File Structure

```text
src/ai_video/
  config.py                         # 增加 CONTENT_LLM_* 
  domain/enums.py                   # 新 ArtifactType、content_approved
  domain/schemas.py                 # ReviewCreate.redo_from；内容 schema
  domain/services.py                # supersede_from_role、mark_pending_review 等
  agents/
    mock_runtime.py                 # 拆/扩为各 role fixture（可保留旧函数作兼容薄封装）
    schemas.py                      # 各 role 输出 Pydantic 模型
    runtime.py                      # run_content_step
    providers/base.py               # Protocol
    providers/mock.py
    providers/openai_compatible.py
  workflow/
    state.py                        # 多 artifact id + content_generation 计数
    nodes.py                        # 替换内容节点；删媒体主路径
    graph.py                        # 重接线
  api/routes.py                     # reviews 校验 redo_from；去掉媒体假设
tests/
  test_content_runtime.py
  test_workflow_unit.py             # 改写
  test_api_integration.py           # 改写
README.md / .env.example
```

---

### 任务 1：枚举、配置与 Review schema

**Files:**
- Modify: `src/ai_video/domain/enums.py`
- Modify: `src/ai_video/config.py`
- Modify: `src/ai_video/domain/schemas.py`
- Modify: `.env.example`
- Test: `tests/test_content_enums_config.py`

**Interfaces:**
- Produces: `ProjectStatus.CONTENT_APPROVED`、`WorkflowRunStatus.CONTENT_APPROVED`
- Produces: `ArtifactType` 增加 `RESEARCH`、`STORY_OUTLINE`、`SCRIPT`、`DIALOGUE`、`STORYBOARD`；可保留 `CONTENT_BUNDLE` 但主路径不再创建
- Produces: `Settings.content_llm_mode` (`mock`|`real`), `content_llm_api_key`, `content_llm_base_url`, `content_llm_model`
- Produces: `ReviewCreate` 增加 `redo_from: str | None`；增加校验：reject ⇒ redo_from 必填且属于允许集合

- [ ] **Step 1: 写失败测试**

```python
# tests/test_content_enums_config.py
import pytest
from pydantic import ValidationError

from ai_video.config import Settings
from ai_video.domain.enums import ArtifactType, ProjectStatus
from ai_video.domain.schemas import ReviewCreate


def test_new_artifact_types_exist():
    assert ArtifactType.STORY_OUTLINE.value == "story_outline"
    assert ProjectStatus.CONTENT_APPROVED.value == "content_approved"


def test_review_reject_requires_redo_from():
    with pytest.raises(ValidationError):
        ReviewCreate(decision="reject", comment="x", redo_from=None)


def test_settings_default_mock():
    s = Settings()
    assert s.content_llm_mode == "mock"
```

- [ ] **Step 2: 运行确认失败**

Run: `pytest tests/test_content_enums_config.py -v`  
Expected: FAIL

- [ ] **Step 3: 最小实现**

更新 enums、Settings、ReviewCreate（用 `model_validator`），`.env.example` 增加：

```env
CONTENT_LLM_MODE=mock
CONTENT_LLM_API_KEY=
CONTENT_LLM_BASE_URL=https://api.openai.com/v1
CONTENT_LLM_MODEL=gpt-4o-mini
```

允许的 `redo_from`：`brief,research,story,script,dialogue,storyboard`

- [ ] **Step 4: 测试通过并提交**

```bash
pytest tests/test_content_enums_config.py -v
git add src/ai_video/domain/enums.py src/ai_video/config.py src/ai_video/domain/schemas.py .env.example tests/test_content_enums_config.py
git commit -m "feat: 扩展内容切片枚举、LLM 配置与审核 redo_from"
```

---

### 任务 2：内容输出 Schema + Mock Provider fixtures

**Files:**
- Create: `src/ai_video/agents/schemas.py`
- Modify: `src/ai_video/agents/mock_runtime.py`（或拆 `fixtures.py`）
- Test: `tests/test_mock_agents.py`（扩展）

**Interfaces:**
- Produces Pydantic models: `CreativeBriefOut`, `ResearchOut`, `StoryOutlineOut`, `ScriptOut`, `DialogueOut`, `StoryboardOut`（均含 `schema_version: Literal["1"]`）
- Produces: `build_for_role(role: str, *, source_prompt: str, upstream: dict, revision_note: str|None) -> dict`

`ResearchOut` 至少含：`key_points: list[str]`、`sources: list[dict]`、`facts: list[str]`、`inferences: list[str]`  
`StoryboardOut` 至少含：`shots: list[{shot_number, duration_seconds, visual_description, dialogue_ref?}]`

- [ ] **Step 1: 失败测试** — mock 各 role 输出能通过对应 Pydantic 校验；`research.sources` 可为占位列表

- [ ] **Step 2: 实现 fixture + schema**

- [ ] **Step 3: 测试通过并提交**

```bash
git commit -m "feat: 添加内容角色输出 schema 与 mock fixtures"
```

---

### 任务 3：Agent Runtime + Provider 切换

**Files:**
- Create: `src/ai_video/agents/providers/base.py`
- Create: `src/ai_video/agents/providers/mock.py`
- Create: `src/ai_video/agents/providers/openai_compatible.py`
- Create: `src/ai_video/agents/runtime.py`
- Test: `tests/test_content_runtime.py`

**Interfaces:**

```python
class ContentLLMProvider(Protocol):
    def generate_json(self, *, system: str, user: str, schema_name: str) -> dict: ...

def get_provider() -> ContentLLMProvider: ...

def run_content_step(
    *,
    role: str,
    source_prompt: str,
    upstream_artifacts: list[dict],
    revision_note: str | None = None,
    provider: ContentLLMProvider | None = None,
) -> dict:  # validated content_json
```

- mock provider：调用 `build_for_role`
- openai provider：`httpx` POST `{base}/chat/completions`，要求 JSON；校验失败再试 1 次；缺 Key 抛明确错误
- `run_content_step`：组装 system/user（含上游 JSON 摘要），校验，返回 dict

- [ ] **Step 1: 测试** — mock runtime 返回合法 story；openai provider 在无 Key 时错误；用 `httpx.MockTransport` 模拟成功 JSON

- [ ] **Step 2: 实现**

- [ ] **Step 3: 提交**

```bash
git commit -m "feat: 实现可切换 mock/real 的内容 Agent Runtime"
```

---

### 任务 4：领域服务 — supersede 与 pending_review

**Files:**
- Modify: `src/ai_video/domain/services.py`
- Test: `tests/test_domain_services.py`

**Interfaces:**
- `ROLE_TO_ARTIFACT_TYPE: dict[str, ArtifactType]`
- `ROLE_ORDER = ["brief","research","story","script","dialogue","storyboard"]`
- `supersede_artifacts_from_role(session, project_id, redo_from: str) -> None`  
  将该 role 及下游、当前非 superseded 的对应类型 Artifact 标为 `superseded`
- `mark_content_chain_pending_review(session, project_id, artifact_ids: list[UUID]) -> None`
- `approve_content_artifacts(session, project_id, artifact_ids: list[UUID]) -> None`
- `task_id_for(role, workflow_run_id, generation: int) -> str`  
  返回 `f"{workflow_run_id}:{role}:gen{generation}"`
- 扩展 `create_artifact` 调用方使用新类型；`get_or_create` 可按 `created_by_task_id` 复用（若尚无则新增 `get_artifact_by_task_id`）

- [ ] **Step 1–4: TDD 实现 supersede 顺序与 task_id 格式，提交**

```bash
git commit -m "feat: 支持内容链 Artifact 失效与 pending/approve"
```

---

### 任务 5：重写工作流节点与主图

**Files:**
- Modify: `src/ai_video/workflow/state.py`
- Modify: `src/ai_video/workflow/nodes.py`
- Modify: `src/ai_video/workflow/graph.py`
- Modify: `tests/test_workflow_unit.py`

**Interfaces / 行为：**
- State 增加：`research_artifact_id`、`story_artifact_id`、`script_artifact_id`、`dialogue_artifact_id`、`storyboard_artifact_id`、`content_generations: dict[str,int]`（可选，或仅用 DB 推导）
- 删除主路径媒体三节点；新增 `research/story/script/dialogue/storyboard/mark_content_approved`
- 每内容节点：读上游 → `run_content_step` → 幂等创建 Artifact → 写 state id
- `await_content_review`：`interrupt` 后  
  - approve → `approve_content_artifacts` → 前进  
  - reject → 校验 redo_from → supersede → `Command(goto=mapped_node, update={...})`
- `mark_content_approved`：项目与 run 状态 `content_approved`，事件 `content_approved`；已是该状态则 no-op
- `build_graph` 线性边：context→brief→research→story→script→dialogue→storyboard→review；review 用 Command 动态边

- [ ] **Step 1: 改写测试**

```python
def test_happy_path_content_approved():
    # ... invoke → interrupt → Command(resume={"decision":"approve","comment":None,"redo_from":None})
    # assert project.status == CONTENT_APPROVED
    # assert 6 artifact types present


def test_reject_redo_from_story():
    # reject redo_from=story → interrupt again → approve
    # assert story/script/dialogue/storyboard 有新版本；brief/research 未 superseded（或仍可读）
```

删除/改写依赖 `ready_for_compose` 与 media job 的测试。

- [ ] **Step 2: 实现节点与图**

- [ ] **Step 3: `pytest tests/test_workflow_unit.py -v` 全绿并提交**

```bash
git commit -m "feat: 重写内容主图至 content_approved 并支持 redo_from"
```

---

### 任务 6：API 审核与集成测试 / README

**Files:**
- Modify: `src/ai_video/api/routes.py`
- Modify: `tests/test_api_integration.py`
- Modify: `README.md`

**行为：**
- `post_review`：使用新 `ReviewCreate`；resume 传入 `redo_from`；approve 不再查找 `CONTENT_BUNDLE`，改为 storyboard/内容链 id
- progress 反映新阶段与 `content_approved`
- 集成测试：happy、reject redo、restart、409、events；断言无新 GenerationJob
- README：说明内容切片、终态、`CONTENT_LLM_*`、Compose 命令

- [ ] **Step 1–4: TDD / 全量 `pytest tests -q` / 提交**

```bash
git commit -m "feat: API 对齐内容总审并更新集成测试与 README"
```

---

### 任务 7：DoD 扫尾

- [ ] 全量测试通过  
- [ ] 更新切片 B spec 状态为「已实现/待合并」  
- [ ] 确认无媒体主路径、无真搜索  
- [ ] 提交 `docs: 完成切片 B DoD 验收说明`

---

## Plan Self-Review

**Spec coverage：** 主图、六 Artifact、Provider 切换、redo_from 422、content_approved、测试项均有对应任务。  
**Placeholder scan：** 无 TBD。  
**Type consistency：** role 字符串与 redo_from、ArtifactType、task_id 格式在全文统一。

---

## Execution Handoff

Plan complete and saved to `docs/superpowers/plans/2026-12-08-ai-video-content-slice.md`.

**Two execution options:**

1. **Subagent-Driven（推荐）** — 每任务新开子代理，任务间审查  
2. **Inline Execution** — 本会话按 executing-plans 连续执行  

Which approach?
