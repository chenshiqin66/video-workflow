# 任务 6 报告：FastAPI 路由与应用生命周期

## 完成内容

- 新增 `create_app()` 工厂及 `app` 入口，使用 FastAPI lifespan 初始化业务表。
- lifespan 打开并初始化 `PostgresSaver`，编译 LangGraph 并保存到 `app.state`，退出时释放连接。
- 实现 `/api/v1` 下的项目、进度、运行、审核、成果、生成任务和事件路由。
- 启动运行时使用持久化的 `thread_id` 调用图；重复活动运行返回 409，并携带已有运行 ID。
- 审核仅接受 `awaiting_review` 状态，持久化审核后通过 `Command(resume=...)` 恢复图。
- 修正 README 中 Uvicorn 入口为 `ai_video.api.main:app`。

## TDD 与验证

1. 先新增创建/获取项目冒烟测试。
2. 红灯结果：`ModuleNotFoundError: No module named 'ai_video.api'`。
3. 实现后冒烟测试通过。
4. 新增活动运行冲突集成测试，验证图进入 `awaiting_review` 且重复启动返回 409。
5. 完整测试：`16 passed in 1.17s`。
6. IDE 静态检查：无新增诊断；`git diff --check` 通过。

## 注意事项

- 本任务按计划只覆盖创建/获取、运行冲突和进度冒烟；审核批准、驳回及跨应用实例恢复的完整端到端测试属于任务 7。
- 测试依赖本机 `127.0.0.1` 的 PostgreSQL 服务及 `.venv`。
