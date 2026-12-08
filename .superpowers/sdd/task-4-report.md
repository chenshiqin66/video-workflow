# Task 4 实施报告：内容链领域服务

## 状态

已完成。

## 实现内容

- 建立六个内容角色的顺序及 Artifact 类型映射。
- 新增从指定角色起失效当前及下游 Artifact 的服务，并按项目隔离更新。
- 新增内容链待审核、批准状态批量更新服务。
- 新增标准任务 ID 生成及按项目、任务 ID 复用 Artifact 的查询服务。
- 非法 `redo_from` 会抛出明确的 `ValueError`。

## TDD 记录

1. 先新增 supersede 顺序、项目隔离、审核状态、任务 ID 与复用查询测试。
2. RED：测试收集按预期因 `ROLE_ORDER` 等新接口尚不存在而失败。
3. GREEN：完成最小实现后，领域服务测试 8/8 通过。

## 验证

- `.\.venv\Scripts\python.exe -m pytest -q`：53 passed。
- `git diff --check`：通过。
- IDE lint：无错误。

## 自审与关注点

- 所有查询前显式 `flush`，兼容项目当前 `autoflush=False` 的 Session 配置。
- 批量状态更新同时按 `project_id` 和 Artifact ID 过滤，避免跨项目误更新。
- 空 Artifact ID 列表直接返回；已有 `superseded` Artifact 不重复处理。
- 保留工作区中既有的 `task-1-report.md` 未提交修改。
