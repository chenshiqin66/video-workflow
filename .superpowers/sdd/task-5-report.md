# Task 5 Slice B 实施报告：内容主图

## 状态

已完成。

## TDD 记录

1. 先将工作流测试重写为六类内容 Artifact、`content_approved` 终态与 `redo_from=story` 局部重做。
2. RED：4 个测试按预期失败，暴露旧终态、缺少新节点及旧 Artifact 状态问题。
3. GREEN：实现新节点、动态路由、generation 幂等和无媒体主图后，工作流测试 5/5 通过。

## 实现摘要

- 主图改为 `context → brief → research → story → script → dialogue → storyboard → review → content_approved`，不再连接媒体节点。
- 六个内容节点统一调用 `run_content_step`，仅读取必要的直接上游 Artifact。
- Artifact 使用 `task_id_for(role, run_id, generation)` 与 `get_artifact_by_task_id` 幂等复用。
- storyboard 完成后将当前内容链统一标记为 `pending_review`。
- approve 批量批准当前链；reject 校验 `redo_from`，失效起点及下游，并以 `Command(goto=...)` 局部重跑。
- 重做代数保存在 Graph State；受影响角色递增，未受影响上游保持原 generation。
- 终态节点幂等写入项目和运行的 `content_approved`，仅产生一次同名事件。
- `set_run_stage` 将 `content_approved` 视为结束状态并记录 `finished_at`。

## 验证结果

- `.venv\Scripts\python.exe -m pytest tests/test_workflow_unit.py -v`：5 passed。
- 领域服务、Runtime 与工作流组合回归：19 passed。
- IDE lint：无错误。
- `git diff --check`：通过。

## 自审结论

- happy path 创建且批准六类 Artifact，不创建 `GenerationJob`。
- `redo_from=story` 只重建 story 及下游；brief/research 保留且最终获批。
- 节点重放不新增 Artifact 或创建事件。
- 保留工作区中既有的 `task-1-report.md` 修改，未纳入本任务提交。

## Medium Finding 修复补充

- 为 `Artifact.created_by_task_id` 增加数据库唯一约束；SQLite 与 PostgreSQL 均允许多行 `NULL`。
- `create_artifact` 在 SAVEPOINT 内写入；若并发写入触发 `IntegrityError`，按 `project_id + task_id` 回查并返回先写成功的 Artifact，不污染调用方事务。
- `init_db` 在 PostgreSQL 上执行同名 `CREATE UNIQUE INDEX IF NOT EXISTS`，补齐 `create_all` 无法修改既有表的问题。
- 新增顺序双写竞争模拟，验证同一 task id 最终只保留并复用首次写入。
- fresh schema 定向验证：`tests/test_domain_services.py` 9 passed；模型、领域服务与工作流回归 15 passed。
- 完整套件结果为 48 passed、4 failed；失败均为既有 API 审核路由仍查找已移除的 `CONTENT_BUNDLE`，不属于本次唯一约束改动。
- 本机历史测试库存在重复的非空 task id，唯一索引会明确拒绝创建；旧 PostgreSQL 库升级前需先清理此类重复数据。`NULL` 数据无需处理。
