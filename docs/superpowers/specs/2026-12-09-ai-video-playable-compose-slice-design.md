# AI 视频生成系统 — 切片 H：可播放成片设计规格

> **日期：** 2026-12-09  
> **状态：** 已批准（规划附件已确认；用户要求按规划实施）  
> **前置：** 切片 A–G（mock 主路径 + 工作台向导）  
> **依据：** 需求说明书 Phase 5 验收「可播放 MP4」；F 规格「其后：真成片调参」；G 规格「其后：真 FFmpeg」；规划「可播放成片切片」  
> **Superpowers：** brainstorming → design（本文件）→ writing-plans → 隔离分支实施

## 1. 目标与范围

### 1.1 目标

本机 mock 向导里，镜头预览和成片下载都能在浏览器里播：

1. mock 图像 / 视频 / 语音写入**合法容器**（不是 UTF-8 占位文本）
2. `COMPOSE_MODE=mock` 时成片也是合法 mp4（无 FFmpeg 也能播）
3. 本机有 FFmpeg 且 `COMPOSE_MODE=ffmpeg` 时，按镜混音再拼接，输出可播 mp4
4. skipped / 缺时长不再用 0 秒静音，改为 **1 秒下限**

不改审核、重试、齐套门槛、自动试一次合成、工作台交互。

### 1.2 已确认约束

| 项 | 决策 |
|---|---|
| mock 媒体 | 仓库内嵌极小合法 fixture；Provider **复制**，不在默认 pytest 里调 FFmpeg |
| mock 成片 | 复制同一份可播 mp4 fixture；不假装多镜拼接 |
| 真拼接 | 现有 `FfmpegComposer`；输入改为合法文件后必须能成功 |
| 默认测试 | `COMPOSE_MODE=mock`；套件不依赖本机 FFmpeg |
| `@pytest.mark.compose` | **仅当**找不到 `FFMPEG_PATH` / `ffmpeg` 才 skip；禁止因「占位不是 mp4」skip |
| 时长下限 | `_duration_seconds`：缺失、非数字、`<=0` → **1.0**；正数保持原值 |
| 前端 | 不改向导；实现后浏览器走通，不上 Playwright |
| 鉴权 / SSE / Redis | 无 |

### 1.3 非目标

- 真图 / 真视频 / 真 TTS HTTP
- 成片人工审、字幕、BGM、Composition Plan UI
- Redis Worker、对象存储、鉴权、SSE、项目列表、说明书分工作台
- `join_shots` 与合成同一事务
- 按镜 `duration_seconds` 在 **mock** 模式下裁切 fixture（无 FFmpeg 时固定短片即可）
- 改 Vite / 工作台文案 / 轮询

## 2. 可播 fixture

### 2.1 位置与 API

新增 [`src/ai_video/media/playable.py`](../../../src/ai_video/media/playable.py)（名称以实施计划为准，须单模块）：

- `PLAYABLE_DIR`：同包目录 `src/ai_video/media/playable_assets/`
- 文件：`frame.png`、`clip.mp4`、`voice.wav`（可与 PNG/WAV 内联字节二选一；**mp4 必须是独立文件**，浏览器能播的 H.264 + AAC 或至少含 `ftyp` 且 Chrome `<video>` 可打开）
- `copy_playable_image(dest: Path) -> None`
- `copy_playable_video(dest: Path) -> None`
- `copy_playable_audio(dest: Path) -> None`

复制前 `dest.parent.mkdir(parents=True, exist_ok=True)`。覆盖已有目标文件。

PNG：标准 1×1（或极小）`\x89PNG` 文件。  
WAV：合法 PCM header（可复用现 `MockAudioProvider` 的最小静音 WAV，抽到此模块）。  
MP4：提交前用本机 FFmpeg 生成一次并入库，例如约 1 秒黑场：

```text
ffmpeg -y -f lavfi -i color=c=black:s=320x240:d=1 -f lavfi -i anullsrc=r=44100:cl=stereo -t 1 -shortest -c:v libx264 -pix_fmt yuv420p -c:a aac clip.mp4
```

若生成环境没有 libx264，允许 `mpeg4` + `mp2`/`aac`，但必须满足：文件头含 `ftyp`，且本机浏览器能播。

### 2.2 写入点（全部改复制，禁止再写文本占位）

| 写入方 | 现在 | 改为 |
|---|---|---|
| `MockMediaProvider.submit_image` | `mock-image\n...` | `copy_playable_image` |
| `MockMediaProvider.submit_video` | `mock-video\n...` | `copy_playable_video` |
| `MockAudioProvider.submit_speech` | 已是最小 WAV | 改为调用 `copy_playable_audio`（行为可与现 WAV 等价或改为 fixture 文件） |
| `MockComposer.compose` | `b"mock-composition\n"` | `copy_playable_video(output_path)`，忽略 `shots` 内容（仍接收参数以免改调用方） |
| `WorkflowNodes` 里仍写 `mock video placeholder` 的骨架节点 | 文本 | 同一 `copy_playable_video`（即使主路径已走 Provider，禁止留下第二条文本写入） |

