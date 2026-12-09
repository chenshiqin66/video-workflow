# AI Video — 多镜媒体与成片

本切片在内容链之后，把 storyboard 里的镜头放进同一条主图做媒体，并在视觉与声音齐套后合成一条成片。默认最多 `MAX_SHOTS_PER_PROJECT=8` 镜，超出的分镜会被截断。

`creative_brief → research → story_outline → script → dialogue → storyboard`
→ 内容总审后并行 TTS → 各镜首帧图 → 视频提示词 → 视频 → 按镜审核 → 汇合 → 自动试一次成片。

视觉全部通过、每镜声音为 `ready` 或 `skipped`、且合成成功时，项目与当前 Run 的成功终态是 `composed`。声音未齐则停在 `shots_approved`，稍后 `POST /api/v1/projects/{id}/compose` 补跑。合成失败不降级视觉终态：仍是 `shots_approved`，progress 记 `composition_status=failed`，可再 POST。某一镜媒体失败、其余镜已经结束且没有生成中或待审时，终态是 `partial_failed`，自动路径与 POST 都不能成片。`shots_approved` / `composed` / `partial_failed` 时再 `POST /runs` 都会 409。视觉失败镜走 `POST /api/v1/shots/{shot_id}/retry`。声音失败不改写视觉终态。齐套只读镜头行，不要订阅 `audio_ready` 事件。

切片 C 把成功终态写成 `shot_approved`，并且只做第 1 镜。这条主路径已经停用：对外视觉汇合是 `shots_approved`，声音齐且合成成功才是 `composed`。单镜通过仍会写事件 `shot_approved`，那是这一镜的里程碑，不是项目终态。`content_approved` 同样只是内容通过事件，内容批准后会继续进入媒体。等待内容审是 `awaiting_review`，等待镜头审是 `awaiting_shot_review`。

## 审核分流

- 内容审：`POST /api/v1/projects/{id}/reviews`，只在 `awaiting_review` 时恢复。驳回必须带 `redo_from`：`brief`、`research`、`story`、`script`、`dialogue` 或 `storyboard`。
- 镜头审：`POST /api/v1/projects/{id}/shot-reviews`。请求体必须带 `shot_id`，只恢复这一支待审镜头。多镜可以同时待审。驳回必须再带 `redo_from`：`first_frame`（重跑图和视频）或 `video`（只重跑视频，保留首帧）。缺 `shot_id` 或非法 `redo_from` 返回 422。
- 打错关口返回 409。例如镜头审阶段再调 `/reviews`，响应会要求改用 `shot-reviews`。镜头不存在、不是待审、或重复审核也是 409。

## 镜头上限、限流与部分失败

- `MAX_SHOTS_PER_PROJECT`：默认 8。分镜更多时只物化前 8 镜，并写事件 `shots_truncated`（`original_count`、`kept_count`）。运行不因此失败。
- `MEDIA_MAX_CONCURRENCY`：默认 2。只限制本进程里同时提交的图和视频任务，审核等待不占名额。设为 1 时多镜仍会依次做完。
- 媒体幂等键形如 `{run_id}:shot{n}:image:gen{k}` 或 `{run_id}:shot{n}:video:gen{k}`。
- 单镜 Job 失败只把该镜标成 `failed`，其他镜继续。汇合后若仍有失败镜，项目与 Run 为 `partial_failed`。`POST /api/v1/shots/{shot_id}/retry` 只接受失败镜。

## 本地运行

启动 PostgreSQL：

```bash
docker compose -f infra/docker/docker-compose.yml up -d
```

准备配置并安装项目及开发依赖：

```bash
cp .env.example .env
uv sync --extra dev
```

Windows PowerShell 中复制配置可改用：

```powershell
Copy-Item .env.example .env
```

启动开发服务器：

```bash
uv run uvicorn ai_video.api.main:app --app-dir src --reload
```

运行完整测试套件：

```bash
uv run pytest tests -q
```

如果本机没有 `uv`，可直接使用项目的 `.venv`：

```powershell
python -m venv .venv
.\.venv\Scripts\pip install -e ".[dev]"
.\.venv\Scripts\python.exe -m uvicorn ai_video.api.main:app --app-dir src --reload
.\.venv\Scripts\python.exe -m pytest tests -q
```

停止本地 PostgreSQL：

```bash
docker compose -f infra/docker/docker-compose.yml down
```

## 前端工作台

先启动 PostgreSQL 与 API（见上文「本地运行」），再启动前端开发服务器：

```bash
cd apps/web
npm install
npm run dev
```

