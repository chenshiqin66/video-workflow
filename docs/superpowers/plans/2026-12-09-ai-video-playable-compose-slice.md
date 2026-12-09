# 切片 H：可播放成片 Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** mock 镜视频、语音、成片均为浏览器可播的合法容器；FFmpeg 拼接在合法输入上成功；skipped/缺时长用 1 秒下限。

**Architecture:** 单模块 `playable.py` 负责复制入库的 png/mp4/wav。mock Provider 与 `MockComposer` 只调用复制。`FfmpegComposer._duration_seconds` 把非正时长抬到 1.0。`@pytest.mark.compose` 以本机是否有 FFmpeg 为 skip 条件。

**Tech Stack:** 现有 FastAPI + pytest；入库短 mp4（FFmpeg 生成一次）；不改前端。

## Global Constraints

- 规格：`docs/superpowers/specs/2026-12-09-ai-video-playable-compose-slice-design.md`
- 默认 pytest 不调用 FFmpeg；`COMPOSE_MODE` 默认仍为 mock
- mock 成片复制单段 fixture，不拼接
- 时长缺失 / 非数字 / `<=0` → `1.0`
- compose 标记禁止因非法输入 skip
- 不改 `shot-reviews` / `audio-retry` / `compose_if_ready` 门槛
- 不改工作台交互
- TDD；pytest：`.\.venv\Scripts\python.exe -m pytest`
- Windows 可用 `--basetemp=tests/.tmp-pytest`
- 工作区：git worktree `feat/playable-compose-slice-h`
- 界面/文档简体中文；标识符英文

---

## File Structure

```text
src/ai_video/media/playable.py
src/ai_video/media/playable_assets/frame.png
src/ai_video/media/playable_assets/clip.mp4
src/ai_video/media/playable_assets/voice.wav
src/ai_video/media/providers/mock.py
src/ai_video/audio/providers/mock.py
src/ai_video/compose/mock.py
src/ai_video/compose/ffmpeg.py
src/ai_video/workflow/nodes.py          # await_media_completion 文本占位
tests/test_playable_media.py
tests/test_media_runtime.py
tests/test_audio_runtime.py
tests/test_compose_runtime.py
tests/test_api_integration.py
README.md
.env.example
```

---

### 任务 1：playable 复制与 mock 媒体/语音

**Files:**
- Create: `src/ai_video/media/playable.py`
- Create: `src/ai_video/media/playable_assets/frame.png`
- Create: `src/ai_video/media/playable_assets/clip.mp4`
- Create: `src/ai_video/media/playable_assets/voice.wav`
- Modify: `src/ai_video/media/providers/mock.py`
- Modify: `src/ai_video/audio/providers/mock.py`
- Modify: `src/ai_video/workflow/nodes.py`（`await_media_completion` 写文本处）
- Test: `tests/test_playable_media.py`
- Modify: `tests/test_media_runtime.py`、`tests/test_audio_runtime.py`

**Produces:**
- `copy_playable_image(dest: Path) -> None`
- `copy_playable_video(dest: Path) -> None`
- `copy_playable_audio(dest: Path) -> None`

- [ ] **Step 1: 写失败测试**

`tests/test_playable_media.py`：

```python
from pathlib import Path

from ai_video.media.playable import (
    copy_playable_audio,
    copy_playable_image,
    copy_playable_video,
)


def test_copy_playable_image_is_png(tmp_path):
    dest = tmp_path / "nested" / "a.png"
    copy_playable_image(dest)
    data = dest.read_bytes()
    assert data[:8] == b"\x89PNG\r\n\x1a\n"


def test_copy_playable_video_has_ftyp(tmp_path):
    dest = tmp_path / "a.mp4"
    copy_playable_video(dest)
    assert b"ftyp" in dest.read_bytes()[:64]


def test_copy_playable_audio_is_wav(tmp_path):
    dest = tmp_path / "a.wav"
    copy_playable_audio(dest)
    data = dest.read_bytes()
    assert data[:4] == b"RIFF"
    assert data[8:12] == b"WAVE"
```

在 `tests/test_media_runtime.py` 的 `test_mock_provider_writes_image` 增加：

```python
    assert out.read_bytes()[:8] == b"\x89PNG\r\n\x1a\n"
```

在 `test_mock_provider_writes_video_and_poll_always_succeeds` 增加：

```python
    assert b"ftyp" in out.read_bytes()[:64]
```

