# Task 2 实施报告：内容输出 Schema 与 Mock fixtures

## 状态

已完成。

## 实现内容

- 新增六类内容角色的 Pydantic 输出模型，统一包含 `schema_version: Literal["1"]`、原始提示词和修订说明。
- 为剧本场景、对白段落和分镜镜头增加结构化子模型与基础数值约束。
- 新增 `build_for_role`，为 `brief`、`research`、`story`、`script`、`dialogue`、`storyboard` 生成确定性 fixture。
- research fixture 明确区分事实与推断，并提供标记为占位数据的 sources；storyboard fixture 提供有序镜头、时长和对白引用。
- 未知角色会抛出明确的 `ValueError`。

## TDD 记录

1. 先扩展 `tests/test_mock_agents.py`，覆盖六个角色的 Schema 校验、research 占位来源、分镜顺序和未知角色。
2. RED：测试收集按预期因 `build_for_role` 尚不存在而失败。
3. GREEN：完成最小 Schema 与 fixtures 后，目标测试 11/11 通过。

## 验证

- `.\.venv\Scripts\python.exe -m pytest tests/test_mock_agents.py -v`：11 passed。
- 目标测试与既有事件排序用例联合复核：12 passed。
- `git diff --check`：通过。
- IDE lint：无错误。
- 全量测试两次均为 42 passed、1 个既有排序用例失败；失败用例不同，均是相同时间戳下排序不稳定，单独复跑可通过。

## 自审与关注点

- 本次仅修改任务指定的 Agent Schema、mock runtime 和测试，保留工作区中既有的 `task-1-report.md` 未提交修改。
- 既有 `list_artifacts` 与事件列表只按时间戳排序；SQLite 时间戳碰撞会造成测试偶发反序。建议后续增加稳定的次级排序键（如创建序号或 ID），但本任务未越界修改领域服务。
- fixtures 是确定性开发数据，不应被当作事实来源；research source 已显式标记 `placeholder: true`。
