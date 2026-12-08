# 任务 5 报告：按 shot_id 恢复镜头审，并重试 failed 镜

## 做了什么

- `POST /shot-reviews` 不再抓「任意一支待审镜头」。先看目标 `Shot` 行是不是 `awaiting_review`，运行不是终态（因此 run 被竞态写成 `running` 仍可审），再在 `result is None` 的 task 里用 UUID 字符串比对 `value.shot_id`，最后 `Command(resume={interrupt.id: payload})`。`ReviewDecision.target_id` 就是这个 `shot_id`。对不上 interrupt → 409，不写审核记录。
- `POST /shots/{shot_id}/retry` 只接受 `failed`。镜头不存在 404，非 failed 409。
- `progress` 已带每镜状态。两镜都通过后是 `shots_approved`；一镜失败并汇合后是 `partial_failed`。

## retry 为什么不是直接 Send

父图在 `partial_failed` 时停在 END。实测 `Command(goto=Send("shot_branch"))` 会把媒体链跑完并把镜头写成 `awaiting_review`，但子图在本轮 `after_tick` 之前就 `interrupt`，新 checkpoint 不会落盘，随后 shot-reviews 找不到 interrupt。

子图编译时没有自己的 checkpointer，不能在 API 里单独 `invoke` 子图再指望父线程能恢复。

选定路径：

1. 把 Run/Project 从 `PARTIAL_FAILED` 改回 `running`，镜头改回 `pending`，并写 `shot_retry_started`。必须在进图之前做：`join_shots` 看见 `PARTIAL_FAILED` / `SHOTS_APPROVED` 会直接返回，`_sync_run_status` 也会跳过终态。
2. `media_generation` 取该镜已有幂等键的最大 gen + 1。从 gen0 重入会命中已经 `FAILED` 的 Job，submit 立刻再次失败。
3. `graph.update_state(..., as_node="prepare_shot_retry")` 先落 fork，条件边 `route_shot_retry` 只 `Send` 这一镜进现有 `shot_branch`（起点仍是 `ensure_first_frame_slot`）。然后 `graph.invoke(None, fork)`。
4. 该镜重新走到 `await_shot_review`。再按 shot_id 通过后，`join_shots` 用后写覆盖先写的 `shot_results`，可以汇合成 `shots_approved`。

汇合前（兄弟镜还停在 interrupt）直接 409。这个时候父图上的 goto 会被丢掉，不能安全地再 Send。

## 测试

- `test_shot_review_resumes_by_shot_id_and_progress_shows_shots_approved`
- `test_failed_shot_retry_reenters_media_chain`
- 回归：内容/镜头关口 409、422、`test_one_shot_job_failure_joins_partial_failed`、workflow 单测与 fan-out resume 单测通过。

## 交给任务 6 的缺口

`tests/test_api_integration.py` 里 6 个旧用例仍按「只有第 1 镜、终态 `shot_approved`」断言。mock 分镜本来就是 2 镜，主图也已经 fan-out，这些失败在本任务之前就会出现，不是这次 resume 改坏的。完整 DoD 仍属于任务 6。

当时的缺口：`partial_failed` 不在活动运行里，可以再 `POST /runs`；retry 又盲取最新运行。见下一节，这条已经收掉。

## 恢复加固（后续）

上一节「整段重开」已经收掉，改成一条更简单的规则，而不是继续盲取最新运行：

- 项目状态为 `partial_failed` 时，`start_run` / `POST /runs` 返回 409：「项目处于部分失败，请先重试失败镜头，不能新开运行」。失败镜头的媒体任务和 checkpoint 都在原运行上。
- retry 绑定「幂等键含 `:shot{n}:`、且仍为 `partial_failed`」的那条运行。没有媒体任务时，才退回该项目最新的 `partial_failed` 运行。若最新运行不是这一条，409，并带上 `workflow_run_id` 与 `latest_workflow_run_id`。
- 提交把镜头改成 `pending`、运行改成 `running` 之后，若 `update_state` / `graph.invoke` 失败：镜头收回 `failed`，运行收回 `partial_failed`（`last_error` + `shot_retry_failed`），再返回 500。不再把整次运行打成 `failed`，所以还能再 retry。

设计说明 §6 已记下这三条。测试：`test_partial_failed_project_cannot_start_new_run`、`test_shot_retry_invoke_failure_restores_partial_failed`、`test_shot_retry_rejects_newer_unrelated_run`；回归 `test_failed_shot_retry_reenters_media_chain` 与整图 `failed` 后仍可新开运行。

残留：数据库状态会收回，LangGraph checkpoint 不会。`update_state` 已写下 fork 而 `invoke` 失败时，下次 retry 可能从脏 checkpoint 继续；此时 `start_run` 也被 409 挡住，没有「放弃这次 partial_failed、整项目重开」的出口。`progress` 仍展示最新运行，数据里若已有无关新运行，界面上的 run 与 retry 拒绝的 owner 不是同一条。
