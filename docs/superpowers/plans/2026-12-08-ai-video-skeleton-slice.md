# AI 视频骨架切片（A）实施计划

> **供智能体工作者使用：** REQUIRED SUB-SKILL：使用 superpowers:subagent-driven-development（推荐）或 superpowers:executing-plans，逐项实施本计划。步骤使用 checkbox（`- [ ]`）语法进行跟踪。

**目标：** 构建一个精简的垂直切片，用于验证 LangGraph 编排、Postgres checkpointer 持久化、人工审核中断/恢复，以及幂等的模拟媒体任务提交；仅通过 FastAPI + pytest 对外呈现。

**架构：** 使用一个可安装的 Python 包 `ai_video`（映射到设计中的逻辑模块）。FastAPI 启动/恢复由 `PostgresSaver` 支持的 LangGraph 主图。业务事实存储在同一 Postgres 实例的 SQLAlchemy 表中；Graph State 仅存储 ID。内容和媒体步骤使用确定性的模拟实现。不包含前端、Redis 或真实服务提供商。

**技术栈：** Python 3.12+、FastAPI、SQLAlchemy 2.x + psycopg、LangGraph + `langgraph-checkpoint-postgres`、Pydantic v2、pytest、Docker Compose（仅 Postgres），使用 uv 进行包管理。

## 全局约束

- 范围仅限设计规范 `docs/superpowers/specs/2026-12-08-ai-video-skeleton-slice-design.md`；不包含前端、Redis、MinIO、真实 LLM/服务提供商，以及 Shot/Asset/Composition 表。
- `thread_id == str(workflow_run.id)`.
- 每个项目只能有一个活动的 WorkflowRun；重复调用 `POST /runs` → 返回 HTTP 409，并携带现有 run id。
- 仅当运行状态为 `awaiting_review` 时接受审核；否则返回 409。
- 正常路径的终态：`ready_for_compose`。
- `submit_mock_media_job` 与 `await_media_completion` 必须是独立节点；提交时使用唯一的 `idempotency_key`。
- 本切片不包含身份认证。
- TDD：每个任务均遵循测试失败 → 实现 → 测试通过 → 提交。
- LangGraph 官方中断语义：恢复时，被中断的**节点会从头重新执行**；应将副作用放在 `interrupt()` 之后，或置于幂等保护之后。

---

## 文件结构

```text
pyproject.toml
README.md
.gitignore
.env.example
infra/docker/docker-compose.yml
src/ai_video/
  __init__.py
  config.py                 # settings from env
  db.py                     # engine, SessionLocal, get_session, init_db
  domain/
    __init__.py
    enums.py                # status enums
    models.py               # SQLAlchemy models
    schemas.py              # Pydantic API/domain schemas
    services.py             # project/artifact/job/review/event services
  agents/
    __init__.py
    mock_runtime.py         # fixture brief + content_bundle
  workflow/
    __init__.py
    state.py                # TypedDict graph state
    graph.py                # build/compile graph
    nodes.py                # node functions
  api/
    __init__.py
    main.py                 # FastAPI app + lifespan
    routes.py               # /api/v1 routes
    deps.py                 # db + graph dependencies
tests/
  conftest.py
  test_domain_services.py
  test_mock_agents.py
  test_workflow_unit.py
  test_api_integration.py
storage/.gitkeep
```

职责说明：
- `domain/services.py` 负责业务写入和幂等任务创建。
- `workflow/nodes.py` 调用服务，不内嵌 SQL。
- `api/routes.py` 仅负责轻量的 HTTP 适配。
- 除特别注明的纯单元测试外，测试会连接 Compose 提供的真实 Postgres（集成测试）。

---

### 任务 1：项目脚手架、Compose Postgres、配置与数据库初始化

**文件：**
- 创建：`pyproject.toml`
- 创建：`.gitignore`
- 创建：`.env.example`
- 创建：`README.md`
- 创建：`infra/docker/docker-compose.yml`
- 创建：`src/ai_video/__init__.py`
- 创建：`src/ai_video/config.py`
- 创建：`src/ai_video/db.py`
- 创建：`storage/.gitkeep`
- 测试：`tests/test_health_db.py`

**接口：**
- 输入：无
- 产出：通过 `get_settings()` 提供 `Settings`；提供 `get_engine()`、`SessionLocal`、`init_db()`；Compose Postgres 运行于 `localhost:5432`

- [ ] **步骤 1：编写设置与数据库连接的失败测试**

