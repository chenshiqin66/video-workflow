# Task 3 报告：对白解析、speech 幂等键、物化重置、progress 汇总

## 状态

DONE

领域层接入按镜对白解析、独立 `speech_job_idempotency_key`、终态镜头物化时声音重置，以及 `build_progress.audio_status = summarize_audio_status(shots)`。未实现 Provider、graph audio_branch、API audio-retry。未把 `media_job_idempotency_key` 的 kind 扩成 `audio`。

## 提交

`feat: 按镜对白解析、speech 幂等键与物化重置声音`

未推送。未纳入：`.superpowers/sdd/task-1-report.md`、`task-2-report.md`、`tests/.tmp-pytest/`。

## TDD

| 阶段 | 结果 |
|------|------|
| RED | 先写 `tests/test_audio_dialogue.py` 与 `test_shot_domain_services.py` 新增用例。collect 失败：`ImportError: cannot import name 'mark_shot_audio'`（功能缺失）。 |
| GREEN | 实现后 `pytest tests/test_audio_dialogue.py tests/test_shot_domain_services.py -v` → **23 passed**（含原有 `media_job_idempotency_key(..., "audio")` 仍 ValueError）。 |

## 实现对照

- `speech_job_idempotency_key(run, shot_n, gen)` → `{run}:shot{n}:speech:gen{gen}`
- `resolve_shot_dialogue_text`：只吃 JSON；`dialogue_ref` 匹配 `segments[].dialogue_ref` 或 `id`，否则按 `shot_number`；`text`/`content` 去空白，空 → `None`
- `summarize_audio_status`：无镜 pending；任一 failed → `partial_failed`；任一 generating → `generating`；任一 pending → `pending`；全部 ready/skipped → `ready`
- `mark_shot_audio`：写 `audio_status`，可选 `audio_asset_id`
- `_refresh_prior_round_shot`：终态镜回到 pending 时 `audio_status=PENDING`、`audio_asset_id=None`
- `build_progress` 使用汇总值，不再恒为默认 `"pending"`

## Concerns

1. 对白 Artifact 的 `get_artifact` / `SUPERSEDED` 过滤留给节点侧；本任务解析函数不读库。
2. `speech_job_idempotency_key` 未校验 `shot_number < 1`（media key 会校验）；后续 graph 提交前应与 media 对齐。
3. `mark_shot_audio(..., audio_asset_id=None)` 不会清空已有 asset，与 `mark_shot_status` 同模式；清空只发生在物化重置。
4. 节点尚未调用 `resolve_shot_dialogue_text`，空文本标 skipped 要等 audio 分支。
