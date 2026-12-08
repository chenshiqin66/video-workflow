# 任务 8 验收报告

## 结论

切片 A 已实现并通过 Definition of Done 验收。

## 验证记录

- 完整测试：`.venv\Scripts\python.exe -m pytest tests -v`
- 结果：19 项全部通过，耗时 3.99 秒
- PostgreSQL：`docker compose -f infra/docker/docker-compose.yml up -d` 成功，`postgres:16` 健康检查为 `healthy`
- HTTP 冒烟：使用 `curl` 完成创建项目 → 启动运行 → 查询待审状态 → 批准审核 → 查询最终进度
- 冒烟结果：`awaiting_review` → `ready_for_compose`；2 个 Artifact；GenerationJob 状态为 `succeeded`；8 个事件

## DoD 检查

- [x] Compose 仅定义并启动 PostgreSQL
- [x] 设计规格列出的 9 个 API 路由均已实现
- [x] LangGraph 主图包含设计的 7 个节点、中断/恢复、驳回循环
- [x] 正常、驳回、重启恢复、任务幂等、重复运行 409 等核心测试通过
- [x] README 包含起库、启动 API、运行测试说明
- [x] 源码扫描未引入 Shot、Redis、React、MinIO、Asset 或 CompositionJob
- [x] 设计规格状态已更新为“已实现；实施计划已执行”

## 注意事项

仓库根目录没有 Compose 文件，必须使用 README 规定的 `-f infra/docker/docker-compose.yml` 参数。Docker 提示同一 Compose 项目名下存在其他仓库遗留的孤儿容器，但本切片配置本身仍仅包含 PostgreSQL，验收未使用或删除这些外部容器。

设计规格原 DoD 将主图误写为“6 步”，但第 3.1 节实际列出 7 个节点；验收时已修正计数，未改变实现范围。

补充复核：设计规格 DoD 中的 PostgreSQL 启动命令已修正为 `docker compose -f infra/docker/docker-compose.yml up -d`，并确认 README 使用相同命令。

## 全分支复核重要问题修复

- `POST /runs` 与 `POST /reviews` 现在捕获图执行异常，将运行标记为 `failed`，保存 `last_error`，追加 `run_failed` 事件并返回 HTTP 500。
- 审核决定改为图恢复成功后再写入；恢复失败不会留下成功的 `ReviewDecision`。
- 失败运行不再占用活动运行位置，客户端可重新启动新运行。
- `understand_brief` 使用稳定任务 ID 复用创意简报；`produce_content_bundle` 复用当前待审内容，并按版本写入稳定任务 ID。
- `mark_ready_for_compose` 在终态重放时直接返回，不重复写入 `completed` 事件。
- 新增启动失败恢复、审核恢复失败、内容节点重放和完成节点重放测试。
- 验证命令：`.venv\Scripts\python.exe -m pytest tests -v`
- 验证结果：23 项全部通过，耗时 2.34 秒；Python 语法检查、差异格式检查和 IDE lint 均通过。
