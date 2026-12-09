# 任务 4 报告：派欧云视频

**状态：** 完成  
**分支：** `feat/real-providers-slice-i`  
**说明：** `feat: 派欧云 MiniMax 生视频适配器`  
**工作区：** `D:\myAIrepo\fromGrokBot\mutil-agents-for-video-chatGPT-grok\.worktrees\feat-real-providers-slice-i`

未改 `nodes.py`，未改 `MediaProvider` 协议，未 import 另一视频项目。未合入 `master`（切片还有任务 5）。

## 产物

- `src/ai_video/media/providers/ppio_minimax.py`  
  `clamp_lite_duration(seconds, fallback=4)` 结果在 4–11。  
  `PpioMinimaxVideoProvider.submit_video(*, prompt, first_frame_uri, output_path)`。  
  缺 key 抛 `VIDEO_API_KEY 未配置，无法调用派欧云视频`。  
  Root：`VIDEO_BASE_URL` 去掉末尾 `/v1`。  
  POST `{root}/v3/minimax/v2/video_generation`，Bearer。  
  body：`model`、`content`、`resolution`、`duration`、`ratio`。  
  有可读首帧时 `content` 追加 `type=image_url`、`image_url.url` 为 data URL、`role=first_frame`，`ratio=adaptive`。否则只有 text，`ratio` 用配置的 `VIDEO_RATIO`。  
  GET `{root}/v3/minimax/v2/query/video_generation/{task_id}`。`queued`/`running` 继续；`succeeded` 取 `task.content.url` 下载；`failed`/`cancelled` 抛 `RuntimeError`。  
  默认间隔 10 秒，总超时 900 秒。测试传入 `poll_interval=0`。  
  文件写完后该 task id 的 `poll` 为 `succeeded`，未知 id 为 `failed`。
- `src/ai_video/media/runtime.py`  
  `ppio`/`minimax` 用 `PpioMinimaxVideoProvider`，视频仍是 stub/mock 时用 `MockMediaProvider`。  
  只有两侧都是占位才直接返回 Mock；任一侧为真供应商则 `CompositeMediaProvider`。  
  未识别的 `VIDEO_PROVIDER` 仍抛 `未接入`。  
  视频时长用 `settings.video_duration`，根地址只用 `video_base_url`，不用 `video_api_base_url`。  
  千问生图根地址改为只用 `qwen_base_url`，不再用 `image_api_base_url`（与 TTS 同一类错误）。Key 仍是 `image_api_key` 非空优先，否则 `qwen_api_key`。

`HttpMediaProvider` 仍保留，工厂不再用它处理 qwen/ppio。

## TDD RED

```
$env:PYTHONPATH = "...\feat-real-providers-slice-i\src"
..\..\.venv\Scripts\python.exe -m pytest tests/test_ppio_minimax.py -q --basetemp=tests/.tmp-pytest
```

8 failed：缺模块；`VIDEO_PROVIDER=ppio|minimax` 且空 key 仍写出占位视频；工厂仍返回 Mock。

千问图 URL 回归（修之前）：

POST 实际打到 `https://img.test/generate/api/v1/services/aigc/multimodal-generation/generation`，期望是 `qwen_service_root(QWEN_BASE_URL)` 下的同一路径。

## TDD GREEN

```
..\..\.venv\Scripts\python.exe -m pytest tests/test_ppio_minimax.py tests/test_media_runtime.py tests/test_qwen_wanx.py -q --basetemp=tests/.tmp-pytest
```

34 passed。

## 和规格的差别

规格 §3.3 写时长用该镜 `duration_seconds`。节点 `submit_video` 只传 `prompt` 和 `first_frame_uri`。本任务按简报不改 `nodes.py`、不改 Protocol，适配器只用 `settings.video_duration`（默认 4）再钳到 4–11。所有镜头共用这一个秒数。

## 顾虑

1. **单镜时长没有进适配器。** 分镜若写了 6 秒和 10 秒，派欧云仍按 `VIDEO_DURATION` 生成。要对齐规格，下一步得在 `submit_video_job` 把 `shot.duration_seconds` 传进去。那就要改节点，并给 `submit_video` 增加可选参数；Protocol 可以不声明该参数，但调用点必须改。
2. **钳制上限和现行 MiniMax 文档不一致。** 规格与简报要求 Lite 为 4–11 秒。MiniMax 视频 V2 文档写 `MiniMax-H3-Lite` 的 duration 是 4–15。按本任务实现，12–15 秒会被收成 11。若供应商已放宽，这条钳制会缩短成片；若派欧云网关仍只收 4–11，放宽会直接 400。需要按实际套餐确认，不要两边各信一份。
3. **首帧用 data URL。** 官方说明建议大图走公网 URL，并写总请求体约 64MB、尽量别用 Base64。本仓库首帧是本地文件，规格要求 data URL。大 PNG 可能被拒或拖慢节点。并发闸门在 `submit_video` 整个轮询期间占着，最坏约 15 分钟。
4. **绝对路径只要文件存在就会读，不限于 `STORAGE_ROOT`。** `resolve_asset_file_path` 会拒绝根目录外的文件。简报同时又要求 `file://` 或本地路径存在即用，单测的临时文件也不在 storage 根下，所以存在的本地文件会直接读。`storage_uri` 若被写成根外绝对路径，字节会进派欧云。
5. **成功集合在进程内存里。** 重启后再 `poll` 已完成的 task id 会得到 `failed`，镜头会被判失败，文件可能已经写好。和万相、TTS 相同。
6. **HTTP 错误正文没有单独截断。** `raise_for_status()` 的原文会经节点写进 `GenerationJob.error_message`。`failed`/`cancelled` 的自有消息很短。
7. **`IMAGE_API_BASE_URL` 不再影响千问生图。** 它仍是旧适配器的完整 POST 地址。要换千问域名，改 `QWEN_BASE_URL`。`VIDEO_API_BASE_URL` 同样不影响派欧云，真视频根是 `VIDEO_BASE_URL`。
8. **没有 5xx 重试。** 和万相、TTS 一致。旧 `HttpMediaProvider` 的两次重试不适用于这条链路。
