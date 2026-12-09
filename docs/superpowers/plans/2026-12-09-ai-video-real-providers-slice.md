# 切片 I：真图 / 真 TTS / 可选真视频 Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** 本仓库流水线不变；千问万相出首帧、千问 TTS 出对白；`VIDEO_PROVIDER=ppio` 时派欧云出镜头视频，默认 stub 不扣费。

**Architecture:** 新适配器只接收 `prompt`/`text`/`output_path`/`first_frame_uri`。`CompositeMediaProvider` 把图、视频实现拆开。HTTP JSON 对齐千问 DashScope 与派欧云 MiniMax，不引入另一仓库的 Shot/State。

**Tech Stack:** 现有 FastAPI、httpx、pytest；不改前端。

## Global Constraints

- 规格：`docs/superpowers/specs/2026-12-09-ai-video-real-providers-slice-design.md`
- 禁止 API Key 入库；禁止 import 另一仓库
- 适配器不得使用另一仓库的 Shot/style/camera/素材库
- 默认 `IMAGE_PROVIDER`/`AUDIO_PROVIDER`/`VIDEO_PROVIDER` 为 stub
- `MEDIA_MODE=real` 只可能打开千问图，绝不打开视频
- 无 `VIDEO_VENDOR` / `_promote`
- 真视频在 `submit_video` 内阻塞轮询到文件写完
- 默认 pytest 不触网；TDD
- 工作区：git worktree `feat/real-providers-slice-i`
- pytest：`.\.venv\Scripts\python.exe -m pytest`，`--basetemp=tests/.tmp-pytest`
- 简体中文错误与文档

---

## File Structure

```text
src/ai_video/config.py
src/ai_video/media/qwen_urls.py          # 去 compatible-mode 得 root；尺寸映射
src/ai_video/media/providers/qwen_wanx.py
src/ai_video/media/providers/ppio_minimax.py
src/ai_video/media/providers/composite.py
src/ai_video/media/runtime.py
src/ai_video/audio/providers/qwen_tts.py
src/ai_video/audio/runtime.py
tests/test_qwen_urls.py
tests/test_qwen_wanx.py
tests/test_qwen_tts.py
tests/test_ppio_minimax.py
tests/test_media_runtime.py              # 组装与 stub 隔离
tests/test_audio_runtime.py
README.md
.env.example
```

节点文件不改提示词；`submit_*` 签名保持现有 Protocol。

---

### 任务 1：配置、root、尺寸映射

**Files:**
- Modify: `src/ai_video/config.py`
- Create: `src/ai_video/media/qwen_urls.py`
- Test: `tests/test_qwen_urls.py`

**Produces:**
- Settings 新字段（默认见规格表）
- `qwen_service_root(base_url: str) -> str`
- `wanx_size_parameter(size: str, ratio: str) -> str`

- [ ] **Step 1: 写失败测试**

`tests/test_qwen_urls.py`：

```python
from ai_video.media.qwen_urls import qwen_service_root, wanx_size_parameter


def test_qwen_service_root_strips_compatible_mode():
    base = "https://token-plan.cn-beijing.maas.aliyuncs.com/compatible-mode/v1"
    assert qwen_service_root(base) == (
        "https://token-plan.cn-beijing.maas.aliyuncs.com"
    )


def test_wanx_size_1_5k_16_9():
    assert wanx_size_parameter("1.5K", "16:9") == "1920*1080"
```

- [ ] **Step 2: 跑测试确认失败**

Run: `.\.venv\Scripts\python.exe -m pytest tests/test_qwen_urls.py -q --basetemp=tests/.tmp-pytest`

Expected: FAIL（模块不存在）

- [ ] **Step 3: 实现**

`qwen_urls.py`：按规格去掉 `/compatible-mode/v1`、`/compatible-mode`、`/api/v1`。尺寸矩阵至少含 1.5K 的 16:9 → `1920x1080` 再换成星号；未知组合回退 `1920*1080`。

`config.py` 增加（`extra=ignore` 已存在）：

```python
qwen_api_key: str = ""
qwen_base_url: str = "https://token-plan.cn-beijing.maas.aliyuncs.com/compatible-mode/v1"
image_provider: str = "stub"
image_model: str = "wan2.7-image"
image_size: str = "1.5K"
image_ratio: str = "16:9"
audio_provider: str = "stub"
audio_voice: str = "longanlingxin"
audio_sample_rate: int = 24000
video_provider: str = "stub"
video_base_url: str = "https://api.ppio.com"
video_model: str = "MiniMax-H3-Lite"
video_resolution: str = "480P"
video_duration: int = 4
video_ratio: str = "16:9"
```

现有 `image_api_model` 等可留着给旧字段；新代码读 `image_model`。`audio_api_model` 默认改为空，运行时若空则用 `qwen-audio-3.0-tts-plus`。为少破坏，在 Settings 里设 `audio_api_model: str = "qwen-audio-3.0-tts-plus"`。

- [ ] **Step 4: 跑测试确认通过**

