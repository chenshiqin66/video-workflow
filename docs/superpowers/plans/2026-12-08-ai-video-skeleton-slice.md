# AI Video Skeleton Slice (A) Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** Build a thin vertical slice that proves LangGraph orchestration, Postgres checkpointer persistence, human-review interrupt/resume, and idempotent mock media job submission — exposed only via FastAPI + pytest.

**Architecture:** One installable Python package `ai_video` (maps to the design’s logical modules). FastAPI starts/resumes a LangGraph main graph backed by `PostgresSaver`. Business facts live in SQLAlchemy tables in the same Postgres instance; Graph State stores IDs only. Content and media steps are deterministic mocks. No frontend, Redis, or real providers.

**Tech Stack:** Python 3.12+, FastAPI, SQLAlchemy 2.x + psycopg, LangGraph + `langgraph-checkpoint-postgres`, Pydantic v2, pytest, Docker Compose (Postgres only), uv for packaging.

## Global Constraints

- Scope = design spec `docs/superpowers/specs/2026-12-08-ai-video-skeleton-slice-design.md` only; no frontend, Redis, MinIO, real LLM/providers, Shot/Asset/Composition tables.
- `thread_id == str(workflow_run.id)`.
- One active WorkflowRun per project; duplicate `POST /runs` → HTTP 409 with existing run id.
- Reviews accepted only when run status is `awaiting_review`; else 409.
- Terminal happy-path status: `ready_for_compose`.
- `submit_mock_media_job` and `await_media_completion` must be separate nodes; submit uses unique `idempotency_key`.
- No auth in this slice.
- TDD: failing test → implement → pass → commit per task.
- Official LangGraph interrupt semantics: on resume, the interrupted **node restarts from the beginning**; keep side effects after `interrupt()` or behind idempotent guards.

---

## File Structure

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

Responsibility notes:
- `domain/services.py` owns business writes and idempotent job creation.
- `workflow/nodes.py` calls services; does not embed SQL.
- `api/routes.py` is thin HTTP adaptation.
- Tests talk to real Postgres from Compose (integration) plus pure unit tests where noted.

---

### Task 1: Scaffold, Compose Postgres, Config, DB Bootstrap

**Files:**
- Create: `pyproject.toml`
- Create: `.gitignore`
- Create: `.env.example`
- Create: `README.md`
- Create: `infra/docker/docker-compose.yml`
- Create: `src/ai_video/__init__.py`
- Create: `src/ai_video/config.py`
- Create: `src/ai_video/db.py`
- Create: `storage/.gitkeep`
- Test: `tests/test_health_db.py`

**Interfaces:**
- Consumes: none
- Produces: `Settings` via `get_settings()`; `get_engine()`, `SessionLocal`, `init_db()`; Compose Postgres on `localhost:5432`

- [ ] **Step 1: Write failing test for settings + DB connect**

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

- [ ] **Step 2: Run test to verify it fails**

Run: `pytest tests/test_health_db.py -v`  
Expected: FAIL (`ModuleNotFoundError: ai_video` or missing files)

- [ ] **Step 3: Create project files**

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

`storage/.gitkeep`: empty file.

`README.md` minimal: how to `docker compose -f infra/docker/docker-compose.yml up -d`, copy `.env.example` → `.env`, `uv sync --extra dev` (or `pip install -e ".[dev]"`), `pytest`.

- [ ] **Step 4: Start Postgres and install package**

```bash
docker compose -f infra/docker/docker-compose.yml up -d
# wait until healthy
uv sync --extra dev
# OR: python -m venv .venv && .venv/Scripts/pip install -e ".[dev]"
```

- [ ] **Step 5: Run test to verify it passes**

Run: `pytest tests/test_health_db.py -v`  
Expected: PASS

- [ ] **Step 6: Commit**

```bash
git add pyproject.toml .gitignore .env.example README.md infra/docker/docker-compose.yml src/ai_video/__init__.py src/ai_video/config.py src/ai_video/db.py storage/.gitkeep tests/test_health_db.py
git commit -m "chore: scaffold project, postgres compose, and db settings"
```

