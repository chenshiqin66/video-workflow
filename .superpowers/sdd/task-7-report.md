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
