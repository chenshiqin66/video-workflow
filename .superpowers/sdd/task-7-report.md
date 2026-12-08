# 任务 7 实施报告

## 完成内容

- 扩展 API 集成测试，覆盖正常审核完成、驳回后再次批准、应用重启后恢复、重复运行返回 409。
- 正常路径和恢复路径均断言批准后只存在一条 `generation_jobs` 记录。
- 保留工作流级媒体任务幂等测试，验证重复提交复用同一任务。
- 更新 README，补充 PostgreSQL、环境配置、依赖安装、开发服务器和完整测试命令。

## 验证结果

- `.\.venv\Scripts\python.exe -m pytest tests\ -v`
- 结果：`19 passed`
- IDE 诊断：无新增 lint 错误。
- `git diff --check`：通过（仅提示 Windows 下 README 的 LF/CRLF 自动转换）。

## 环境说明

本机没有可用的 Docker CLI，但已运行的 PostgreSQL 可正常连接；集成测试和完整测试套件均使用该数据库通过。

## Events API 契约补充

- 在正常运行并完成审核的集成路径中请求 `GET /api/v1/projects/{id}/events`。
- 断言响应为可读取的非空列表，且每条事件稳定包含 `id`、`project_id`、`workflow_run_id`、`event_type`、`payload_json`、`created_at`。
- 断言事件关联当前项目和工作流运行，并覆盖 `run_started`、`content_approved`、`completed` 关键进度。
- 聚焦测试：`tests/test_api_integration.py`，结果 `5 passed`。
- 完整测试：`19 passed`。
- IDE 诊断：无 lint 错误。
