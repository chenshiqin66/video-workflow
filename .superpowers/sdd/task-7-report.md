# Task 7 报告：集成测试与 README 对齐 shot_approved

## Status

DONE

## Commit

`feat: 对齐集成测试与 README 至 shot_approved 闭环`

## 做了什么

- 集成测试主路径改到终态 `shot_approved`。Happy path 断言 Shot、first_frame Slot `ready`、image 与 video Asset、对应 Job，以及内容审和镜头审两条 `ReviewDecision`。
- `content_approved` 只作为事件出现一次。项目 / Run 成功状态是 `shot_approved`。
- 镜头审 `redo_from=video` 重跑后保留原首帧，视频键变为 `gen1`，再批准。`redo_from=first_frame` 重跑图和视频，槽位换成新图，再批准。
- 镜头审关口用新的 `create_app()` / `TestClient` 恢复并批准，Job 键不增加。
- 首次提交的幂等：image/video 各一条，键为 `{run_id}:shot1:{kind}:gen0`，`*_job_submitted` 各一次，没有 `*_job_reused`。
- 内容链驳回重做、重复 run 409、错关口 409、镜头审 422 仍在。
- 误导性用例名已换掉：`test_happy_path_approves_content_chain_without_generation_job` → `test_happy_path_reaches_shot_approved`；内容审重启用例改为 `test_restart_resumes_content_review_with_new_app`。
- `@pytest.mark.media` 的真媒体用例在 `MEDIA_MODE` 不是 `real` 时跳过。`pyproject.toml` 登记了该 marker。
- README 写明终态 `shot_approved`、`MEDIA_MODE`、`/reviews` 与 `/shot-reviews` 分流，以及 `content_approved` 是事件而不是成功终态。
- `.env.example` 已含 `MEDIA_MODE` 与 `IMAGE_*` / `VIDEO_*`，本次未改。
- `tests/test_workflow_unit.py` 的主路径终态已是 `shot_approved`，本次未改。

## 测试

`pytest tests -q --basetemp tests/.tmp-pytest`：94 passed，1 skipped（真媒体）。

裸 `pytest tests -q` 的用例同样全部通过，但会话结束清理 `pytest-current` 时遇到 Windows `WinError 5` 拒绝访问，进程退出码为 1。这是临时目录权限，不是断言失败。

## 自审

- 集成测试里的幂等是「跑完一次只有一条 job、一个 submitted 事件」。节点被第二次直接调用时不插新行，仍由单元测试 `test_image_job_idempotent_on_replay` 覆盖。API 没有重放 submit 的入口。
- 镜头审重启是新的 app 实例读同一 Postgres checkpoint，不是杀掉操作系统进程后再拉起。
- 真媒体 skip 看的是进程环境变量 `MEDIA_MODE`，不看 `.env`。只改 `.env` 再跑 `-m media` 仍会跳过。应用本身的 Settings 会读 `.env`。
- 等待镜头审时，镜头读模型仍没有当前视频素材 id。通过之后才有 `approved_video_asset_id`。审视频得从 Job 或事件反查。
- `WorkflowNodes.mark_content_approved` 还在类上，对应单元测试仍会把 Run 写成 `content_approved`。主图没有这条边。
