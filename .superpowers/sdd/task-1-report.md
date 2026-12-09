# 任务 1 报告：配置、root、尺寸映射

**状态：** 完成  
**分支：** `feat/real-providers-slice-i`  
**提交：** `66e717b42562d2b46cc72efa8032eaa9855ccfdd`  
**说明：** `feat: 千问 root 与万相尺寸映射`  
**工作区：** `D:\myAIrepo\fromGrokBot\mutil-agents-for-video-chatGPT-grok\.worktrees\feat-real-providers-slice-i`

未改 `nodes.py`，未改其他 Provider，未 import 另一视频项目。未合入 `master`（本任务只是切片 I 的第一步）。

## 产物

- `tests/test_qwen_urls.py`：计划中的两个用例，原文未改。
- `src/ai_video/media/qwen_urls.py`
  - `qwen_service_root`：循环去掉末尾 `/compatible-mode/v1`、`/compatible-mode`、`/api/v1`。
  - `wanx_size_parameter`：`1.5K` + `16:9` 先映射为 `1920x1080`，再换成 `1920*1080`；未知组合回退同一值。
- `src/ai_video/config.py`：新增计划中的 Settings 字段；`audio_api_model` 默认改为 `qwen-audio-3.0-tts-plus`。旧的 `image_api_*` / `video_api_*` 仍在。

## TDD RED

先只提交测试文件，再跑：

```
$env:PYTHONPATH = "...\feat-real-providers-slice-i\src"
.\.venv\Scripts\python.exe -m pytest tests/test_qwen_urls.py -q --basetemp=tests/.tmp-pytest
```

结果（退出码 2）：

```
ERROR tests/test_qwen_urls.py
E   ModuleNotFoundError: No module named 'ai_video.media.qwen_urls'
1 error in 0.27s
```

失败原因是模块不存在，与计划预期一致，不是断言写错。

## TDD GREEN

补上 `qwen_urls.py` 与 `config.py` 后再跑同一命令。

结果（退出码 0）：

```
..                                                                       [100%]
2 passed in 0.08s
```

提交前工作区干净（`git status --short` 无输出）。

## 计划外抽查（未写入测试）

用解释器确认过：

- `https://h/compatible-mode` → `https://h`
- `https://h/api/v1` 与带末尾斜杠 → `https://h`
- `wanx_size_parameter("2K", "1:1")` → `1920*1080`
- `Settings(_env_file=None)` 的新字段默认值与规格表一致

## 顾虑

1. **尺寸矩阵只有默认一格。** 规格写的是「至少含 1.5K/16:9」。其它档位和比例会静默回退 `1920*1080`，不会报错。若后续配置改成 `1K` 或 `9:16`，请求仍是横屏 1080p。
2. **去掉 `/compatible-mode` 与 `/api/v1` 没有进 pytest。** 计划里的测试文件只覆盖 `/compatible-mode/v1`。这两条后缀目前只靠上面的手工断言。
3. **Settings 新字段没有测试。** `tests/test_qwen_urls.py` 不导入 `config.py`。默认值写错时，本任务的测试仍然全绿。
4. **`audio_api_model` 默认从空字符串改成千问 TTS 模型名。** 这是计划为了少破坏而要求的。旧的 `HttpAudioProvider` 在 `AUDIO_MODE=real` 且未显式设模型时，现在会把 `qwen-audio-3.0-tts-plus` 发给旧的 HTTP 适配器，而千问 TTS 适配器要到后面的任务才接上。
5. **大小写不归一。** `1.5k` 或 `16：9` 会走回退，不会映射到别的分辨率，但也不会报错。

## 评审修复：`AUDIO_MODEL` 绑到 `audio_model`

上文顾虑 4 已修。规格 §4 的 `AUDIO_MODEL` 默认 `qwen-audio-3.0-tts-plus` 原来写在 `audio_api_model` 上；`extra=ignore` 会丢掉环境变量 `AUDIO_MODEL`。旧 `HttpAudioProvider` 仍读 `audio_api_model`，因此模型名已改回空字符串，千问 TTS 名只放在新字段 `audio_model`。未改尺寸矩阵，未开始任务 2。`.env.example` 仍只有 `AUDIO_API_MODEL`，没有 `AUDIO_MODEL`；不设环境变量时默认值仍生效。

### TDD RED

只改 `tests/test_audio_enums_config.py` 后：

```
$env:PYTHONPATH = "D:\myAIrepo\fromGrokBot\mutil-agents-for-video-chatGPT-grok\.worktrees\feat-real-providers-slice-i\src"
D:\myAIrepo\fromGrokBot\mutil-agents-for-video-chatGPT-grok\.venv\Scripts\python.exe -m pytest tests/test_qwen_urls.py tests/test_audio_enums_config.py -q --basetemp=tests/.tmp-pytest
```

结果（退出码 1）：

```
....FF.                                                                  [100%]
FAILED tests/test_audio_enums_config.py::test_audio_settings_defaults
FAILED tests/test_audio_enums_config.py::test_audio_model_binds_audio_model_env
AttributeError: 'Settings' object has no attribute 'audio_model'
2 failed, 5 passed in 0.29s
```

补上 `audio_model`、尚未把 `audio_api_model` 改回空字符串时，环境变量用例已通过，默认值用例仍失败：

```
AssertionError: assert 'qwen-audio-3.0-tts-plus' == ''
1 failed, 1 passed in 0.23s
```

### TDD GREEN

`audio_api_model` 恢复为 `""` 后，同一条覆盖命令（退出码 0）：

```
.......                                                                  [100%]
7 passed in 0.08s
```

覆盖用例：`Settings(_env_file=None)` 断言 `audio_model == "qwen-audio-3.0-tts-plus"` 且 `audio_api_model == ""`；`monkeypatch.setenv("AUDIO_MODEL")` + `get_settings.cache_clear()` 断言读到该环境变量。