---

### Task 2: Domain Enums, Models, Schemas

**Files:**
- Create: `src/ai_video/domain/__init__.py`
- Create: `src/ai_video/domain/enums.py`
- Create: `src/ai_video/domain/models.py`
- Create: `src/ai_video/domain/schemas.py`
- Modify: `src/ai_video/db.py` (`init_db` creates tables)
- Test: `tests/test_domain_models.py`

**Interfaces:**
- Consumes: `Base` from `ai_video.db`
- Produces: ORM models `Project`, `WorkflowRun`, `Artifact`, `GenerationJob`, `ReviewDecision`, `WorkflowEvent`; enums listed below; Pydantic create/read schemas

- [ ] **Step 1: Write failing model persistence test**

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

- [ ] **Step 2: Run test to verify it fails**

Run: `pytest tests/test_domain_models.py -v`  
Expected: FAIL (missing domain modules)

- [ ] **Step 3: Implement enums, models, schemas, create_all**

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

`src/ai_video/domain/models.py` — SQLAlchemy 2.0 mapped classes with UUID PKs, timestamps (`created_at`/`updated_at` where applicable), JSON columns for `content_json` / `payload_json`, unique constraint on `GenerationJob.idempotency_key`, FK `project_id` / `workflow_run_id` as specified in the design. Include fields:

- Project: id, title, source_prompt, status, target_duration, aspect_ratio, resolution, frame_rate, language, created_at, updated_at
- WorkflowRun: id, project_id, thread_id, status, current_stage, started_at, finished_at, last_error
- Artifact: id, project_id, artifact_type, title, version_number, status, content_json, schema_version, created_by_task_id, created_at
- GenerationJob: id, project_id, workflow_run_id, job_type, status, idempotency_key, provider, provider_task_id, request_summary, result_uri, error_message, created_at, updated_at
- ReviewDecision: id, project_id, workflow_run_id, target_type, target_id, decision, comment, created_at
- WorkflowEvent: id, project_id, workflow_run_id, event_type, payload_json, created_at

`src/ai_video/domain/schemas.py` — Pydantic models: `ProjectCreate`, `ProjectRead`, `ProgressRead`, `ReviewCreate`, `ArtifactRead`, `GenerationJobRead`, `WorkflowEventRead`, `WorkflowRunRead`.

Update `init_db()`:

```python
def init_db() -> None:
    from ai_video.domain import models  # noqa: F401

    engine = get_engine()
    Base.metadata.create_all(bind=engine)
```

- [ ] **Step 4: Run test to verify it passes**

Run: `pytest tests/test_domain_models.py -v`  
Expected: PASS

- [ ] **Step 5: Commit**

```bash
git add src/ai_video/domain tests/test_domain_models.py src/ai_video/db.py
git commit -m "feat: add domain enums, ORM models, and schemas"
```

---

### Task 3: Domain Services (Project, Artifact, Job, Review, Events)

**Files:**
- Create: `src/ai_video/domain/services.py`
- Test: `tests/test_domain_services.py`

**Interfaces:**
- Consumes: ORM models + enums; `Session`
- Produces:
  - `create_project(session, title, source_prompt) -> Project`
  - `get_project(session, project_id) -> Project | None`
  - `start_run(session, project_id) -> WorkflowRun`  # raises `ActiveRunExistsError` if active exists
  - `get_active_run(session, project_id) -> WorkflowRun | None`
  - `set_run_stage(session, run, stage, status)`
  - `create_artifact(...)` / `list_artifacts` / `get_artifact`
  - `supersede_pending_content(session, project_id)`
  - `create_review(session, ...) -> ReviewDecision`
  - `get_or_create_mock_media_job(session, *, project_id, workflow_run_id, idempotency_key) -> tuple[GenerationJob, bool]`  # bool created
  - `mark_job_succeeded(session, job, result_uri)`
  - `append_event(session, ...)`
  - `build_progress(session, project_id) -> ProgressRead`

Active run statuses: `running`, `awaiting_review` (not terminal). Terminal: `ready_for_compose`, `failed`.

