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

另外：`partial_failed` 不在活动运行里，用户可以再 `POST /runs` 开一条新运行。retry 认的是该项目最新一条运行；新运行一旦出现，旧的失败镜会 409。重试和「整段重开」现在是两条会互相挡住的路。
