# 任务 5 报告：文档、全量回归、单镜时长

**状态：** 完成  
**分支：** `feat/real-providers-slice-i`  
**工作区：** `D:\myAIrepo\fromGrokBot\mutil-agents-for-video-chatGPT-grok\.worktrees\feat-real-providers-slice-i`

**提交：**

- `7f1a4d4f690ed1d69d04236dd2821c91bc89fab1` `feat: 单镜时长传入派欧云视频`
- 文档与真媒体跳过条件：`docs: 千问与派欧云 Provider 开关`（与本报告同一提交）

未合入 `master`，未推送。工作区里原有的 `task-3-report.md`、`task-4-report.md` 改动没有纳入这次提交。本文件覆盖同路径上更早的「按 shot_id 恢复镜头审」报告；旧正文仍在该提交之前的历史里。

## 文档

- `README.md` 媒体、声音两节改为 `IMAGE_PROVIDER` / `AUDIO_PROVIDER` / `VIDEO_PROVIDER` 与 `QWEN_*`。写明 `VIDEO_PROVIDER=ppio` 扣费；`MEDIA_MODE=real` 且未设 `IMAGE_PROVIDER` 只打开千问生图，不打开视频；`AUDIO_MODE=real` 且未设 `AUDIO_PROVIDER` 当作 qwen。
- `.env.example` 按规格 §4 表列出变量，Key 为空，注释中文。`IMAGE_API_KEY` / `AUDIO_API_KEY` 只作为非空时的覆盖项。没有提交真实密钥。旧的 `IMAGE_API_BASE_URL`、`VIDEO_API_BASE_URL`、`AUDIO_API_BASE_URL` 不再出现在示例里，避免再被当成千问或派欧云的根地址。
- `pyproject.toml` 的 `media` 标记说明同步改掉「`MEDIA_MODE=real` 且配置 `IMAGE_*` / `VIDEO_*`」。

## 时长缺口（任务 4 顾虑 1）

`submit_video` 增加可选参数 `duration_seconds: float | None = None`：

- `MediaProvider`、`MockMediaProvider`（忽略）、`CompositeMediaProvider`（转发给视频侧）、`HttpMediaProvider`（忽略，旧适配器不进 body）、`PpioMinimaxVideoProvider`
- 派欧云 body：`clamp_lite_duration(duration_seconds if duration_seconds is not None else self._duration)`。`self._duration` 来自 `VIDEO_DURATION`。
- `nodes._submit_media_job` 在已加载的 Shot 上取出 `duration_seconds`，只在视频提交时传入。

单测 `test_submit_video_duration_seconds_overrides_settings`：构造时 `duration=4`，调用 `duration_seconds=6`，POST body 的 `duration` 为 6。先红（`unexpected keyword argument`），实现后绿。

## 测试

```
$env:PYTHONPATH = "...\feat-real-providers-slice-i\src"
..\..\.venv\Scripts\python.exe -m pytest tests -q --basetemp=tests/.tmp-pytest
```

```
255 passed, 5 skipped in 57.92s
```

5 个 skip 是既有真网 / 本机 FFmpeg 门闩，没有打真网。`tests/test_api_integration.py::test_real_media_reaches_shots_approved` 不再把 `MEDIA_MODE=real` 理解成图和视频共用旧 HTTP 适配器，也不再要求 `IMAGE_API_BASE_URL` / `VIDEO_API_BASE_URL`。默认仍跳过；要跑必须同时打开千问图和 `VIDEO_PROVIDER=ppio`。

## 顾虑

1. **钳制后的秒数和成片时间轴不是同一个数。** 3 秒镜头会向派欧云要 4 秒，12 秒以上会收成 11 秒。合成仍按镜头行的 `duration_seconds` 裁。生成文件长度和静音/拼接长度会对不齐。这次只把秒数送进 POST，没有把钳制结果写回 Shot。
2. **`int()` 直接截断，不四舍五入。** 6.9 秒变成 6。规格写的是该镜时长再钳到 4–11，没写取整规则。
3. **规格 §1 / §5 的适配器签名仍没写 `duration_seconds`。** §3.3 要求用该镜时长。本次按任务说明改了 Protocol。规格开头「适配器只收 prompt / text / output_path / first_frame」已经过时。
4. **任务 4 的 4–11 与 MiniMax 文档 4–15 仍然冲突。** 单镜时长真的传进去之后，这条钳制会改每一镜的成片，而不只是改一个全局 `VIDEO_DURATION`。
5. **`submit_video` 在派欧云路径上会占着媒体并发槽直到轮询结束**，最长约 15 分钟。时长透传不改变这一点。
6. **真 TTS 集成测试仍按旧 `AUDIO_API_KEY` + `AUDIO_API_BASE_URL` 跳过，通过时仍直接构造 `HttpAudioProvider`。** 它默认 skip，所以全量是绿的，但不能证明 `AUDIO_MODE=real` 走千问。