`mime_type` 已按媒体类型设置的保持不变。

## 3. FFmpeg 时长下限

[`src/ai_video/compose/ffmpeg.py`](../../../src/ai_video/compose/ffmpeg.py) 的 `_duration_seconds`：

- 可转为 `float` 且 `> 0` → 该值
- 否则 → `1.0`

`-t` 参数对 skipped 补静音与有音轨的 mux **都**用该函数。正数 `1.5` 仍为 `1.5`。

现有测试 `test_ffmpeg_zero_duration_when_missing_or_non_positive` **改为断言 1**，不得保留「期望 0」的断言。

## 4. 真 FFmpeg 验收

- 单元：stub runner 的用例继续不调真二进制；只改时长断言。
- `@pytest.mark.compose`：
  1. 用 **playable fixture 路径** 作为 `video_uri` / `audio_uri`，不要 `b"not-a-real-mp4"`。
  2. skip 条件：`shutil.which` / `Path(FFMPEG_PATH).is_file()` 都找不到可执行文件。
  3. 合成成功：输出存在、体积大于 fixture 头、字节含 `ftyp`。
  4. 失败则 **fail**，不再 `pytest.skip(exc)`。
- 集成 `test_real_ffmpeg_compose_reaches_composed`：同样只在无 FFmpeg 时 skip；mock 媒体已是合法文件后，批准各镜应能 `composed`，禁止「mock 占位不是合法 mp4」那条 skip。

探测顺序：环境变量 `FFMPEG_PATH`（若设且文件存在）→ `shutil.which("ffmpeg")`。不要用 `.env` 的 `COMPOSE_MODE` 作为 skip 条件（与 README 已有说明一致：标记看进程环境；本切片进一步改为看二进制是否存在）。

为跑该标记：测试里构造 `FfmpegComposer(ffmpeg_path=探测到的路径)`，或 `monkeypatch` `COMPOSE_MODE=ffmpeg` 且 `FFMPEG_PATH` 为探测路径。不要要求开发者先 export `COMPOSE_MODE` 才能跑 `-m compose`。

## 5. 文档

[`README.md`](../../../README.md) 成片一节：

- mock 成片 / mock 镜视频是可播短片，不是文本。
- 工作台要看**多镜真拼接**：`.env` 设 `COMPOSE_MODE=ffmpeg`，本机 `FFMPEG_PATH` 可用。
- `-m compose`：有 FFmpeg 就会跑，不必再设 `COMPOSE_MODE` 才能取消 skip。

[`.env.example`](../../../.env.example) 在 `COMPOSE_MODE=mock` 旁加一行中文注释：工作台真拼接改为 `ffmpeg`。

## 6. 测试与 DoD

### 6.1 必须（无 FFmpeg）

1. mock 图像文件以 `\x89PNG` 开头。
2. mock 视频文件含 `ftyp`。
3. mock 语音以 `RIFF` + `WAVE` 开头。
4. `MockComposer` 输出含 `ftyp`。
5. `_duration_seconds(None/0/-1/"x") == 1.0`；`_duration_seconds(2.5) == 2.5`。
6. stub FFmpeg runner：缺时长 / 0 / 负 → argv 里 `-t` 为 `1`。

### 6.2 有 FFmpeg 时（`-m compose`）

1. 单镜 skipped + fixture 视频 → 输出可播 mp4（`ftyp`）。
2. 集成主路径批准各镜 → `composed`，`composition_asset_id` 文件含 `ftyp`。

### 6.3 浏览器（实现后必做，不入库）

mock 向导：待审 `<video>` 能播；`composed` 成片能播能下。本机无 FFmpeg 时至少单段 fixture 可播。

### 6.4 DoD

- [ ] playable 模块 + 入库 mp4
- [ ] 所有 mock 写入点不再产出 UTF-8 占位
- [ ] 时长下限 1 秒
- [ ] compose 标记不再因非法输入 skip
- [ ] README / `.env.example`
- [ ] 默认 pytest 绿（允许既有 skip）

## 7. 与前后切片关系

- 不替换 F 的 `composed` / `compose_if_ready` / HTTP 语义。
- 不替换 G 的文件接口与向导。
- 其后：真图/视频 Provider、项目列表、SSE、鉴权。

## 8. 自检纪要

- 只开 `COMPOSE_MODE=ffmpeg` 而不改 mock 视频，镜头审仍然无法播放。
- mock 成片复制单段 fixture，是无 FFmpeg 时的明确策略，不是 bug。
- 时长下限是产品行为变更，必须改掉期望 0 的旧测试，不能当回归绿。