- [ ] **Step 2: 跑测试确认失败**

Run: `.\.venv\Scripts\python.exe -m pytest tests/test_playable_media.py -q --basetemp=tests/.tmp-pytest`

Expected: FAIL（模块不存在）

- [ ] **Step 3: 生成资源并实现复制**

PNG：标准 1×1。WAV：沿用现 `_minimal_silence_wav()` 字节写入 `voice.wav`。MP4：本机 FFmpeg 生成 `clip.mp4`（规格 §2.1 命令）；没有 FFmpeg 则 BLOCKED，不得提交无 `ftyp` 的假文件。

`src/ai_video/media/playable.py`：

```python
from pathlib import Path
import shutil

_ASSETS = Path(__file__).resolve().parent / "playable_assets"


def _copy(name: str, dest: Path) -> None:
    dest.parent.mkdir(parents=True, exist_ok=True)
    shutil.copyfile(_ASSETS / name, dest)


def copy_playable_image(dest: Path) -> None:
    _copy("frame.png", dest)


def copy_playable_video(dest: Path) -> None:
    _copy("clip.mp4", dest)


def copy_playable_audio(dest: Path) -> None:
    _copy("voice.wav", dest)
```

`MockMediaProvider.submit_image` / `submit_video` 分别调用 `copy_playable_image` / `copy_playable_video`。`MockAudioProvider.submit_speech` 调用 `copy_playable_audio`，删除重复 pack。`await_media_completion` 把 `write_text("mock video placeholder...")` 换成 `copy_playable_video(output_path)`（路径仍可 `.mp4.txt` 或改为 `.mp4`，以最小改动为准，但内容必须是 mp4 字节）。

- [ ] **Step 4: 跑测试确认通过**

Run: `.\.venv\Scripts\python.exe -m pytest tests/test_playable_media.py tests/test_media_runtime.py tests/test_audio_runtime.py -q --basetemp=tests/.tmp-pytest`

Expected: PASS

- [ ] **Step 5: Commit**

```bash
git add src/ai_video/media/playable.py src/ai_video/media/playable_assets src/ai_video/media/providers/mock.py src/ai_video/audio/providers/mock.py src/ai_video/workflow/nodes.py tests/test_playable_media.py tests/test_media_runtime.py tests/test_audio_runtime.py
git commit -m "feat: mock 媒体复制可播 png/mp4/wav"
```

---

### 任务 2：MockComposer 输出可播 mp4

**Files:**
- Modify: `src/ai_video/compose/mock.py`
- Modify: `tests/test_compose_runtime.py`

**Consumes:** `copy_playable_video`

- [ ] **Step 1: 写失败测试**

把 `test_mock_composer_writes_placeholder_mp4` 改为：

```python
def test_mock_composer_writes_playable_mp4(tmp_path):
    from ai_video.compose.mock import MockComposer

    out = tmp_path / "nested" / "compose.mp4"
    MockComposer().compose(shots=[_shot()], output_path=out)
    assert b"ftyp" in out.read_bytes()[:64]
```

- [ ] **Step 2: 跑测试确认失败**

Run: `.\.venv\Scripts\python.exe -m pytest tests/test_compose_runtime.py::test_mock_composer_writes_playable_mp4 -q --basetemp=tests/.tmp-pytest`

Expected: FAIL（仍是 `mock-composition`）

- [ ] **Step 3: 最小实现**

```python
from pathlib import Path

from ai_video.media.playable import copy_playable_video


class MockComposer:
    def compose(self, *, shots: list[dict], output_path: Path) -> None:
        del shots
        copy_playable_video(output_path)
```

- [ ] **Step 4: 跑测试确认通过**

Run: `.\.venv\Scripts\python.exe -m pytest tests/test_compose_runtime.py -q --basetemp=tests/.tmp-pytest`

Expected: 非 compose 标记的用例 PASS；时长 0 的旧断言若尚未改，本任务不要改 ffmpeg.py（若该文件因断言 0 仍绿则保持到任务 3）

- [ ] **Step 5: Commit**

```bash
git add src/ai_video/compose/mock.py tests/test_compose_runtime.py
git commit -m "feat: mock 成片复制可播 mp4"
```

---

### 任务 3：FFmpeg 时长下限 1 秒

**Files:**
- Modify: `src/ai_video/compose/ffmpeg.py`（`_duration_seconds`）
- Modify: `tests/test_compose_runtime.py`

- [ ] **Step 1: 写失败测试**