- [ ] **Step 1: Write failing service tests**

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

- [ ] **Step 2: Run test to verify it fails**

Run: `pytest tests/test_domain_services.py -v`  
Expected: FAIL (services missing)

- [ ] **Step 3: Implement `services.py`**

Implement the functions listed in Interfaces. Rules:

- `start_run`: create `WorkflowRun` with `id=uuid4()`, `thread_id=str(id)`, status `running`, stage `create_or_load_context`; set project status `running`; append event `run_started`.
- `get_or_create_mock_media_job`: if key exists return `(job, False)`; else create with `provider="mock"`, `provider_task_id=f"mock-{uuid4()}"`, status `submitted`, `job_type="mock_video"`, then optionally advance to `running` in same call or leave for await node — **for this slice, create as `submitted`**; await node marks succeeded.
- Raise `ActiveRunExistsError` (custom exception in same module).

- [ ] **Step 4: Run tests to verify they pass**

Run: `pytest tests/test_domain_services.py -v`  
Expected: PASS

- [ ] **Step 5: Commit**

```bash
git add src/ai_video/domain/services.py tests/test_domain_services.py
git commit -m "feat: add domain services with active-run and job idempotency"
```

---

### Task 4: Mock Agent Runtime

**Files:**
- Create: `src/ai_video/agents/__init__.py`
- Create: `src/ai_video/agents/mock_runtime.py`
- Test: `tests/test_mock_agents.py`

**Interfaces:**
- Consumes: `source_prompt: str`, optional `revision_note: str | None`
- Produces:
  - `build_creative_brief(source_prompt: str) -> dict`
  - `build_content_bundle(brief: dict, revision_note: str | None = None) -> dict`

- [ ] **Step 1: Write failing tests**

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

- [ ] **Step 2: Run test to verify it fails**

Run: `pytest tests/test_mock_agents.py -v`  
Expected: FAIL

- [ ] **Step 3: Implement mock fixtures**

Return deterministic dicts (no randomness required). Include `schema_version: "1"`.

- [ ] **Step 4: Run tests — expect PASS**

- [ ] **Step 5: Commit**

```bash
git add src/ai_video/agents tests/test_mock_agents.py
git commit -m "feat: add mock creative brief and content bundle fixtures"
```

---

### Task 5: LangGraph Main Graph (Interrupt, Reject Loop, Idempotent Media)

**Files:**
- Create: `src/ai_video/workflow/__init__.py`
- Create: `src/ai_video/workflow/state.py`
- Create: `src/ai_video/workflow/nodes.py`
- Create: `src/ai_video/workflow/graph.py`
- Test: `tests/test_workflow_unit.py`

**Interfaces:**
- Consumes: domain services, mock agents, `Settings.checkpoint_database_url`, `Settings.storage_root`
- Produces:
  - `build_graph(checkpointer) -> CompiledGraph`
  - `make_checkpointer()` context/helper that yields `PostgresSaver` after `setup()`
  - Graph input: `{"project_id": str, "workflow_run_id": str}`
  - Review resume payload: `{"decision": "approve"|"reject", "comment": str | None}`

**Graph edges:**

```text
START → create_or_load_context → understand_brief → produce_content_bundle
  → await_content_review → (reject → produce_content_bundle | approve → submit_mock_media_job)
  → await_media_completion → mark_ready_for_compose → END
```

**Node rules:**

1. `create_or_load_context`: validate project/run exist; set stage; append event.
2. `understand_brief`: mock brief → Artifact `creative_brief` draft→can stay draft; store id in state `brief_artifact_id`.
3. `produce_content_bundle`: supersede previous pending content; create new `content_bundle` with status `pending_review`; set project+run to `awaiting_review`; store `content_artifact_id`.
4. `await_content_review`: **first line** may update nothing expensive; call `decision = interrupt({...})`; on approve mark artifact approved + set run `running`; on reject mark rejected/superseded, `append_event`, return `Command(goto="produce_content_bundle", update={"revision_note": decision.get("comment")})`; on approve return state updates and fall through to submit (or `Command(goto="submit_mock_media_job")`).
5. `submit_mock_media_job`: `idempotency_key = f"{workflow_run_id}:mock_media:v1"`; `get_or_create_mock_media_job`; write state `media_job_id`. Because interrupt resume restarts a node from the top, **do not** put non-idempotent work before `interrupt()` in the review node.
6. `await_media_completion`: load job; write a tiny placeholder file under `storage/{project_id}/{job_id}.mp4.txt`; `mark_job_succeeded`; never create a new job.
7. `mark_ready_for_compose`: set project+run status `ready_for_compose`, stage same name, `finished_at=now`, event `completed`.