浏览器打开 Vite 开发地址（默认 `http://127.0.0.1:5173`）。开发时 Vite 把 `/api` 转到 FastAPI。

生产构建：

```bash
cd apps/web
npm run build
```

构建完成后只需启动 API。存在 `apps/web/dist` 时由 FastAPI 托管静态文件，浏览器直接打开 API 源（默认 `http://127.0.0.1:8000`）。

本切片无登录。素材文件 URL 带 UUID，猜到即可读取。

## 内容模型配置

- `CONTENT_LLM_MODE=mock`：默认模式，使用确定性的本地内容 fixture，
  不需要模型密钥。
- `CONTENT_LLM_MODE=real`：调用 OpenAI 兼容的 Chat Completions 接口。
- `CONTENT_LLM_API_KEY`：`real` 模式必填。
- `CONTENT_LLM_BASE_URL`：兼容接口地址，默认
  `https://api.openai.com/v1`。
- `CONTENT_LLM_MODEL`：模型名称，默认 `gpt-4o-mini`。

## 媒体配置

图和视频是两套开关。默认都写本地占位文件，不调用千问，也不调用派欧云。

- `IMAGE_PROVIDER`：默认 `stub`。`stub` / `mock` 把 PNG 写进 `STORAGE_ROOT`。`qwen` / `wanx` / `dashscope` 走千问万相。Key 用 `QWEN_API_KEY`；`IMAGE_API_KEY` 非空时只覆盖生图。服务根是 `QWEN_BASE_URL`（默认北京 token-plan 兼容地址）。模型与画幅：`IMAGE_MODEL`（默认 `wan2.7-image`）、`IMAGE_SIZE`（默认 `1.5K`）、`IMAGE_RATIO`（默认 `16:9`）。
- `VIDEO_PROVIDER`：默认 `stub`，即使填了 `VIDEO_API_KEY` 也不请求派欧云，不扣费。只有 `ppio` 或 `minimax` 才走派欧云 MiniMax。`VIDEO_PROVIDER=ppio` 会按次扣费。Key 用 `VIDEO_API_KEY`，不要和千问 Key 混用。根地址是 `VIDEO_BASE_URL`（默认 `https://api.ppio.com`）。其余：`VIDEO_MODEL`（默认 `MiniMax-H3-Lite`）、`VIDEO_RESOLUTION`（默认 `480P`）、`VIDEO_DURATION`（默认 `4`）、`VIDEO_RATIO`（默认 `16:9`）。该镜 `duration_seconds` 会传给派欧云；缺失时用 `VIDEO_DURATION`，再钳到 4–11 秒。
- `MEDIA_MODE=mock`：默认。未单独打开千问或派欧云时，图和视频都是占位文件。
- `MEDIA_MODE=real` 且没有设置 `IMAGE_PROVIDER` 时，只打开千问生图，不会打开视频。真视频必须显式 `VIDEO_PROVIDER=ppio`。显式 `IMAGE_PROVIDER=stub` 时，即使 `MEDIA_MODE=real` 也不调用千问。
- `MEDIA_MAX_CONCURRENCY`：同一进程内同时提交的媒体任务上限，默认 `2`。派欧云在提交函数里轮询到文件写完，这段时间一直占着并发槽。
- `MAX_SHOTS_PER_PROJECT`：单个项目物化的镜头上限，默认 `8`。超出部分截断并记录 `shots_truncated`。
- 默认 pytest 不打真网。`@pytest.mark.media` 看的是进程环境变量，不是 `.env`。要跑这条真链路：图设为 `IMAGE_PROVIDER=qwen`（或 `MEDIA_MODE=real` 且不设 `IMAGE_PROVIDER`）并配置 `QWEN_API_KEY`，视频设为 `VIDEO_PROVIDER=ppio` 并配置 `VIDEO_API_KEY`。后者会扣费。应用运行时的 Settings 会读 `.env`。

## 声音配置

内容总审通过后，按镜 TTS 与视觉生产并行，不串在 `shots_approved` 之后。本切片不审声音，也没有 `audio-reviews`。

