# 任务 2 报告：千问生图 + Composite 组装图侧

**状态：** 完成  
**分支：** `feat/real-providers-slice-i`  
**提交：** `3b65dc06f840693943e0ebb5a5647f3f5bf84a80`  
**说明：** `feat: 千问万相生图适配器`  
**工作区：** `D:\myAIrepo\fromGrokBot\mutil-agents-for-video-chatGPT-grok\.worktrees\feat-real-providers-slice-i`

未改 `nodes.py`，未实现 TTS / 派欧云，未改 `audio_api_model`，未 import 另一视频项目。未合入 `master`（切片 I 尚未做完）。

## 产物

- `src/ai_video/media/providers/qwen_wanx.py`  
  `QwenWanxImageProvider(api_key, base_url, model, size, ratio, transport=None)`。  
  `submit_image(*, prompt, output_path)`：缺 key 抛 `QWEN_API_KEY 未配置，无法调用千问生图`。  
  POST `{qwen_service_root}/api/v1/services/aigc/multimodal-generation/generation`，Bearer，body 为 `model` + `input.messages[].content[{text}]` + `parameters.size/n/watermark`。尺寸走 `wanx_size_parameter`。响应取 `output.choices[0].message.content[].image` 再 GET 写入文件。超时默认 300 秒。成功 id 的 `poll` 为 `succeeded`，未知 id 为 `failed`。
- `src/ai_video/media/providers/composite.py`  
  `submit_image` / `submit_video` 分发。`poll` 先问图，图不是 `succeeded` 再问视频；任一侧 `succeeded` 即成功，否则有 `running` 则 `running`，否则 `failed`。
- `src/ai_video/media/runtime.py`  
  图 provider 属于 `qwen`/`wanx`/`wan`/`dashscope`，或属于 `stub`/`mock`/空且 `MEDIA_MODE=real`，则图为千问、视频仍为 `MockMediaProvider`，返回 `CompositeMediaProvider`。  
  其余情况（双方 stub，且 `MEDIA_MODE` 不是 real）仍返回 `MockMediaProvider`。  
  Key：`image_api_key` 去空白后非空则用它，否则 `qwen_api_key`。Base：`image_api_base_url` 同理，否则 `qwen_base_url`。模型、尺寸、比例只用 `image_model` / `image_size` / `image_ratio`。  
  `VIDEO_PROVIDER=stub` 不读 `VIDEO_API_KEY`，视频仍复制可播 mp4（含 `ftyp`）。
- 测试：`tests/test_qwen_wanx.py`；`tests/test_media_runtime.py` 增加缺 key、stub 视频忽略 key，并改写 `test_real_provider_requires_key`。

`HttpMediaProvider` 仍保留，单测直接构造，不再从 `get_media_provider()` 返回。

## TDD RED

先写测试，再跑：

```
$env:PYTHONPATH = "...\feat-real-providers-slice-i\src"
.\.venv\Scripts\python.exe -m pytest tests/test_qwen_wanx.py tests/test_media_runtime.py::test_real_provider_requires_key -q --basetemp=tests/.tmp-pytest
```

4 failed：

- 三个新用例 `ModuleNotFoundError`（`qwen_wanx` / `composite` 不存在）。
- `test_real_provider_requires_key` 的图提交被旧 `HttpMediaProvider` 的「IMAGE_API_KEY 未配置」放过（文案里含「未配置」），视频提交仍因 `VIDEO_API_KEY` 失败。失败原因符合「视频还没改成 stub」，不是断言写错。

## TDD GREEN

```
.\.venv\Scripts\python.exe -m pytest tests/test_qwen_wanx.py tests/test_media_runtime.py tests/test_qwen_urls.py -q --basetemp=tests/.tmp-pytest
```

19 passed。含旧 `HttpMediaProvider` 用例与 `test_qwen_urls.py`。

## 顾虑