Use `langgraph.types.interrupt` and `Command`. Prefer `graph.invoke(..., version="v2")` so interrupts are on `result.interrupts` (fallback: `__interrupt__` if pinned older API).

Checkpointer setup (sync):

```python
from langgraph.checkpoint.postgres import PostgresSaver

# PostgresSaver.from_conn_string(CHECKPOINT_DATABASE_URL) as checkpointer
# checkpointer.setup()
# graph = builder.compile(checkpointer=checkpointer)
```

Use `postgresql://` (not `postgresql+psycopg://`) for checkpoint URL.

- [ ] **Step 1: Write failing workflow tests (MemorySaver OK for unit path logic; one Postgres test optional here)**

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

Note: `build_graph` must accept `session_factory` so nodes open short-lived sessions (commit per node). Do **not** share one long request session across interrupt boundaries without care — prefer `session_factory()` inside each node.

- [ ] **Step 2: Run tests — expect FAIL**

- [ ] **Step 3: Implement state/nodes/graph**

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

Implement nodes + `build_graph` wiring with conditional `Command` edges as required by LangGraph (nodes returning `Command` need the graph to allow dynamic edges — use `builder.add_node` + `builder.set_entry_point` + add edges for linear parts; for review node use `Command(goto=...)` and add both targets as nodes).

- [ ] **Step 4: Run tests — expect PASS**

If `version="v2"` is unavailable in installed langgraph, adapt tests to `__interrupt__` API and document the pinned version in `pyproject.toml`.

- [ ] **Step 5: Commit**

```bash
git add src/ai_video/workflow tests/test_workflow_unit.py
git commit -m "feat: add LangGraph main graph with review interrupt and mock media"
```

---

### Task 6: FastAPI Routes + App Lifespan (Checkpointer)

**Files:**
- Create: `src/ai_video/api/__init__.py`
- Create: `src/ai_video/api/deps.py`
- Create: `src/ai_video/api/routes.py`
- Create: `src/ai_video/api/main.py`
- Test: `tests/test_api_integration.py` (start with create/get/progress stubs; full flows in Task 7)

**Interfaces:**
- Consumes: services, `build_graph`, Postgres checkpointer
- Produces: FastAPI app with routes under `/api/v1`

Routes:

| Method | Path | Behavior |
|---|---|---|
| POST | `/api/v1/projects` | create project |
| GET | `/api/v1/projects/{project_id}` | get project |
| GET | `/api/v1/projects/{project_id}/progress` | progress DTO |
| POST | `/api/v1/projects/{project_id}/runs` | start run + `graph.invoke`; 409 if active |
| POST | `/api/v1/projects/{project_id}/reviews` | persist review + `Command(resume=...)`; 409 if not awaiting |
| GET | `/api/v1/projects/{project_id}/artifacts` | list |
| GET | `/api/v1/artifacts/{artifact_id}` | get |
| GET | `/api/v1/generation-jobs/{job_id}` | get |
| GET | `/api/v1/projects/{project_id}/events` | list events |

Lifespan:

1. `init_db()`
2. open `PostgresSaver.from_conn_string(...)`, `setup()`, compile graph, stash on `app.state`
3. close checkpointer/pool on shutdown

`POST /runs` after `start_run` commit must call graph with config thread_id; when interrupted, leave statuses as services/nodes set (`awaiting_review`).

`POST /reviews`: validate awaiting; `create_review`; invoke `Command(resume={"decision", "comment"})`.