新增：

```python
def test_duration_seconds_floor_is_one():
    from ai_video.compose.ffmpeg import _duration_seconds

    assert _duration_seconds({"duration_seconds": None}) == 1.0
    assert _duration_seconds({"duration_seconds": 0}) == 1.0
    assert _duration_seconds({"duration_seconds": -1}) == 1.0
    assert _duration_seconds({"duration_seconds": "x"}) == 1.0
    assert _duration_seconds({}) == 1.0
    assert _duration_seconds({"duration_seconds": 2.5}) == 2.5
```

将 `test_ffmpeg_zero_duration_when_missing_or_non_positive` 重命名为 `test_ffmpeg_duration_floor_when_missing_or_non_positive`，循环里改为：

```python
        assert float(cmd[t_index + 1]) == 1
```

- [ ] **Step 2: 跑测试确认失败**

Run: `.\.venv\Scripts\python.exe -m pytest tests/test_compose_runtime.py::test_duration_seconds_floor_is_one tests/test_compose_runtime.py::test_ffmpeg_duration_floor_when_missing_or_non_positive -q --basetemp=tests/.tmp-pytest`

Expected: FAIL（仍返回 0）

- [ ] **Step 3: 最小实现**

```python
def _duration_seconds(shot: dict) -> float:
    value = shot.get("duration_seconds")
    try:
        seconds = float(value)
    except (TypeError, ValueError):
        return 1.0
    return seconds if seconds > 0 else 1.0
```

- [ ] **Step 4: 跑测试确认通过**

Run: `.\.venv\Scripts\python.exe -m pytest tests/test_compose_runtime.py -q -m "not compose" --basetemp=tests/.tmp-pytest`

Expected: PASS

- [ ] **Step 5: Commit**

```bash
git add src/ai_video/compose/ffmpeg.py tests/test_compose_runtime.py
git commit -m "fix: 成片缺时长时静音下限 1 秒"
```

---

### 任务 4：compose 标记与文档

**Files:**
- Modify: `tests/test_compose_runtime.py`（`test_real_ffmpeg_skipped_unless_compose_mode_ffmpeg`）
- Modify: `tests/test_api_integration.py`（`test_real_ffmpeg_compose_reaches_composed`）
- Modify: `README.md`
- Modify: `.env.example`

**Produces:** `ffmpeg_executable() -> str | None` 可放在测试辅助或 `ai_video.compose.ffmpeg`；测试内联 `shutil.which` 亦可。

- [ ] **Step 1: 写失败测试（改 skip 逻辑）**

替换 compose 单元用例：找到 FFmpeg 才跑；用 `copy_playable_video` 作为输入；成功则 `ftyp`；合成抛错则失败。删除「`COMPOSE_MODE != ffmpeg` 就 skip」和「except skip」。

集成用例：同样按二进制探测 skip；删掉「mock 占位视频通常不是合法 mp4」的 skip 分支。批准后若不是 `composed` 则 assert 失败。

- [ ] **Step 2: 无 FFmpeg 时该用例 skip；有则 PASS**

Run: `.\.venv\Scripts\python.exe -m pytest tests -q -m compose --basetemp=tests/.tmp-pytest`

Expected: skip（无二进制）或 PASS（有二进制）

- [ ] **Step 3: README / `.env.example`**

README 成片节写明：mock 输出可播短片；真拼接设 `COMPOSE_MODE=ffmpeg`；`-m compose` 看本机 FFmpeg，不看是否 export 了 `COMPOSE_MODE`。

`.env.example`：

```env
# mock=复制可播短片；工作台多镜真拼接改为 ffmpeg，并保证 FFMPEG_PATH 可用
COMPOSE_MODE=mock
FFMPEG_PATH=ffmpeg
```

- [ ] **Step 4: 全量测试**

Run: `.\.venv\Scripts\python.exe -m pytest tests -q --basetemp=tests/.tmp-pytest`

Expected: 全部 PASS，允许既有 skip；compose 标记不再因非法 mp4 skip

- [ ] **Step 5: Commit**

```bash
git add tests/test_compose_runtime.py tests/test_api_integration.py README.md .env.example
git commit -m "test: 有 FFmpeg 时 compose 用例用合法输入"
```

---

## 自检

- 规格 §2 写入点均有任务 1（含 nodes 占位）
- 规格 §3 任务 3
- 规格 §4–5 任务 4
- mock 成片任务 2
- 无 TBD