- 视觉判定仍只反映镜头媒体：`awaiting_shot_review` / `shots_approved` / `partial_failed`。声音用 `progress.audio_status` 和每镜 `audio_status`（`pending` / `generating` / `ready` / `skipped` / `failed`），与视觉判定解耦。成片齐套读的是镜头行，不要订阅 `audio_ready` 事件：该事件在 `audio_partial_failed` 之后不会因 retry 翻新。
- 单镜 TTS 失败不会把项目改成 `partial_failed`，也不会自动成片。要对失败镜调用 `POST /api/v1/shots/{shot_id}/audio-retry`；只有 `audio_status=failed` 才接受，否则 409。重试后以 `progress.audio_status` 为准，不要用工作流最后一条汇合事件判断当前声音状态。声音补齐后须再 `POST .../compose`，因为汇合后自动合成只试一次。
- 无对白的镜头是 `skipped`（不是失败），不创建 speech Job。
- `AUDIO_PROVIDER`：默认 `stub`。`stub` / `mock` 把 WAV 写进 `STORAGE_ROOT`。`qwen` / `dashscope` 走千问 TTS。Key 用 `QWEN_API_KEY`；`AUDIO_API_KEY` 非空时只覆盖 TTS。服务根同样是 `QWEN_BASE_URL`。`AUDIO_MODEL` 默认 `qwen-audio-3.0-tts-plus`，`AUDIO_VOICE` 默认 `longanlingxin`，`AUDIO_SAMPLE_RATE` 默认 `24000`。
- `AUDIO_MODE=mock`：默认。未把 `AUDIO_PROVIDER` 设成千问时写占位音频。
- `AUDIO_MODE=real` 且未设置 `AUDIO_PROVIDER` 时当作 `qwen`。显式 `AUDIO_PROVIDER=stub` 时，即使 `AUDIO_MODE=real` 也不调用千问。
- `AUDIO_MAX_CONCURRENCY`：同一进程内同时提交的 TTS 上限，默认 `2`，不与 `MEDIA_MAX_CONCURRENCY` 抢槽。
- 声音幂等键形如 `{run_id}:shot{n}:speech:gen{k}`。
- 运行时走千问 TTS：`AUDIO_PROVIDER=qwen`，或 `AUDIO_MODE=real` 且不设 `AUDIO_PROVIDER`，并配置 `QWEN_API_KEY`。应用运行时的 Settings 会读 `.env`。
- `@pytest.mark.audio` 看的是进程环境变量，不是 `.env`。这条标记仍是**旧 HTTP 适配器**冒烟：需要 `AUDIO_MODE=real` 以及 `AUDIO_API_KEY`、`AUDIO_API_BASE_URL`。它不经过 `get_audio_provider()`，不能证明千问 TTS。千问走运行时开关，默认不打真网。

## 成片合成

`join_shots` 视觉成功后会自动试一次成片，与 `POST /api/v1/projects/{project_id}/compose` 走同一函数 `compose_if_ready`。没有合成子图，也不为等待声音增加 interrupt。本切片不审成片。

- 门槛：本次物化的每条 Shot `status == approved`，且 `audio_status` ∈ `ready` | `skipped`；`approved` 必须有 `approved_video_asset_id`，`ready` 必须有 `audio_asset_id`。只读镜头行，不要订阅 `audio_ready` 事件。
- 声音未齐：保持 `shots_approved`，不写 `compose_failed`。声音补齐后再 `POST .../compose`。
- 成功：Run / 项目为 `composed`，progress `composition_status=ready`，有 composition Asset；幂等键形如 `{run_id}:compose:gen{k}`。已 `composed` 再 POST compose 或新开 Run 均为 409。
- 合成失败：保持 `shots_approved`，不降成 `failed` / `partial_failed`；progress `composition_status=failed`；业务失败 HTTP **200** 失败体。generation 递增后可再 POST。
- `partial_failed`：不成片；POST compose 返回 409。
- `skipped` 镜按该镜 `duration_seconds` 补等长静音；时长缺失、非数字或 ≤0 时按 **1 秒** 补静音。
- `COMPOSE_MODE=mock`：默认模式。把入库的可播短 mp4 复制到 `STORAGE_ROOT/{project_id}/compose/`，不拼接多镜，不需要本机 FFmpeg。镜视频 / 语音同样是合法 png、mp4、wav，工作台预览可以播。
- `COMPOSE_MODE=ffmpeg`：调用 `FFMPEG_PATH`（默认 `ffmpeg`）按镜混音再拼接。缺可执行文件会明确失败。工作台要看多镜真拼接时在 `.env` 里改这一项。
- 集成测试默认走 mock。带 `@pytest.mark.compose` 的真 FFmpeg 用例在本机找到 `FFMPEG_PATH` 或 PATH 上的 `ffmpeg` 时就会跑，不必先 export `COMPOSE_MODE`。找不到二进制才 skip。应用运行时的 Settings 仍读 `.env`。
