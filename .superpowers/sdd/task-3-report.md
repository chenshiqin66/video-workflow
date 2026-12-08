# Task 3 实施报告：Agent Runtime 与 Provider 切换

## 状态

已完成。

## 实现内容

- 新增 `ContentLLMProvider` Protocol，以及确定性的 mock Provider。
- 新增 OpenAI Chat Completions 兼容 Provider，支持 API Key 校验、JSON Object 请求、HTTP 错误传播，以及无效 JSON 的一次重试。
- 新增 Provider 工厂，按 `content_llm_mode` 在 mock 与 real 实现间切换。
- 新增 Provider 无关的 `run_content_step`：构造角色提示词及上游 JSON 上下文，并使用对应 Pydantic Schema 校验输出。
- 将 `httpx` 从开发依赖提升为运行时依赖，避免生产安装后导入 real Provider 失败。

## TDD 记录

1. 先新增 `tests/test_content_runtime.py`，覆盖 mock story、缺失 Key、MockTransport 成功响应、无效 JSON 重试和 runtime 结构校验。
2. RED：测试收集按预期因 `ai_video.agents.providers` 尚不存在而失败。
3. GREEN：完成 Provider 与 runtime 后，目标相关测试 27/27 通过。

## 验证

- `.\.venv\Scripts\python.exe -m pytest -q`：48 passed。
- `git diff --check`：通过。
- IDE lint：无错误。

## 自审与关注点

- OpenAI Provider 的“一次重试”针对 JSON 解码及对象格式失败；角色业务 Schema 的最终校验由 runtime 统一负责。
- 当前上游 artifact 作为紧凑 JSON 传给模型；后续若 artifact 体积增长，应增加长度预算、字段裁剪或摘要策略。
- `list_events` 及相关领域查询已经按 `(created_at, id)` 排序，本任务未重复修改。
- 保留工作区中既有的 `task-1-report.md` 未提交修改。

## Important findings 修复

- `run_content_step` 在 Provider 输出未通过 Pydantic Schema 校验时，会再次调用同一 Provider；总计最多尝试 2 次，两次均失败才抛出结构校验错误。
- 新增“首次 Schema 校验失败、第二次成功”的回归测试，并断言 Provider 恰好调用 2 次。
- `.\.venv\Scripts\python.exe -m pytest -q tests/test_content_runtime.py`：6 passed。
- `git diff --check`：通过。
