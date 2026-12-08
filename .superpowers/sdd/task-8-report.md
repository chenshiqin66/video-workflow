# Task 8 报告：切片 C DoD 扫尾

## Status

DONE

## Commit

`docs: 完成切片 C DoD 验收说明`

## 验收

- 主图节点与边里没有 `mark_content_approved`。成功终态边是 `mark_shot_approved` → END。内容批准后 `Command(goto="materialize_shot_1")`，Run 保持运行直到 `shot_approved`。
- 默认 `MEDIA_MODE=mock`。`.env.example` 含 `MEDIA_MODE`、`IMAGE_API_KEY` / `IMAGE_API_BASE_URL` / `IMAGE_API_MODEL`、`VIDEO_API_KEY` / `VIDEO_API_BASE_URL` / `VIDEO_API_MODEL`。
- 切片 C spec 状态改为「已实现/待合并」，§7.2 DoD 已勾选。计划任务 8 清单已勾选。
- 删除未接线的 `WorkflowNodes.mark_content_approved`，以及会把 Run 写成 `CONTENT_APPROVED` 的 `test_mark_content_approved_does_not_duplicate_event`。主路径单元测试仍断言该节点不在图上。
- README 注明 `@pytest.mark.media` 看进程环境变量 `MEDIA_MODE`，只改 `.env` 不会取消跳过。

## 测试

`pytest tests -q --basetemp tests/.tmp-pytest`：93 passed，1 skipped（真媒体）。退出码 0。

## 遗留

- `WorkflowRunStatus.CONTENT_APPROVED` 仍在 `TERMINAL_RUN_STATUSES` 里。`set_run_stage` 若被显式写成该状态，仍会结束 Run。主图不会走到这里。
- `WorkflowNodes.mark_ready_for_compose` 仍在类上，主图未接线。切片 A 遗留，本次未删。
- `.superpowers/` 被 gitignore，本报告不进提交。
