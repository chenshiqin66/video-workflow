# AI 视频生成系统 — 切片 I：真图 / 真 TTS / 可选真视频

> **日期：** 2026-12-09  
> **状态：** 已批准  
> **前置：** 切片 A–H  
> **参照范围（仅此）：** 另一仓库里调用千问 / 派欧云的 **HTTP**：URL、鉴权头、请求 JSON 形状、响应取数字段、轮询间隔与超时。  
> **禁止参照：** 另一仓库的 Shot / State / 节点 / 提示词拼装 / 素材库 / 审核 / `_promote` / 文件目录约定。两端业务主体不同。

## 1. 目标

本仓库现有流水线不变：内容链 Artifact、物化 Shot、`ReferenceSlot(first_frame)`、`GenerationJob`、镜头审、TTS 并行、`compose_if_ready`、工作台轮询。

只换 **Provider 实现**：

- `IMAGE_PROVIDER=qwen`：首帧图走千问万相 HTTP  
- `AUDIO_PROVIDER=qwen`：有对白的镜走千问 TTS HTTP  
- `VIDEO_PROVIDER=ppio`：镜头视频走派欧云 MiniMax HTTP；**默认 `stub`，不扣费**

Prompt、时长、首帧文件路径一律来自**本仓库**已有字段与节点（`_image_prompt`、`build_video_prompt`、Shot 对白、`duration_seconds`、已绑定的 first_frame Asset）。适配器只收 `prompt: str`、`text: str`、`output_path: Path`、可选 `first_frame_path: Path`。

## 2. 安全

- 禁止把 API Key 写入仓库。只进 gitignore 的 `.env`。  
- 聊天里出现过的 Key 视为已泄露，应轮换。  
- 默认 pytest 不打真网。

## 3. 允许参照的 HTTP 合同

鉴权：`Authorization: Bearer {key}`。JSON POST/GET。错误正文截断后写入本仓库 `GenerationJob.error_message`。

### 3.1 千问生图

- 从 `QWEN_BASE_URL` 去掉 `/compatible-mode/v1`、`/compatible-mode`、`/api/v1` 得到 root。  
- `POST {root}/api/v1/services/aigc/multimodal-generation/generation`  
- 请求：`model`；`input.messages = [{role, content: [{text: prompt}]}]`；`parameters.size` 为 `宽*高`（配置 `IMAGE_SIZE`+`IMAGE_RATIO` 映射，默认 1.5K 与 16:9 → `1920*1080`）；`n=1`；`watermark=false`。  
- **首轮只发 text**，不把另一仓库的多参考图 / style 字符串拼进协议。  
- 响应：`output.choices[0].message.content[].image` → 立刻 GET 下载到 `output_path`。超时 300s。  
- `submit_image` 内完成请求+下载；之后 `poll` 为 `succeeded`。

### 3.2 千问 TTS

- `POST {root}/api/v1/services/audio/tts/SpeechSynthesizer`  
- 请求：`model`；`input.text`（本仓库该镜对白字符串）；`input.voice`（配置，默认 `longanlingxin`）；`input.format=wav`；`input.sample_rate`（默认 24000）。  
- 响应：`output.audio.url` → 立刻下载。超时 300s。  
- 无对白：沿用本仓库 `skipped`，适配器不被调用。

### 3.3 派欧云视频（仅 `VIDEO_PROVIDER=ppio`）

- Root：`VIDEO_BASE_URL` 去末尾 `/v1`。  
- `POST {root}/v3/minimax/v2/video_generation`  
- `GET {root}/v3/minimax/v2/query/video_generation/{task_id}`  
- 创建 body：`model`、`content`（`[{type:text,text:prompt}]`，若有本仓库首帧文件则再加 `image_url` + `role=first_frame`）、`resolution`、`duration`、`ratio`（有首帧可用 `adaptive`，否则配置的 `VIDEO_RATIO`）。  
- `duration`：用本仓库该镜 `duration_seconds`（缺失则用 `VIDEO_DURATION` 默认 4），再按 **MiniMax-H3-Lite 官方区间 4–11 秒** 钳制——这是供应商限制，不是另一仓库的镜头模型。  
- 查询 `task.status`：`queued`/`running` 继续；`succeeded` 取 `task.content.url` 下载；`failed`/`cancelled` 失败。间隔 10s，总超时 15 分钟。  
- 因本仓库 `await_video_job` 在 `poll != succeeded` 时会立刻 `shot_failed`，`submit_video` 必须在函数内阻塞到文件写完，然后 `poll` 报 `succeeded`。这是本仓库图约束，不是照搬另一仓库的驱动循环。

### 3.4 作废

`HttpMediaProvider` / `HttpAudioProvider` 的 `{task_id, content_base64}` **不用于** qwen/ppio。未识别的 `*_PROVIDER` 直接报未接入。

## 4. 环境变量