```python
# tests/test_health_db.py
from ai_video.config import get_settings
from ai_video.db import get_engine, init_db
from sqlalchemy import text


def test_settings_have_database_url():
    settings = get_settings()
    assert settings.database_url.startswith("postgresql")


def test_init_db_connects():
    init_db()
    with get_engine().connect() as conn:
        assert conn.execute(text("SELECT 1")).scalar() == 1
```

- [ ] **步骤 2：运行测试，确认测试失败**

运行：`pytest tests/test_health_db.py -v`  
预期：FAIL（`ModuleNotFoundError: ai_video` 或缺少文件）

- [ ] **步骤 3：创建项目文件**

`pyproject.toml`:

```toml
[project]
name = "ai-video"
version = "0.1.0"
description = "AI video generation system — skeleton slice A"
readme = "README.md"
requires-python = ">=3.12"
dependencies = [
  "fastapi>=0.115.0",
  "uvicorn[standard]>=0.32.0",
  "sqlalchemy>=2.0.36",
  "psycopg[binary]>=3.2.0",
  "pydantic>=2.10.0",
  "pydantic-settings>=2.6.0",
  "langgraph>=0.3.0",
  "langgraph-checkpoint-postgres>=2.0.0",
  "psycopg-pool>=3.2.0",
]

[project.optional-dependencies]
dev = ["pytest>=8.3.0", "httpx>=0.28.0"]

[build-system]
requires = ["hatchling"]
build-backend = "hatchling.build"

[tool.hatch.build.targets.wheel]
packages = ["src/ai_video"]

[tool.pytest.ini_options]
pythonpath = ["src"]
testpaths = ["tests"]
```

`.gitignore`:

```gitignore
__pycache__/
.pytest_cache/
.venv/
.env
storage/**
!storage/.gitkeep
*.pyc
.mypy_cache/
dist/
*.egg-info/
```

`.env.example`:

```env
DATABASE_URL=postgresql+psycopg://ai_video:ai_video@localhost:5432/ai_video
CHECKPOINT_DATABASE_URL=postgresql://ai_video:ai_video@localhost:5432/ai_video
STORAGE_ROOT=./storage
APP_HOST=127.0.0.1
APP_PORT=8000
```

`infra/docker/docker-compose.yml`:

```yaml
services:
  postgres:
    image: postgres:16
    environment:
      POSTGRES_USER: ai_video
      POSTGRES_PASSWORD: ai_video
      POSTGRES_DB: ai_video
    ports:
      - "5432:5432"
    healthcheck:
      test: ["CMD-SHELL", "pg_isready -U ai_video -d ai_video"]
      interval: 3s
      timeout: 5s
      retries: 10
```

`src/ai_video/config.py`:

```python
from functools import lru_cache
from pydantic_settings import BaseSettings, SettingsConfigDict


class Settings(BaseSettings):
    model_config = SettingsConfigDict(env_file=".env", extra="ignore")

    database_url: str = "postgresql+psycopg://ai_video:ai_video@localhost:5432/ai_video"
    checkpoint_database_url: str = "postgresql://ai_video:ai_video@localhost:5432/ai_video"
    storage_root: str = "./storage"
    app_host: str = "127.0.0.1"
    app_port: int = 8000


@lru_cache
def get_settings() -> Settings:
    return Settings()
```

`src/ai_video/db.py`:

```python
from collections.abc import Generator

from sqlalchemy import create_engine
from sqlalchemy.orm import DeclarativeBase, Session, sessionmaker

from ai_video.config import get_settings


class Base(DeclarativeBase):
    pass


_engine = None
SessionLocal: sessionmaker[Session] | None = None


def get_engine():
    global _engine, SessionLocal
    if _engine is None:
        _engine = create_engine(get_settings().database_url, pool_pre_ping=True)
        SessionLocal = sessionmaker(bind=_engine, autoflush=False, autocommit=False)
    return _engine


def init_db() -> None:
    get_engine()
    # models imported later in Task 2 via Base.metadata.create_all


def get_session() -> Generator[Session, None, None]:
    if SessionLocal is None:
        get_engine()
    assert SessionLocal is not None
    session = SessionLocal()
    try:
        yield session
        session.commit()
    except Exception:
        session.rollback()
        raise
    finally:
        session.close()
```

`src/ai_video/__init__.py`:

```python
__version__ = "0.1.0"
```

`storage/.gitkeep`：空文件。

`README.md` 保持最简：说明如何运行 `docker compose -f infra/docker/docker-compose.yml up -d`、复制 `.env.example` → `.env`、执行 `uv sync --extra dev`（或 `pip install -e ".[dev]"`）以及 `pytest`。