1. **`MEDIA_MODE=real` 无法再表示「图也走本地」。** Settings 里 `image_provider` 默认就是 `stub`，环境变量不设和显式写成 stub 在运行时是同一个值。按任务简报，这时图会走千问。规格表又写 stub/mock 入库 PNG，只有「未设 IMAGE_PROVIDER」才在 real 下打开千问。这两句在当前默认值下做不到同时成立。显式 `IMAGE_PROVIDER=mock` 且 `MEDIA_MODE=real` 同样会打千问，不会写本地 PNG。若要两者兼得，默认值必须改成「未设置」哨兵，而不是 `stub`。
2. **Composite 配上 Mock 视频后，未知 task id 的 poll 是 succeeded。** Mock 的 `poll` 忽略 id，恒成功。图侧未知 id 先返回 `failed`，视频侧接着返回 `succeeded`，组合结果就是成功。本仓库只轮询自己提交过的 id 时，图 id 会先在千问侧命中 `succeeded`，视频 id 会落到 Mock，行为可用。拿一个没提交过的 id 去问，不会得到 `failed`。任务 4 若把视频换成会区分 id 的派欧云，这个问题会消失；在那之前不要用 poll 判断「这个 id 是否存在」。
3. **`VIDEO_PROVIDER=ppio` 现在仍是本地 mp4。** 本任务按计划不接派欧云。有人提前把视频 provider 改成 ppio 并带上 key，不会扣费，也不会报未接入，成片是占位视频。
4. **未识别的 `IMAGE_PROVIDER` 会静默落到 Mock。** 规格 §3.4 写未识别 provider 应报未接入。任务简报的分流只识别千问系和 stub/real，没有这条错误。例如 `IMAGE_PROVIDER=openai` 会写出本地 PNG。
5. **下载图片的 GET 不带 Bearer。** 规格只要求创建请求鉴权，响应里的 URL 按公开或带签名链接来下。若万相把图放在需要同一把 key 的地址上，mock 测试仍绿，真网会 401。
6. **万相没有 5xx 重试。** 旧 `HttpMediaProvider` 会重试两次。千问这条路径一次失败就抛。规格没有要求重试。
7. **尺寸仍然只有 1.5K+16:9。** 其它组合继续被 `wanx_size_parameter` 收成 `1920*1080`，本任务没有扩大矩阵。
8. **`tests/.tmp-pytest/` 未被 gitignore，提交后仍是未跟踪目录。** 本次提交没有把它加进去。

## 审查修复（Critical / Important）

**状态：** 已修，待提交 `fix: 图 Provider 未接入与 poll 归属`  
规格优先于计划简报里「stub/mock/空 + MEDIA_MODE=real 都走千问」和「poll 任一侧 succeeded 即可」。

### 行为

1. `IMAGE_PROVIDER` 不在 `qwen`/`wanx`/`wan`/`dashscope`/`stub`/`mock`/未设置 时，`get_media_provider()` 抛 `RuntimeError`，文案含「未接入」。`openai` 不会再写 mock PNG。
2. `CompositeMediaProvider` 在 submit 时记下 id 属于图还是视频。`poll` 只问这一侧。未登记的 id 返回 `failed`，不再和 `MockMediaProvider.poll`（恒 `succeeded`）做或。
3. `Settings.image_provider` 默认改为 `None`（未设置）。只有未设置或空白，且 `MEDIA_MODE=real`，才打开千问图。显式 `stub`/`mock` 即使 `MEDIA_MODE=real` 也走本地 PNG，不需要千问 Key。
4. `VIDEO_PROVIDER=ppio`/`minimax` 仍是占位本地 mp4（任务 4）。其它未知视频 provider（如 `openai`）抛「未接入」。`stub` 图因此也不会被静默换成别的实现。

### TDD

RED：上述新用例先失败（未识别不抛、未知 poll 为 succeeded、显式 stub/mock + real 打到千问缺 Key、未知视频不抛）。`IMAGE_PROVIDER=` 空串 + `MEDIA_MODE=real` 在修之前已经走千问，该用例当时就是绿的。

GREEN：

```
$env:PYTHONPATH = "D:\myAIrepo\fromGrokBot\mutil-agents-for-video-chatGPT-grok\.worktrees\feat-real-providers-slice-i\src"
D:\myAIrepo\fromGrokBot\mutil-agents-for-video-chatGPT-grok\.venv\Scripts\python.exe -m pytest tests/test_media_runtime.py tests/test_qwen_wanx.py -q --basetemp=tests/.tmp-pytest
```

25 passed。

### 修完仍在的问题

1. 归属表在进程内存里。服务重启后，同一个 `WorkflowNodes` 缓存没了，已提交的视频 id 再 `poll` 会是 `failed`，镜头会被判失败。修之前 Mock 恒成功把这件事盖住了。任务 id 前缀能跨进程认出视频侧（Mock 不看 id），但千问成功集合仍在内存里，图任务重启后一样会 `failed`。更稳的是让 `poll` 能对照已经写好的文件，而不是只记 set。
2. 已经写进 `.env` 的 `IMAGE_PROVIDER=stub` 会被当成显式选择。以前 `MEDIA_MODE=real` 仍会打千问；现在不会。若 stub 被当成「没填」，真图会悄悄停掉。
3. `VIDEO_PROVIDER=ppio` 仍写出可播占位 mp4，不报未接入，也不看 `VIDEO_API_KEY`。任务 4 之前这是静默假成功。
4. 未知 `VIDEO_PROVIDER` 会让整个 `get_media_provider()` 失败，图也无法提交。
5. 上文顾虑 5–8（下载不带 Bearer、无 5xx 重试、尺寸矩阵、pytest 临时目录）没有动。
