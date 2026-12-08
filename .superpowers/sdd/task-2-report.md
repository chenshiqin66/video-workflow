# 任务 2 报告

**状态：** 完成

**提交：** `feat: 多镜枚举、并发/镜数配置、Shot 唯一约束与幂等键`

**测试：**
- `tests/test_multi_shot_enums_config.py`
- `tests/test_shot_domain_services.py`
- `tests/test_shot_enums_config.py`
- `tests/test_shot_models.py`
- `tests/test_workflow_unit.py`（28 passed）
- `tests/test_api_integration.py -m "not media"`（16 passed, 1 deselected）

**实现：**
- `ProjectStatus` / `WorkflowRunStatus` 增加 `shots_approved`、`partial_failed`
- `ShotStatus.FAILED`
- `SHOTS_APPROVED`、`PARTIAL_FAILED` 进入 `TERMINAL_RUN_STATUSES`；`AWAITING_SHOT_REVIEW` 仍在 `ACTIVE_RUN_STATUSES`
- `Settings.media_max_concurrency=2`、`max_shots_per_project=8`，并写入 `.env.example`
- `Shot` 唯一约束 `(project_id, shot_number)`，`ensure_schema` 补 `uq_shots_project_id_shot_number`
- 幂等键 `f"{run_id}:shot{shot_number}:{kind}:gen{generation}"`；`nodes._submit_media_job` 用镜头行的 `shot_number`
- `ShotReviewCreate.shot_id` 对 approve / reject 必填

**顾虑：**
- `post_shot_review` 仍忽略 body 里的 `shot_id`，继续取第一个 `awaiting_review` 镜头。校验已强制带上该字段，按镜恢复要等任务 5。
- 已有库若存在重复 `(project_id, shot_number)`，`CREATE UNIQUE INDEX` 会失败。本机测试库有一条由红灯测试写入的重复行，已手工删掉后再建索引。
- 现有媒体图仍只物化第 1 镜，因此线上键暂时还是 `shot1`。多镜键要等 fan-out 把 `shot_number` 写进各分支。
- 配置项没有下限校验，`0` 或负数也能通过。