- [ ] **Step 1: Write failing API smoke test**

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

- [ ] **Step 2: Run — expect FAIL**

- [ ] **Step 3: Implement API**

`create_app()` factory for tests. Use sync route handlers (`def` not `async def`) to match sync graph/SQLAlchemy.

- [ ] **Step 4: Run smoke test — PASS**

- [ ] **Step 5: Commit**

```bash
git add src/ai_video/api tests/test_api_integration.py
git commit -m "feat: expose FastAPI project run and review endpoints"
```

---

### Task 7: Integration Tests — Happy, Reject, Restart, Idempotent Submit, 409 Runs

**Files:**
- Modify: `tests/test_api_integration.py`
- Create: `tests/conftest.py` (shared client fixture if useful)
- Modify: `README.md` with full run instructions

**Interfaces:**
- Consumes: full app + Postgres
- Produces: green CI-local suite covering design DoD

- [ ] **Step 1: Write failing/extended integration tests**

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

For idempotent submit: add a workflow-level test that calls `submit_mock_media_job` node logic twice via service `get_or_create_mock_media_job` (already in Task 3) **and** an integration assertion that only one `generation-jobs` row exists after approve.

- [ ] **Step 2: Run suite — fix until green**

Run: `pytest tests/ -v`  
Expected: all PASS

- [ ] **Step 3: Update README**

Document:

```bash
docker compose -f infra/docker/docker-compose.yml up -d
cp .env.example .env
uv sync --extra dev
uv run uvicorn ai_video.api.main:app --app-dir src --reload
uv run pytest
```

- [ ] **Step 4: Commit**

```bash
git add tests README.md
git commit -m "test: cover happy path, reject loop, restart resume, and run conflicts"
```

---

### Task 8: Spec Self-Check Sweep + Final DoD Commit

**Files:**
- Modify: `docs/superpowers/specs/2026-12-08-ai-video-skeleton-slice-design.md` (status → implemented/plan-executed only if code done; during planning mark “plan ready”)
- Verify no Shot/Redis/frontend slipped in

- [ ] **Step 1: Run full pytest + manual API curl smoke**

```bash
pytest tests/ -v
# optional curl: create → runs → reviews → progress
```

- [ ] **Step 2: Confirm DoD checklist from spec all met**

- [ ] **Step 3: Commit any doc tweaks**

```bash
git add docs/superpowers/specs/2026-12-08-ai-video-skeleton-slice-design.md docs/superpowers/plans/2026-12-08-ai-video-skeleton-slice.md
git commit -m "docs: mark skeleton slice plan ready for execution"
```

---

## Plan Self-Review

**1. Spec coverage**

| Spec item | Task |
|---|---|
| Compose Postgres only | Task 1 |
| Local storage dir | Tasks 1, 5 |
| Domain tables subset | Task 2 |
| Active run 409 | Tasks 3, 6, 7 |
| Mock brief/content | Task 4 |
| 6-node graph + interrupt | Task 5 |
| submit/await split + idempotency | Tasks 3, 5, 7 |
| API list | Task 6 |
| Happy/reject/restart/idempotent tests | Task 7 |
| README | Tasks 1, 7 |
| No frontend/Redis/providers | Global Constraints |

**2. Placeholder scan:** Fixed ambiguous run-conflict and interrupt API notes; implementers must pin observed LangGraph invoke interrupt shape (`version="v2"` vs `__interrupt__`) in Task 5 without expanding scope.

**3. Type consistency:** `thread_id == str(workflow_run.id)`; statuses use the same enum string values across services, API JSON, and tests (`awaiting_review`, `ready_for_compose`); review resume payload always `{decision, comment}`.

---

## Execution Handoff

Plan complete and saved to `docs/superpowers/plans/2026-12-08-ai-video-skeleton-slice.md`.

**Two execution options:**

1. **Subagent-Driven (recommended)** — dispatch a fresh subagent per task, review between tasks  
2. **Inline Execution** — execute tasks in this session with executing-plans and checkpoints  

Which approach?
