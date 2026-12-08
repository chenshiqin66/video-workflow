# 任务 1 报告：`preview_video_asset_id`

**状态：** DONE_WITH_CONCERNS  
**分支：** `feat/workbench-slice-g`  
**提交：** `4bf4ade` `feat: 镜头待审预览视频编号`  
**未推送。**

## TDD

### RED

已先写入 `tests/test_preview_video.py`，再实现生产代码。

命令：

```text
.\.venv\Scripts\python.exe -m pytest tests/test_preview_video.py -q
```

结果：收集阶段 `ImportError`：

```text
cannot import name 'preview_video_asset_id_for_shot' from 'ai_video.domain.services'
```

与简报预期一致（符号未定义）。

### GREEN（首次实现后）

最小实现后第一次跑 `test_preview_video.py` + `test_shot_domain_services.py` 失败 2 条：

1. `test_shot_read_preview_defaults_none`：`ShotRead` 仍要求 `duration_seconds` / `visual_description` / `dialogue_ref` / `approved_video_asset_id`，简报构造器未给这些字段。
2. `test_preview_uses_latest_succeeded_video_when_unapproved`：`create_project` 未 `flush`，`start_run` 的 `with_for_update` 查不到项目（`ValueError: 项目不存在`）。

已在测试中补上 `session.flush()` 与构造 `ShotRead` 所需字段（datetime 改用正规 import，未用简报的 `__import__`）。未改 `ShotRead` 既有字段的必填性。

### GREEN（最终）

```text
.\.venv\Scripts\python.exe -m pytest tests/test_preview_video.py tests/test_shot_domain_services.py -q
```

结果：`21 passed in 1.33s`。本次未出现 Windows 临时目录 WinError 5。

## 实现要点

- `ShotRead.preview_video_asset_id: uuid.UUID | None = None`（计算字段，Shot 表无新列）。
- `preview_video_asset_id_for_shot`：已批准则返回 `approved_video_asset_id`；否则取该镜头最新成功 `video` 任务对应 VIDEO `Asset`。
- `serialize_shot`：`model_validate` 后再 `model_copy` 填预览字段。
- `build_progress` 的 shots 改为 `serialize_shot`。
- `read_project_shots` / `read_shot` 返回 `serialize_shot`，404 逻辑不变。

## 变更文件

- `src/ai_video/domain/schemas.py`
- `src/ai_video/domain/services.py`
- `src/ai_video/api/routes.py`
- `tests/test_preview_video.py`

## 顾虑

1. **简报测试不完整：** 必须 `flush` 才能 `start_run`；默认 `ShotRead` 构造必须补齐现有必填字段。测试与简报原文不完全一致。
2. **N+1：** 列表与进度里每个镜头各查 job + asset，镜头多时会变慢。
3. **同 job 多 asset：** 已按 `created_at desc, id desc` 排序，scalar 结果确定。
4. **无 HTTP 层测试：** 路由已改，但本任务测试只打 domain helper。

## 评审 Important 修复

未做 N+1 批加载；未改审核 / 成片语义。

### 修复内容

1. 同镜两条成功 `video` 任务：`preview_video_asset_id` 取 **最新** 任务的 VIDEO 资产（任务已 `order_by created_at desc, id desc`）。新增 `test_preview_uses_latest_of_two_succeeded_video_jobs`。
2. 按 `created_by_job_id` 取 Asset 时增加 `order_by(Asset.created_at.desc(), Asset.id.desc()).limit(1)`。新增 `test_preview_uses_latest_video_asset_for_same_job`（先失败再加排序）。
3. 无成功 video 任务时预览为 `None`：`test_preview_none_when_no_succeeded_video_job`。已批准路径断言 `serialize_shot` 与 helper 一致。

### TDD

两条成功任务用例在现有 job `order_by` 下 **立刻通过**（回归锁）。无成功任务用例因 `create_shot` 未 `flush` 导致 `serialize_shot` 校验失败，测试侧补 `flush` 后通过。同 job 两条 VIDEO 资产用例 **RED**：

```text
assert preview_video_asset_id_for_shot(...) == newer_asset.id
AssertionError: 返回了较早插入的资产 id
```

加上 Asset `order_by` 后 GREEN。

### 测试命令与输出

```text
D:\myAIrepo\fromGrokBot\mutil-agents-for-video-chatGPT-grok\.venv\Scripts\python.exe -m pytest tests/test_preview_video.py -q
```

```text
......                                                                   [100%]
6 passed in 0.85s
```

本次未出现 WinError 5 teardown。未推送。
