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

- `MEDIA_MODE=mock`：默认模式。图和视频写成 `STORAGE_ROOT` 下的占位文件，Job 直接成功，不需要密钥。
- `MEDIA_MODE=real`：走可配置的 HTTP 适配器。图用 `IMAGE_API_KEY`、`IMAGE_API_BASE_URL`、`IMAGE_API_MODEL`；视频用 `VIDEO_API_KEY`、`VIDEO_API_BASE_URL`、`VIDEO_API_MODEL`。缺 Key 或地址会明确失败。
- `MEDIA_MAX_CONCURRENCY`：同一进程内同时提交的媒体任务上限，默认 `2`。
- `MAX_SHOTS_PER_PROJECT`：单个项目物化的镜头上限，默认 `8`。超出部分截断并记录 `shots_truncated`。
- 集成测试默认走 mock。带 `@pytest.mark.media` 的真媒体用例看的是**进程环境变量** `MEDIA_MODE`，不是 `.env` 文件。只改 `.env` 再跑测试仍会跳过；需要在同一进程里把 `MEDIA_MODE` 设为 `real`，并配好 `IMAGE_*` / `VIDEO_*`，再执行 `pytest tests -q -m media`。应用运行时的 Settings 会读 `.env`。

## 声音配置

内容总审通过后，按镜 TTS 与视觉生产并行，不串在 `shots_approved` 之后。本切片不审声音，也没有 `audio-reviews`。

- 视觉判定仍只反映镜头媒体：`awaiting_shot_review` / `shots_approved` / `partial_failed`。声音用 `progress.audio_status` 和每镜 `audio_status`（`pending` / `generating` / `ready` / `skipped` / `failed`），与视觉判定解耦。成片齐套读的是镜头行，不要订阅 `audio_ready` 事件：该事件在 `audio_partial_failed` 之后不会因 retry 翻新。
- 单镜 TTS 失败不会把项目改成 `partial_failed`，也不会自动成片。要对失败镜调用 `POST /api/v1/shots/{shot_id}/audio-retry`；只有 `audio_status=failed` 才接受，否则 409。重试后以 `progress.audio_status` 为准，不要用工作流最后一条汇合事件判断当前声音状态。声音补齐后须再 `POST .../compose`，因为汇合后自动合成只试一次。
- 无对白的镜头是 `skipped`（不是失败），不创建 speech Job。
- `AUDIO_MODE=mock`：默认模式。占位音频写到 `STORAGE_ROOT`，Job 直接成功，不需要密钥。
- `AUDIO_MODE=real`：走 HTTP 适配器，需要 `AUDIO_API_KEY`、`AUDIO_API_BASE_URL`、`AUDIO_API_MODEL`。缺 Key 或地址会明确失败。
- `AUDIO_MAX_CONCURRENCY`：同一进程内同时提交的 TTS 上限，默认 `2`，不与 `MEDIA_MAX_CONCURRENCY` 抢槽。
- 声音幂等键形如 `{run_id}:shot{n}:speech:gen{k}`。
- 集成测试默认走 mock。带 `@pytest.mark.audio` 的真 TTS 用例看的是**进程环境变量** `AUDIO_MODE`，不是 `.env` 文件。只改 `.env` 再跑测试仍会跳过；需要在同一进程里把 `AUDIO_MODE` 设为 `real`，并配好 `AUDIO_API_*`，再执行 `pytest tests -q -m audio`。

## 成片合成

`join_shots` 视觉成功后会自动试一次成片，与 `POST /api/v1/projects/{project_id}/compose` 走同一函数 `compose_if_ready`。没有合成子图，也不为等待声音增加 interrupt。本切片不审成片。

- 门槛：本次物化的每条 Shot `status == approved`，且 `audio_status` ∈ `ready` | `skipped`；`approved` 必须有 `approved_video_asset_id`，`ready` 必须有 `audio_asset_id`。只读镜头行，不要订阅 `audio_ready` 事件。
- 声音未齐：保持 `shots_approved`，不写 `compose_failed`。声音补齐后再 `POST .../compose`。
- 成功：Run / 项目为 `composed`，progress `composition_status=ready`，有 composition Asset；幂等键形如 `{run_id}:compose:gen{k}`。已 `composed` 再 POST compose 或新开 Run 均为 409。
- 合成失败：保持 `shots_approved`，不降成 `failed` / `partial_failed`；progress `composition_status=failed`；业务失败 HTTP **200** 失败体。generation 递增后可再 POST。
- `partial_failed`：不成片；POST compose 返回 409。
- `skipped` 镜按该镜 `duration_seconds` 补等长静音；时长缺失或 ≤0 则该镜音轨长度 0，整片仍可成功。
- `COMPOSE_MODE=mock`：默认模式。占位 mp4 写到 `STORAGE_ROOT/{project_id}/compose/`，Job 直接成功，不需要本机 FFmpeg。
- `COMPOSE_MODE=ffmpeg`：调用 `FFMPEG_PATH`（默认 `ffmpeg`）按镜混音再拼接。缺可执行文件会明确失败。
- 集成测试默认走 mock。带 `@pytest.mark.compose` 的真 FFmpeg 用例看的是**进程环境变量** `COMPOSE_MODE`，不是 `.env` 文件。只改 `.env` 再跑测试仍会跳过；需要在同一进程里把 `COMPOSE_MODE` 设为 `ffmpeg`，并保证本机 `FFMPEG_PATH` 可用，再执行 `pytest tests -q -m compose`。应用运行时的 Settings 会读 `.env`。