- [ ] **步骤 4：启动 Postgres 并安装包**

```bash
docker compose -f infra/docker/docker-compose.yml up -d
# wait until healthy
uv sync --extra dev
# OR: python -m venv .venv && .venv/Scripts/pip install -e ".[dev]"
```

- [ ] **步骤 5：运行测试，确认测试通过**

运行：`pytest tests/test_health_db.py -v`  
预期：PASS

- [ ] **步骤 6：提交**

```bash
git add pyproject.toml .gitignore .env.example README.md infra/docker/docker-compose.yml src/ai_video/__init__.py src/ai_video/config.py src/ai_video/db.py storage/.gitkeep tests/test_health_db.py
git commit -m "chore: scaffold project, postgres compose, and db settings"
```

---

### 任务 2：领域枚举、模型与 Schema

**文件：**
- 创建：`src/ai_video/domain/__init__.py`
- 创建：`src/ai_video/domain/enums.py`
- 创建：`src/ai_video/domain/models.py`
- 创建：`src/ai_video/domain/schemas.py`
- 修改：`src/ai_video/db.py`（由 `init_db` 创建数据表）
- 测试：`tests/test_domain_models.py`

**接口：**
- 输入：来自 `ai_video.db` 的 `Base`
- 产出：ORM 模型 `Project`、`WorkflowRun`、`Artifact`、`GenerationJob`、`ReviewDecision`、`WorkflowEvent`；下列枚举；Pydantic 创建/读取 Schema

- [ ] **步骤 1：编写模型持久化的失败测试**

```python
# tests/test_domain_models.py
import uuid

from ai_video.db import SessionLocal, get_engine, init_db
from ai_video.domain.enums import ArtifactStatus, ArtifactType, ProjectStatus
from ai_video.domain.models import Artifact, Project


def test_create_project_and_artifact():
    init_db()
    session = SessionLocal()
    try:
        project = Project(
            id=uuid.uuid4(),
            title="Demo",
            source_prompt="一只猫的旅行",
            status=ProjectStatus.CREATED,
        )
        session.add(project)
        session.flush()
        artifact = Artifact(
            id=uuid.uuid4(),
            project_id=project.id,
            artifact_type=ArtifactType.CREATIVE_BRIEF,
            title="Brief",
            version_number=1,
            status=ArtifactStatus.DRAFT,
            content_json={"summary": "cat trip"},
            schema_version="1",
        )
        session.add(artifact)
        session.commit()
        loaded = session.get(Project, project.id)
        assert loaded is not None
        assert loaded.source_prompt == "一只猫的旅行"
    finally:
        session.close()
```

- [ ] **步骤 2：运行测试，确认测试失败**

运行：`pytest tests/test_domain_models.py -v`  
预期：FAIL（缺少领域模块）

- [ ] **步骤 3：实现枚举、模型、Schema 与 create_all**

`src/ai_video/domain/enums.py`:

```python
import enum


class ProjectStatus(str, enum.Enum):
    CREATED = "created"
    RUNNING = "running"
    AWAITING_REVIEW = "awaiting_review"
    READY_FOR_COMPOSE = "ready_for_compose"
    FAILED = "failed"


class WorkflowRunStatus(str, enum.Enum):
    RUNNING = "running"
    AWAITING_REVIEW = "awaiting_review"
    READY_FOR_COMPOSE = "ready_for_compose"
    FAILED = "failed"


class ArtifactType(str, enum.Enum):
    CREATIVE_BRIEF = "creative_brief"
    CONTENT_BUNDLE = "content_bundle"


class ArtifactStatus(str, enum.Enum):
    DRAFT = "draft"
    PENDING_REVIEW = "pending_review"
    APPROVED = "approved"
    REJECTED = "rejected"
    SUPERSEDED = "superseded"


class GenerationJobStatus(str, enum.Enum):
    CREATED = "created"
    QUEUED = "queued"
    SUBMITTED = "submitted"
    RUNNING = "running"
    SUCCEEDED = "succeeded"
    FAILED = "failed"


class ReviewDecisionType(str, enum.Enum):
    APPROVE = "approve"
    REJECT = "reject"
```

`src/ai_video/domain/models.py`——使用 SQLAlchemy 2.0 映射类，包含 UUID 主键、时间戳（适用时使用 `created_at`/`updated_at`）、`content_json`/`payload_json` 的 JSON 列、`GenerationJob.idempotency_key` 的唯一约束，以及设计中规定的外键 `project_id`/`workflow_run_id`。包含以下字段：

