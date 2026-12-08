# 任务 7 报告：切片 D DoD 扫尾

## 状态

完成。主路径成功终态是 `shots_approved`。`shot_approved` 只作为单镜事件，不作为 Run/Project 终态。

## 测试

工作树内 `pytest tests -q --basetemp tests/.tmp-pytest`：125 passed，1 skipped（`@pytest.mark.media`）。

## 文档

- 切片 D spec 状态改为「已实现/待合并」，§7.2 DoD 全部勾选，并补 §7.3 验收说明。
- 计划任务 7 勾选。
- 切片 C spec 注明：D 已取代 `shot_approved` 为成功终态；下文仍是 C 当时的设计。

## 主路径核对

- `build_graph` 无 `materialize_shot_1` / `mark_shot_approved`。媒体段是 `materialize_all_shots` → `shot_branch` → `join_shots`。
- `shot_branch_done` 写事件 `shot_approved`，不改 Run 状态。
- `join_shots` 在全部镜头 approved 时 `set_run_stage(..., "shots_approved", SHOTS_APPROVED)`。

## 自审

- 领域层 `TERMINAL_RUN_STATUSES` 仍含 `shot_approved` 与 `content_approved`。主图不会写入它们，但 `set_run_stage` 若被传入仍会把运行收成终态。旧数据兼容留下了第二套终态，调用方不能再把它们当成功出口。
- 单镜事件 `shot_approved` 会早于项目终态出现。客户端若把该事件当成项目结束，会在其余镜还没汇合时提前收工。

## 终审修复（Critical + Important）

`shots_approved` 之后再 `POST /runs`，`get_or_create_shots` 按 `(project_id, shot_number)` 复用旧行且不改状态。镜头停在 `approved`，媒体链不会把它写成 `awaiting_review`，但 `await_shot_review` 仍会 interrupt。审核接口只接受 `awaiting_review`，于是 409，中断永远恢复不了。若新一轮里这支仍显示 approved 的镜头媒体失败，`fail_shot_branch` 拒绝把它标成 failed，汇合仍可能写成 `partial_failed`：retry 因「不是 failed」拒绝，`POST /runs` 也因部分失败拒绝。

修复在复用路径：`approved` / `failed` / `rejected` 重置为 `pending`，清空 `approved_video_asset_id`，并用当前分镜刷新时长、画面和台词。`pending` / `generating` / `awaiting_review` 只复用 id，同一次运行里的重复物化保持幂等。

retry：`update_state(as_node="prepare_shot_retry")` 成功后若 `invoke` 失败，数据库会回到 `partial_failed`，父图 `next` 仍是 `shot_branch`。失败处理里再 `update_state(None, as_node=END)`，清掉这条待执行任务。回退本身失败时仍先把数据库收回，错误信息带上回退失败原因。

实测：不回退时 `get_state().next == ("shot_branch",)`。当前 LangGraph 上，紧接着的第二次 `POST /shots/{id}/retry` 仍能走到 `awaiting_shot_review`（invoke 立即失败、首帧槽内失败、`_submit_media_job` 在首节点提交后失败，三种都试过）。回退不是为了补上「第二次必然 500」，而是不让已经收回的失败运行留着一支可被 `invoke(None)` 悄悄续上的分支。测试同时锁住 `next == ()` 和第二次真实重试到达 `awaiting_shot_review`。

### 测试

`pytest tests -q --basetemp tests/.tmp-pytest`：128 passed，1 skipped（`@pytest.mark.media`）。

新增：

- `test_materialize_all_shots_resets_prior_round_and_keeps_inflight`
- `test_new_run_after_shots_approved_reenters_shot_review`
- `test_shot_retry_invoke_failure_clears_checkpoint_for_second_retry`

### 未做

- 首帧槽不重置。上一轮 `ready` 的槽会留到新图绑定前；retry 若在 `ensure_first_frame_slot` 提交之后失败，槽可能停在 `generating`。
- 新分镜截断后，序号超出本次保留范围的旧镜头保持原状态，progress 仍会列出它们。
- `rejected` 也是同一次运行里驳回重做的瞬时状态。物化目前只在 fan-out 之前发生，所以现在安全；若以后在重做途中再次物化，会把这支镜头打回 pending。
- `as_node=END` 只清父图待执行任务，不删子图 namespace 里的旧 checkpoint，也不清 `retry_*` 通道。下一次 retry 会覆盖这些字段。
- `partial_failed` 仍然不能直接新开 run。要放弃这次部分失败，还是没有出口。