Run: `.\.venv\Scripts\python.exe -m pytest tests/test_qwen_urls.py -q --basetemp=tests/.tmp-pytest`

Expected: PASS

- [ ] **Step 5: Commit**

```bash
git add src/ai_video/config.py src/ai_video/media/qwen_urls.py tests/test_qwen_urls.py
git commit -m "feat: 千问 root 与万相尺寸映射"
```

---

### 任务 2：千问生图 + Composite 组装图侧

**Files:**
- Create: `src/ai_video/media/providers/qwen_wanx.py`
- Create: `src/ai_video/media/providers/composite.py`
- Modify: `src/ai_video/media/runtime.py`
- Modify: `tests/test_media_runtime.py`
- Test: `tests/test_qwen_wanx.py`

**Produces:**
- `QwenWanxImageProvider.submit_image(*, prompt, output_path) -> str`
- `CompositeMediaProvider(image, video)`
- `get_media_provider()`：双方 stub → 仍返回 `MockMediaProvider`；图 qwen + 视频 stub → Composite

- [ ] **Step 1: 写失败测试**

`tests/test_qwen_wanx.py` 用 `httpx.MockTransport`：POST 断言 URL 以 `/api/v1/services/aigc/multimodal-generation/generation` 结尾、body `parameters.size == "1920*1080"`、`content` 仅 text；响应：

```json
{"output":{"choices":[{"message":{"content":[{"image":"https://cdn.test/a.png"}]}}]}}
```

第二次 GET 该 URL 返回 `b"PNGDATA"`。断言输出文件内容为 `PNGDATA`。

`tests/test_media_runtime.py`：

- `IMAGE_PROVIDER=qwen` 且 Key 为空 → `submit_image` 抛 `RuntimeError` 匹配 `QWEN_API_KEY` 或「未配置」
- `VIDEO_PROVIDER=stub` + 设置 `VIDEO_API_KEY=secret` → `submit_video` 仍写出 playable mp4（`ftyp`），不要求 VIDEO_API_KEY 错误
- 将 `test_real_provider_requires_key` 改为：`MEDIA_MODE=real`、空 Key、`IMAGE_PROVIDER` 不设 → 图提交报未配置 Key；视频提交成功（stub）

- [ ] **Step 2: 跑测试确认失败**

Run: `.\.venv\Scripts\python.exe -m pytest tests/test_qwen_wanx.py tests/test_media_runtime.py::test_real_provider_requires_key -q --basetemp=tests/.tmp-pytest`

Expected: FAIL

- [ ] **Step 3: 实现**

`QwenWanxImageProvider.__init__(api_key, base_url, model, size, ratio, transport=None)`。缺 key 在 `submit_image` 抛中文。`poll` 对已成功的 id 返回 `succeeded`，未知返回 `failed`。

`runtime.py` 解析：

```python
def _image_is_qwen(settings) -> bool:
    provider = (settings.image_provider or "stub").lower()
    if provider in {"qwen", "wanx", "wan", "dashscope"}:
        return True
    if provider in {"stub", "mock", ""} and settings.media_mode == "real":
        return True
    return False
```

Key：`settings.image_api_key or settings.qwen_api_key`。Base：`settings.image_api_base_url or settings.qwen_base_url`。

`CompositeMediaProvider`：`submit_image`/`submit_video`/`poll`：poll 先问图再问视频，任一方 succeeded 即可（task id 空间用 uuid，冲突可忽略）。

- [ ] **Step 4: 跑测试确认通过**

Run: `.\.venv\Scripts\python.exe -m pytest tests/test_qwen_wanx.py tests/test_media_runtime.py tests/test_qwen_urls.py -q --basetemp=tests/.tmp-pytest`

Expected: PASS。若旧 `HttpMediaProvider` 单测仍存在且未改调用，保持绿。

- [ ] **Step 5: Commit**

```bash
git add src/ai_video/media tests/test_qwen_wanx.py tests/test_media_runtime.py
git commit -m "feat: 千问万相生图适配器"
```

---

### 任务 3：千问 TTS

**Files:**
- Create: `src/ai_video/audio/providers/qwen_tts.py`
- Modify: `src/ai_video/audio/runtime.py`
- Modify: `tests/test_audio_runtime.py`
- Test: `tests/test_qwen_tts.py`

**Produces:** `QwenTtsProvider.submit_speech(*, text, output_path) -> str`

- [ ] **Step 1: 写失败测试**

MockTransport：POST 断言路径 `/api/v1/services/audio/tts/SpeechSynthesizer`，body `input.voice`、`input.text`。响应 `{"output":{"audio":{"url":"https://cdn.test/a.wav"}}}`，GET 返回 `b"WAVDATA"`。

`AUDIO_PROVIDER=qwen` 空 Key → 中文错误。`AUDIO_MODE=real` 且未设 `AUDIO_PROVIDER` → 走 qwen（可用 MockTransport 注入困难则只断言 `get_audio_provider()` 类型为 `QwenTtsProvider`）。

- [ ] **Step 2: 跑测试确认失败**