- Project: id, title, source_prompt, status, target_duration, aspect_ratio, resolution, frame_rate, language, created_at, updated_at
- WorkflowRun: id, project_id, thread_id, status, current_stage, started_at, finished_at, last_error
- Artifact: id, project_id, artifact_type, title, version_number, status, content_json, schema_version, created_by_task_id, created_at
- GenerationJob: id, project_id, workflow_run_id, job_type, status, idempotency_key, provider, provider_task_id, request_summary, result_uri, error_message, created_at, updated_at
- ReviewDecision: id, project_id, workflow_run_id, target_type, target_id, decision, comment, created_at
- WorkflowEvent: id, project_id, workflow_run_id, event_type, payload_json, created_at

`src/ai_video/domain/schemas.py`——Pydantic 模型：`ProjectCreate`、`ProjectRead`、`ProgressRead`、`ReviewCreate`、`ArtifactRead`、`GenerationJobRead`、`WorkflowEventRead`、`WorkflowRunRead`。

更新 `init_db()`：

```python
def init_db() -> None:
    from ai_video.domain import models  # noqa: F401

    engine = get_engine()
    Base.metadata.create_all(bind=engine)
```

- [ ] **步骤 4：运行测试，确认测试通过**

运行：`pytest tests/test_domain_models.py -v`  
预期：PASS

- [ ] **步骤 5：提交**

```bash
git add src/ai_video/domain tests/test_domain_models.py src/ai_video/db.py
git commit -m "feat: add domain enums, ORM models, and schemas"
```

---

### 任务 3：领域服务（项目、产物、任务、审核、事件）

**文件：**
- 创建：`src/ai_video/domain/services.py`
- 测试：`tests/test_domain_services.py`

**接口：**
- 输入：ORM 模型、枚举和 `Session`
- 产出：
  - `create_project(session, title, source_prompt) -> Project`
  - `get_project(session, project_id) -> Project | None`
  - `start_run(session, project_id) -> WorkflowRun`  # 若活动运行已存在，则抛出 `ActiveRunExistsError`
  - `get_active_run(session, project_id) -> WorkflowRun | None`
  - `set_run_stage(session, run, stage, status)`
  - `create_artifact(...)` / `list_artifacts` / `get_artifact`
  - `supersede_pending_content(session, project_id)`
  - `create_review(session, ...) -> ReviewDecision`
  - `get_or_create_mock_media_job(session, *, project_id, workflow_run_id, idempotency_key) -> tuple[GenerationJob, bool]`  # bool 表示是否新建
  - `mark_job_succeeded(session, job, result_uri)`
  - `append_event(session, ...)`
  - `build_progress(session, project_id) -> ProgressRead`

活动运行状态：`running`、`awaiting_review`（非终态）。终态：`ready_for_compose`、`failed`。

- [ ] **步骤 1：编写服务的失败测试**

```python
# tests/test_domain_services.py
import uuid

import pytest

from ai_video.db import SessionLocal, init_db
from ai_video.domain.enums import GenerationJobStatus, ReviewDecisionType
from ai_video.domain.services import (
    ActiveRunExistsError,
    create_project,
    get_or_create_mock_media_job,
    start_run,
)


@pytest.fixture()
def session():
    init_db()
    s = SessionLocal()
    try:
        yield s
        s.commit()
    finally:
        s.close()


def test_start_run_conflict(session):
    project = create_project(session, title="t", source_prompt="p")
    session.flush()
    start_run(session, project.id)
    session.flush()
    with pytest.raises(ActiveRunExistsError):
        start_run(session, project.id)


def test_job_idempotent(session):
    project = create_project(session, title="t", source_prompt="p")
    session.flush()
    run = start_run(session, project.id)
    session.flush()
    key = f"{run.id}:mock_media:v1"
    job1, created1 = get_or_create_mock_media_job(
        session, project_id=project.id, workflow_run_id=run.id, idempotency_key=key
    )
    job2, created2 = get_or_create_mock_media_job(
        session, project_id=project.id, workflow_run_id=run.id, idempotency_key=key
    )
    assert created1 is True
    assert created2 is False
    assert job1.id == job2.id
    assert job1.status == GenerationJobStatus.SUBMITTED
```

- [ ] **步骤 2：运行测试，确认测试失败**

运行：`pytest tests/test_domain_services.py -v`  
预期：FAIL（缺少服务）