名称与用户现有套餐 `.env` 对齐，便于复制，**不**表示要兼容另一仓库的 Settings 类或 `_promote`。

| 变量 | 默认 | 含义 |
|---|---|---|
| `QWEN_API_KEY` | 空 | 图+TTS 共用 Key |
| `QWEN_BASE_URL` | `https://token-plan.cn-beijing.maas.aliyuncs.com/compatible-mode/v1` | |
| `IMAGE_PROVIDER` | `stub` | `stub`/`mock` 入库 PNG；`qwen`/`wanx`/`dashscope` → §3.1 |
| `IMAGE_MODEL` | `wan2.7-image` | |
| `IMAGE_SIZE` | `1.5K` | |
| `IMAGE_RATIO` | `16:9` | |
| `AUDIO_PROVIDER` | `stub` | `stub`/`mock` 入库 WAV；`qwen`/`dashscope` → §3.2 |
| `AUDIO_MODEL` | `qwen-audio-3.0-tts-plus` | |
| `AUDIO_VOICE` | `longanlingxin` | |
| `AUDIO_SAMPLE_RATE` | `24000` | |
| `VIDEO_PROVIDER` | `stub` | 仅 `ppio`/`minimax` 走 §3.3 |
| `VIDEO_API_KEY` | 空 | 不与 QWEN 混用 |
| `VIDEO_BASE_URL` | `https://api.ppio.com` | |
| `VIDEO_MODEL` | `MiniMax-H3-Lite` | |
| `VIDEO_RESOLUTION` | `480P` | |
| `VIDEO_DURATION` | `4` | 钳制下限回退 |
| `VIDEO_RATIO` | `16:9` | |

本仓库旧名：`AUDIO_MODE=real` 且未设 `AUDIO_PROVIDER` → 当作 qwen。`MEDIA_MODE=real` **只**在未设 `IMAGE_PROVIDER` 时打开千问图，**绝不**打开视频。

不实现 `VIDEO_VENDOR`。真视频必须 `VIDEO_PROVIDER=ppio`。

单独的 `IMAGE_API_KEY` / `AUDIO_API_KEY` 若非空，覆盖对应能力的 Key。

`.env.example` 空 Key + 中文注释。禁止提交真实密钥。

## 5. 代码结构（本仓库边界）

适配器 **不得** 出现另一仓库的 `Shot`、`style`、`camera`、`motion`、候选图目录、`.output` 等类型或路径。

```text
src/ai_video/media/providers/qwen_wanx.py
src/ai_video/media/providers/ppio_minimax.py
src/ai_video/audio/providers/qwen_tts.py
src/ai_video/media/providers/composite.py
src/ai_video/media/runtime.py
src/ai_video/audio/runtime.py
src/ai_video/config.py
```

接口保持本仓库 Protocol：

- `submit_image(*, prompt, output_path) -> str`  
- `submit_video(*, prompt, first_frame_uri, output_path) -> str`（`first_frame_uri` 已是本仓库现有参数；ppio 需要时解析成本地路径再转 data URL，解析规则用本仓库 `resolve_asset_file_path`）  
- `submit_speech(*, text, output_path) -> str`  
- `poll(*, provider_task_id)`

`CompositeMediaProvider` 只组合两个本仓库 Provider，图 stub、视频 stub 可独立。

节点层不改提示词算法，只继续调用现有 `get_media_provider()` / `get_audio_provider()`。

## 6. 测试

无网：

1. 尺寸映射 1.5K+16:9 → 协议字段 `1920*1080`。  
2. `VIDEO_PROVIDER=stub` 即使有 `VIDEO_API_KEY` 也不发 ppio。  
3. `IMAGE_PROVIDER=qwen` 缺 Key → 中文错误。  
4. httpx mock：万相 / TTS / ppio 创建+查询的 **JSON 形状** 与 §3 一致，输出字节等于下载体。  
5. 默认 stub 下既有集成测试绿。

可选 `@pytest.mark.live_qwen` / `live_ppio`：无 Key skip；有 Key 失败则 fail。

## 7. 非目标

- 任何另一仓库的业务对象、提示词模板、素材库、ASR、检索  
- 内容 LLM、火山、OpenAI 兼容生图/TTS  
- Redis Worker、改 `await_*_job` 为图内循环（除非 submit 内阻塞被证明不够）  
- 工作台分台、成片确认、鉴权、SSE  
- git submodule / import 另一仓库

## 8. DoD

- [ ] 三个 HTTP 适配器只依赖本仓库类型  
- [ ] 默认 stub；qwen 图/TTS 与可选 ppio 按 §3  
- [ ] pytest 默认不触网且绿  
- [ ] README / `.env.example`  
- [ ] 规格审阅通过后再 plan / 编码  

## 9. 自检

- 「参照」= 线路层，不是领域层。  
- 视频阻塞轮询是为了迁就本仓库 await 语义，不是复制另一套 driver。  
- `MEDIA_MODE=real` 不得打开视频。  
