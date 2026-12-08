# Task 6 Slice B 实施报告：API、集成测试与 README

## 状态

已完成。

## 实现摘要

- 审核 API 改为查找当前待审的 `storyboard`，审核记录以该 Artifact ID 为目标，不再依赖旧 `CONTENT_BUNDLE`。
- LangGraph resume 载荷新增 `redo_from`，支持从指定内容角色局部重做。
- 集成测试覆盖六类 Artifact、`content_approved` 终态、审核事件、story 及下游重做、重启恢复、活动运行 409、审核和启动失败恢复。
- happy path 与 reject path 均验证项目不创建新的 `GenerationJob`。
- 新增 reject 缺失 `redo_from` 返回 422 的 API 回归测试。
- README 更新为切片 B 内容链、总审语义、模型配置、Compose 启停和全量测试命令。

## 验证结果

- 隔离 PostgreSQL 数据库执行 `pytest tests/test_api_integration.py -q`：8 passed。
- 隔离 PostgreSQL 数据库执行 `pytest tests -q`：53 passed。
- Python `compileall`：通过。
- IDE lint：无错误。
- `git diff --check`：通过。

## 环境说明

默认本地数据库残留旧版本产生的重复 `created_by_task_id`，新唯一索引会在应用启动时拒绝该脏数据。本次未删除用户数据，改用全新隔离数据库完成全量验证；旧库升级前应先清理重复记录。