- [ ] **步骤 3：实现 `services.py`**

实现“接口”中列出的函数。规则如下：

- `start_run`：创建 `WorkflowRun`，设置 `id=uuid4()`、`thread_id=str(id)`、状态 `running`、阶段 `create_or_load_context`；将项目状态设为 `running`；追加事件 `run_started`。
- `get_or_create_mock_media_job`：如果 key 已存在，返回 `(job, False)`；否则创建任务，设置 `provider="mock"`、`provider_task_id=f"mock-{uuid4()}"`、状态 `submitted`、`job_type="mock_video"`，随后可在同一次调用中推进到 `running`，也可留给等待节点处理——**本切片创建时保持为 `submitted`**；由等待节点标记成功。
- 抛出 `ActiveRunExistsError`（定义在同一模块中的自定义异常）。

- [ ] **步骤 4：运行测试，确认测试通过**

运行：`pytest tests/test_domain_services.py -v`  
预期：PASS

- [ ] **步骤 5：提交**

```bash
git add src/ai_video/domain/services.py tests/test_domain_services.py
git commit -m "feat: add domain services with active-run and job idempotency"
```

---

### 任务 4：模拟 Agent 运行时

**文件：**
- 创建：`src/ai_video/agents/__init__.py`
- 创建：`src/ai_video/agents/mock_runtime.py`
- 测试：`tests/test_mock_agents.py`

**接口：**
- 输入：`source_prompt: str`，以及可选的 `revision_note: str | None`
- 产出：
  - `build_creative_brief(source_prompt: str) -> dict`
  - `build_content_bundle(brief: dict, revision_note: str | None = None) -> dict`

- [ ] **步骤 1：编写失败测试**

```python
# tests/test_mock_agents.py
from ai_video.agents.mock_runtime import build_content_bundle, build_creative_brief


def test_brief_contains_prompt():
    brief = build_creative_brief("一只猫的旅行")
    assert brief["source_prompt"] == "一只猫的旅行"
    assert "title" in brief
    assert "constraints" in brief


def test_content_bundle_revision_note():
    brief = build_creative_brief("x")
    bundle = build_content_bundle(brief, revision_note="更搞笑一点")
    assert bundle["revision_note"] == "更搞笑一点"
    assert "story" in bundle and "script" in bundle
```

- [ ] **步骤 2：运行测试，确认测试失败**

运行：`pytest tests/test_mock_agents.py -v`  
预期：FAIL

- [ ] **步骤 3：实现模拟 fixture**

返回确定性的字典（无需随机性）。包含 `schema_version: "1"`。

- [ ] **步骤 4：运行测试——预期 PASS**

- [ ] **步骤 5：提交**

```bash
git add src/ai_video/agents tests/test_mock_agents.py
git commit -m "feat: add mock creative brief and content bundle fixtures"
```

---

### 任务 5：LangGraph 主图（中断、驳回循环、幂等媒体处理）

**文件：**
- 创建：`src/ai_video/workflow/__init__.py`
- 创建：`src/ai_video/workflow/state.py`
- 创建：`src/ai_video/workflow/nodes.py`
- 创建：`src/ai_video/workflow/graph.py`
- 测试：`tests/test_workflow_unit.py`

**接口：**
- 输入：领域服务、模拟 Agent、`Settings.checkpoint_database_url`、`Settings.storage_root`
- 产出：
  - `build_graph(checkpointer) -> CompiledGraph`
  - `make_checkpointer()` 上下文/辅助函数，在执行 `setup()` 后生成 `PostgresSaver`
  - 图输入：`{"project_id": str, "workflow_run_id": str}`
  - 审核恢复载荷：`{"decision": "approve"|"reject", "comment": str | None}`

**图的边：**

```text
START → create_or_load_context → understand_brief → produce_content_bundle
  → await_content_review → (reject → produce_content_bundle | approve → submit_mock_media_job)
  → await_media_completion → mark_ready_for_compose → END
```

**节点规则：**