Run: `.\.venv\Scripts\python.exe -m pytest tests/test_qwen_tts.py -q --basetemp=tests/.tmp-pytest`

Expected: FAIL

- [ ] **Step 3: 实现 runtime 分流**

```python
provider = (settings.audio_provider or "stub").lower()
if provider in {"stub", "mock", ""} and settings.audio_mode == "real":
    provider = "qwen"
```

Key：`audio_api_key or qwen_api_key`。

- [ ] **Step 4: 跑测试确认通过**

Run: `.\.venv\Scripts\python.exe -m pytest tests/test_qwen_tts.py tests/test_audio_runtime.py -q --basetemp=tests/.tmp-pytest`

Expected: PASS（旧 HttpAudio 单测若依赖 `AUDIO_MODE=real` 会变成 QwenTts，必须改那些测试为显式测旧适配器或删掉旧适配器测试）

处理：`AUDIO_MODE=real` 的旧 http 测试改为直接构造 `HttpAudioProvider`，不再经 `get_audio_provider()`。

- [ ] **Step 5: Commit**

```bash
git add src/ai_video/audio tests/test_qwen_tts.py tests/test_audio_runtime.py
git commit -m "feat: 千问 TTS 适配器"
```

---

### 任务 4：派欧云视频

**Files:**
- Create: `src/ai_video/media/providers/ppio_minimax.py`
- Modify: `src/ai_video/media/runtime.py`
- Test: `tests/test_ppio_minimax.py`

**Produces:**
- `clamp_lite_duration(seconds: float | None, fallback: int = 4) -> int` 结果在 4–11
- `PpioMinimaxVideoProvider.submit_video(*, prompt, first_frame_uri, output_path)`

- [ ] **Step 1: 写失败测试**

1. `clamp_lite_duration(None)==4`；`clamp_lite_duration(1)==4`；`clamp_lite_duration(20)==11`；`clamp_lite_duration(6)==6`。  
2. MockTransport：POST `/v3/minimax/v2/video_generation` 返回 `{"task_id":"t1"}`；GET query 第一次 `{"task":{"status":"queued"}}`，第二次 `{"task":{"status":"succeeded","content":{"url":"https://cdn.test/v.mp4"}}}`；GET mp4 返回 `b"MP4DATA"`。`submit_video` 后文件为 `MP4DATA`。为加快测试，构造函数传入 `poll_interval=0`、`poll_timeout=30`。  
3. 查询 `failed` → `RuntimeError`。  
4. runtime：`VIDEO_PROVIDER=ppio` 且空 `VIDEO_API_KEY` → `submit_video` 报未配置。

- [ ] **Step 2: 跑测试确认失败**

Run: `.\.venv\Scripts\python.exe -m pytest tests/test_ppio_minimax.py -q --basetemp=tests/.tmp-pytest`

Expected: FAIL

- [ ] **Step 3: 实现**

`first_frame_uri`：若为 `file://` 或本地路径且文件存在，读字节为 data URL，`role=first_frame`，`ratio=adaptive`；否则纯 text + `video_ratio`。不要引入另一仓库的 reference 多图。

`poll`：submit 已写完文件则 succeeded。

runtime：`video_provider in {ppio, minimax}` 用 Ppio，否则 Mock 视频。

- [ ] **Step 4: 跑测试确认通过**

Run: `.\.venv\Scripts\python.exe -m pytest tests/test_ppio_minimax.py tests/test_media_runtime.py tests/test_qwen_wanx.py -q --basetemp=tests/.tmp-pytest`

Expected: PASS

- [ ] **Step 5: Commit**

```bash
git add src/ai_video/media tests/test_ppio_minimax.py
git commit -m "feat: 派欧云 MiniMax 生视频适配器"
```

---

### 任务 5：文档与全量回归

**Files:**
- Modify: `README.md`、`.env.example`
- 必要时修仍假设「MEDIA_MODE=real = 图+视频同一 Http 适配器」的测试

- [ ] **Step 1: `.env.example` 空 Key 列出规格表；注释：图/TTS 用千问；视频默认 stub；`VIDEO_PROVIDER=ppio` 扣费**

- [ ] **Step 2: README 媒体/声音节改为新开关，删除「MEDIA_MODE=real 同时要 IMAGE_* 和 VIDEO_*」的旧说法**

- [ ] **Step 3: 全量**

Run: `.\.venv\Scripts\python.exe -m pytest tests -q --basetemp=tests/.tmp-pytest`

Expected: 全部 PASS，允许既有 skip；无真网

- [ ] **Step 4: Commit**

```bash
git add README.md .env.example tests
git commit -m "docs: 千问与派欧云 Provider 开关"
```

---

## 自检

- 规格 §3 HTTP 由任务 2–4 覆盖  
- 规格 §4 环境变量任务 1+5  
- 规格「不搬另一仓库业务」：适配器参数仅 Protocol  
- stub 隔离任务 2  
- await 语义：ppio 在 submit 内轮询（任务 4）  
