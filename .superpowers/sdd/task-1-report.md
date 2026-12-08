# Task 1 实施报告：枚举、配置与 Review schema

## 状态

已完成。

## 实现内容

- 为项目和工作流增加 `CONTENT_APPROVED` 状态。
- 增加 `RESEARCH`、`STORY_OUTLINE`、`SCRIPT`、`DIALOGUE`、`STORYBOARD` 产物类型，并保留兼容用的 `CONTENT_BUNDLE`。
- 增加内容 LLM 模式、密钥、Base URL 和模型配置；模式仅允许 `mock` 或 `real`。
- 为 `ReviewCreate` 增加 `redo_from`，拒绝审核时强制填写，并限制为任务指定的六个阶段。
- 更新 `.env.example` 和既有拒绝审核 API 用例。

## TDD 记录

1. 先新增 `tests/test_content_enums_config.py`。
2. RED：5 个测试均按预期失败，原因分别是枚举、配置字段和校验尚不存在。
3. GREEN：完成最小实现后，目标测试 5/5 通过。
4. 补全六个允许阶段的参数化覆盖后，全量测试 34/34 通过。

## 验证

- `.\.venv\Scripts\python.exe -m pytest -v`：34 passed。
- `git diff --check`：通过。
- IDE lint：无错误。

## 自审与关注点

- 实现范围与 brief 一致，未移除旧 `CONTENT_BUNDLE` 路径。
- 首次全量测试暴露既有事件排序在时间戳相同时可能不稳定；复跑通过，本任务未越界修改该逻辑。后续可用单调序号或确定性创建顺序消除该隐患。
- 当前任务只定义并校验 `redo_from`；其在后续工作流中的实际回退语义应由 Slice B 后续任务接入。
# Task 1 Report: Scaffold, Compose Postgres, Config, DB Bootstrap

## Status

DONE

The requested scaffold, configuration, SQLAlchemy bootstrap, Compose definition, test, editable install, live PostgreSQL verification, and commits are complete.

## Commit

`b936e59 chore: scaffold project, postgres compose, and db settings`

`4cb6abb fix: use IPv4 for local postgres connections`

## Implementation

- Added the Python 3.12 project metadata and Hatch src-layout package configuration in `pyproject.toml`.
- Added the exact application/runtime dependencies and `dev` test dependencies from the task brief.
- Added `.env.example` with the specified business DB, checkpoint DB, storage, host, and port defaults, using `127.0.0.1` to avoid Windows `localhost` IPv6 connection hangs.
- Added PostgreSQL 16 Compose configuration with the specified credentials, published port, and health check.
- Added `ai_video.config.Settings` and cached `get_settings()`.
- Added SQLAlchemy `Base`, lazy engine/session factory bootstrap with a 10-second connection timeout, `init_db()`, and transactional `get_session()`.
- Added package version, storage placeholder, setup/test README, and required integration tests.
- Updated `.gitignore` to the task brief's specified entries.

## TDD Evidence

### RED

Command:

```text
python -m pytest tests/test_health_db.py -v
```

Result before implementation:

```text
ERROR tests/test_health_db.py
ModuleNotFoundError: No module named 'ai_video'
collected 0 items / 1 error
```

This is the expected initial failure from the brief.

### GREEN / Verification

`uv` was unavailable, so the documented fallback was used:

```text
python -m venv .venv
.\.venv\Scripts\python.exe -m pip install -e ".[dev]"
```

Result: editable build and dependency installation completed successfully.

Package/config verification:

```text
0.1.0 postgresql+psycopg://ai_video:ai_video@127.0.0.1:5432/ai_video
```

Final health test:

```text
tests/test_health_db.py::test_settings_have_database_url PASSED
tests/test_health_db.py::test_init_db_connects PASSED
2 passed in 0.34s
```

This confirms the settings contract and a real `SELECT 1` round trip through SQLAlchemy to the healthy PostgreSQL 16 Compose service.

The controller confirmed `docker-postgres-1` healthy on port 5432. The current agent shell still does not expose `docker` on PATH, but the live database test passed and independently verifies service reachability.

## Self-review

- Confirmed files and values match the task brief.
- Confirmed editable src-layout packaging imports `ai_video` successfully.
- Confirmed `git diff --check` reports no whitespace errors.
- Confirmed IDE diagnostics report no linter errors in changed Python files.
- No unrelated product functionality was added.
- Confirmed both required health tests pass against live PostgreSQL.
- Confirmed the branch worktree is clean after both commits.

## 评审修复

- 在 `.gitignore` 中恢复 `.worktrees/`、`worktrees/` 和 `.superpowers/`，并保留 Task 1 中虚拟环境、环境文件、存储、缓存及构建产物等忽略项。
- 将 README 的叙述性内容改为简体中文，并补充 PostgreSQL Compose 启动、复制 `.env`、安装依赖、执行测试及启动 Uvicorn 的命令。

### 修复验证

执行命令：

```text
.venv/Scripts/python.exe -m pytest tests/test_health_db.py -v
```

测试结果：

```text
tests/test_health_db.py::test_settings_have_database_url PASSED
tests/test_health_db.py::test_init_db_connects PASSED
2 passed in 0.46s
```