1. `create_or_load_context`：验证项目/运行是否存在；设置阶段；追加事件。
2. `understand_brief`：生成模拟简报 → 创建 `creative_brief` Artifact，状态为 draft（可保持 draft）；将其 id 存入状态字段 `brief_artifact_id`。
3. `produce_content_bundle`：将此前待审核内容标记为已取代；创建状态为 `pending_review` 的新 `content_bundle`；将项目和运行状态设为 `awaiting_review`；存储 `content_artifact_id`。
4. `await_content_review`：**第一行**不得执行高成本更新；调用 `decision = interrupt({...})`；批准时将产物标记为已批准，并将运行状态设为 `running`；驳回时将其标记为已驳回/已取代，调用 `append_event`，返回 `Command(goto="produce_content_bundle", update={"revision_note": decision.get("comment")})`；批准时返回状态更新并继续执行提交节点（或返回 `Command(goto="submit_mock_media_job")`）。
5. `submit_mock_media_job`：设置 `idempotency_key = f"{workflow_run_id}:mock_media:v1"`；调用 `get_or_create_mock_media_job`；写入状态字段 `media_job_id`。由于中断恢复会使节点从头重新执行，审核节点中**不得**在 `interrupt()` 之前执行非幂等工作。
6. `await_media_completion`：加载任务；在 `storage/{project_id}/{job_id}.mp4.txt` 下写入一个很小的占位文件；调用 `mark_job_succeeded`；绝不创建新任务。
7. `mark_ready_for_compose`：将项目和运行状态设为 `ready_for_compose`，阶段设为同名值，设置 `finished_at=now`，并记录事件 `completed`。

使用 `langgraph.types.interrupt` 和 `Command`。优先使用 `graph.invoke(..., version="v2")`，使中断信息位于 `result.interrupts`（如果固定的是旧版 API，则回退使用 `__interrupt__`）。

Checkpointer 设置（同步）：

```python
from langgraph.checkpoint.postgres import PostgresSaver

# PostgresSaver.from_conn_string(CHECKPOINT_DATABASE_URL) as checkpointer
# checkpointer.setup()
# graph = builder.compile(checkpointer=checkpointer)
```

checkpoint URL 使用 `postgresql://`（而不是 `postgresql+psycopg://`）。

- [ ] **步骤 1：编写工作流的失败测试（单元路径逻辑可使用 MemorySaver；此处可选写一个 Postgres 测试）**

```python
# tests/test_workflow_unit.py
import uuid

from langgraph.checkpoint.memory import InMemorySaver
from langgraph.types import Command

from ai_video.db import SessionLocal, init_db
from ai_video.domain.enums import ProjectStatus
from ai_video.domain.services import create_project, get_project, start_run
from ai_video.workflow.graph import build_graph


def _session():
    init_db()
    return SessionLocal()


def test_happy_path_with_interrupt():
    session = _session()
    try:
        project = create_project(session, title="t", source_prompt="一只猫的旅行")
        session.flush()
        run = start_run(session, project.id)
        session.commit()
        graph = build_graph(InMemorySaver(), session_factory=SessionLocal)
        config = {"configurable": {"thread_id": run.thread_id}}
        result = graph.invoke(
            {"project_id": str(project.id), "workflow_run_id": str(run.id)},
            config=config,
            version="v2",
        )
        assert result.interrupts
        result2 = graph.invoke(
            Command(resume={"decision": "approve", "comment": None}),
            config=config,
            version="v2",
        )
        assert not result2.interrupts
        session.expire_all()
        assert get_project(session, project.id).status == ProjectStatus.READY_FOR_COMPOSE
    finally:
        session.close()


def test_reject_then_approve():
    session = _session()
    try:
        project = create_project(session, title="t", source_prompt="p")
        session.flush()
        run = start_run(session, project.id)
        session.commit()
        graph = build_graph(InMemorySaver(), session_factory=SessionLocal)
        config = {"configurable": {"thread_id": run.thread_id}}
        graph.invoke(
            {"project_id": str(project.id), "workflow_run_id": str(run.id)},
            config=config,
            version="v2",
        )
        graph.invoke(
            Command(resume={"decision": "reject", "comment": "重写结尾"}),
            config=config,
            version="v2",
        )
        # should interrupt again
        out = graph.invoke(
            Command(resume={"decision": "approve", "comment": None}),
            config=config,
            version="v2",
        )
        assert not out.interrupts
        session.expire_all()
        assert get_project(session, project.id).status == ProjectStatus.READY_FOR_COMPOSE
    finally:
        session.close()
```

注意：`build_graph` 必须接受 `session_factory`，以便节点打开短生命周期会话（每个节点提交一次）。**不要**在未谨慎处理的情况下跨中断边界共享一个长生命周期请求会话——优先在每个节点内部使用 `session_factory()`。

- [ ] **步骤 2：运行测试——预期 FAIL**

- [ ] **步骤 3：实现 state/nodes/graph**

`state.py`:

```python
from typing import NotRequired, TypedDict


class GraphState(TypedDict):
    project_id: str
    workflow_run_id: str
    brief_artifact_id: NotRequired[str]
    content_artifact_id: NotRequired[str]
    media_job_id: NotRequired[str]
    revision_note: NotRequired[str | None]
```

按照 LangGraph 的要求，实现节点及 `build_graph` 连线，并使用条件 `Command` 边（返回 `Command` 的节点要求图允许动态边——使用 `builder.add_node` + `builder.set_entry_point`，并为线性部分添加边；审核节点使用 `Command(goto=...)`，同时将两个目标都添加为节点）。

- [ ] **步骤 4：运行测试——预期 PASS**

如果已安装的 langgraph 不支持 `version="v2"`，则将测试适配为 `__interrupt__` API，并在 `pyproject.toml` 中记录固定版本。

- [ ] **步骤 5：提交**

```bash
git add src/ai_video/workflow tests/test_workflow_unit.py
git commit -m "feat: add LangGraph main graph with review interrupt and mock media"
```

---

### 任务 6：FastAPI 路由与应用生命周期（Checkpointer）

**文件：**
- 创建：`src/ai_video/api/__init__.py`
- 创建：`src/ai_video/api/deps.py`
- 创建：`src/ai_video/api/routes.py`
- 创建：`src/ai_video/api/main.py`
- 测试：`tests/test_api_integration.py`（先实现创建/获取/进度桩，完整流程在任务 7 中完成）

**接口：**
- 输入：服务、`build_graph`、Postgres checkpointer
- 产出：路由位于 `/api/v1` 下的 FastAPI 应用

路由：

| 方法 | 路径 | 行为 |
|---|---|---|
| POST | `/api/v1/projects` | 创建项目 |
| GET | `/api/v1/projects/{project_id}` | 获取项目 |
| GET | `/api/v1/projects/{project_id}/progress` | 进度 DTO |
| POST | `/api/v1/projects/{project_id}/runs` | 启动运行 + `graph.invoke`；已有活动运行时返回 409 |
| POST | `/api/v1/projects/{project_id}/reviews` | 持久化审核 + `Command(resume=...)`；不处于等待状态时返回 409 |
| GET | `/api/v1/projects/{project_id}/artifacts` | 列表 |
| GET | `/api/v1/artifacts/{artifact_id}` | 获取 |
| GET | `/api/v1/generation-jobs/{job_id}` | 获取 |
| GET | `/api/v1/projects/{project_id}/events` | 列出事件 |

生命周期：

1. 执行 `init_db()`
2. 打开 `PostgresSaver.from_conn_string(...)`，执行 `setup()`，编译图，并存入 `app.state`
3. 关闭时释放 checkpointer/连接池

`POST /runs` 在提交 `start_run` 后，必须使用配置中的 thread_id 调用图；发生中断时，保留服务/节点设置的状态（`awaiting_review`）。

`POST /reviews`：验证是否处于等待状态；调用 `create_review`；调用 `Command(resume={"decision", "comment"})`。

- [ ] **步骤 1：编写 API 冒烟失败测试**

```python
# tests/test_api_integration.py
from fastapi.testclient import TestClient

from ai_video.api.main import create_app


def test_create_project():
    app = create_app()
    with TestClient(app) as client:
        r = client.post("/api/v1/projects", json={"title": "Demo", "source_prompt": "一只猫的旅行"})
        assert r.status_code == 201
        body = r.json()
        assert "id" in body
        g = client.get(f"/api/v1/projects/{body['id']}")
        assert g.status_code == 200
```

- [ ] **步骤 2：运行——预期 FAIL**

- [ ] **步骤 3：实现 API**

为测试提供 `create_app()` 工厂。使用同步路由处理器（`def` 而不是 `async def`），以匹配同步的图/SQLAlchemy。

- [ ] **步骤 4：运行冒烟测试——PASS**

- [ ] **步骤 5：提交**

```bash
git add src/ai_video/api tests/test_api_integration.py
git commit -m "feat: expose FastAPI project run and review endpoints"
```

---

### 任务 7：集成测试——正常路径、驳回、重启、幂等提交与运行冲突 409

**文件：**
- 修改：`tests/test_api_integration.py`
- 创建：`tests/conftest.py`（如有需要，提供共享 client fixture）
- 修改：`README.md`，补充完整运行说明

**接口：**
- 输入：完整应用 + Postgres
- 产出：覆盖设计 DoD 且在本地 CI 环境通过的测试套件

- [ ] **步骤 1：编写失败/扩展集成测试**

```python
def test_happy_path_review_and_complete():
    app = create_app()
    with TestClient(app) as client:
        p = client.post("/api/v1/projects", json={"title": "Demo", "source_prompt": "一只猫的旅行"}).json()
        run = client.post(f"/api/v1/projects/{p['id']}/runs")
        assert run.status_code == 201
        progress = client.get(f"/api/v1/projects/{p['id']}/progress").json()
        assert progress["status"] == "awaiting_review"
        rev = client.post(
            f"/api/v1/projects/{p['id']}/reviews",
            json={"decision": "approve", "comment": None},
        )
        assert rev.status_code == 200
        progress2 = client.get(f"/api/v1/projects/{p['id']}/progress").json()
        assert progress2["status"] == "ready_for_compose"
        arts = client.get(f"/api/v1/projects/{p['id']}/artifacts").json()
        assert len(arts) >= 2


def test_duplicate_run_returns_409():
    ...


def test_reject_then_approve_via_api():
    ...


def test_restart_resume_with_new_app_instance():
    # Client1: create + run → awaiting_review
    # Drop client/app
    # Client2: new create_app() → POST reviews approve → ready_for_compose
    ...
```

对于幂等提交：增加一个工作流级测试，通过服务 `get_or_create_mock_media_job`（已在任务 3 中实现）两次调用 `submit_mock_media_job` 节点逻辑；**同时**增加集成断言，确保批准后仅存在一条 `generation-jobs` 记录。

- [ ] **步骤 2：运行测试套件——修复直至全部通过**

运行：`pytest tests/ -v`  
预期：全部 PASS

- [ ] **步骤 3：更新 README**

记录以下命令：

```bash
docker compose -f infra/docker/docker-compose.yml up -d
cp .env.example .env
uv sync --extra dev
uv run uvicorn ai_video.api.main:app --app-dir src --reload
uv run pytest
```

- [ ] **步骤 4：提交**

```bash
git add tests README.md
git commit -m "test: cover happy path, reject loop, restart resume, and run conflicts"
```

---

### 任务 8：规范全面自检与最终 DoD 提交

**文件：**
- 修改：`docs/superpowers/specs/2026-12-08-ai-video-skeleton-slice-design.md`（仅在代码完成后将状态改为已实现/计划已执行；规划阶段标记为“计划已就绪”）
- 验证未意外引入 Shot/Redis/前端

- [ ] **步骤 1：运行完整 pytest 与手动 API curl 冒烟测试**

```bash
pytest tests/ -v
# optional curl: create → runs → reviews → progress
```

- [ ] **步骤 2：确认规范中的 DoD 检查清单全部满足**

- [ ] **步骤 3：提交所有文档调整**

```bash
git add docs/superpowers/specs/2026-12-08-ai-video-skeleton-slice-design.md docs/superpowers/plans/2026-12-08-ai-video-skeleton-slice.md
git commit -m "docs: mark skeleton slice plan ready for execution"
```

---

## 计划自检

**1. 规范覆盖情况**

| 规范项 | 任务 |
|---|---|
| 仅使用 Compose Postgres | 任务 1 |
| 本地存储目录 | 任务 1、5 |
| 领域表子集 | 任务 2 |
| 活动运行冲突 409 | 任务 3、6、7 |
| 模拟简报/内容 | 任务 4 |
| 六节点图 + 中断 | 任务 5 |
| 提交/等待拆分 + 幂等性 | 任务 3、5、7 |
| API 列表 | 任务 6 |
| 正常/驳回/重启/幂等测试 | 任务 7 |
| README | 任务 1、7 |
| 不包含前端/Redis/服务提供商 | 全局约束 |

**2. 占位符扫描：** 已修正含糊的运行冲突与中断 API 说明；实施者必须在任务 5 中根据实际观察固定 LangGraph invoke 的中断形式（`version="v2"` 或 `__interrupt__`），不得扩大范围。

**3. 类型一致性：** `thread_id == str(workflow_run.id)`；服务、API JSON 与测试中的状态统一使用相同枚举字符串值（`awaiting_review`、`ready_for_compose`）；审核恢复载荷始终为 `{decision, comment}`。

---

## 执行交接

计划已完成，并保存至 `docs/superpowers/plans/2026-12-08-ai-video-skeleton-slice.md`。

**两种执行方式：**

1. **子智能体驱动（推荐）**——每个任务派发一个新的子智能体，并在任务之间进行审核  
2. **内联执行**——在本会话中使用 executing-plans 和 checkpoints 执行任务  

选择哪种方式？
