# AI Video — 单镜媒体切片 C

本切片在内容链之后继续第 1 镜的媒体闭环：

`creative_brief → research → story_outline → script → dialogue → storyboard`
→ 内容总审 → 首帧图 → 视频提示词 → 视频 → 镜头审。

项目与当前 Run 的成功终态是 `shot_approved`。`content_approved` 只是内容通过时写入的事件（里程碑），内容批准后会继续进入媒体，不会停在这个状态。等待内容审是 `awaiting_review`，等待镜头审是 `awaiting_shot_review`。

## 审核分流

- 内容审：`POST /api/v1/projects/{id}/reviews`，只在 `awaiting_review` 时恢复。驳回必须带 `redo_from`：`brief`、`research`、`story`、`script`、`dialogue` 或 `storyboard`。
- 镜头审：`POST /api/v1/projects/{id}/shot-reviews`，只在 `awaiting_shot_review` 时恢复。驳回必须带 `redo_from`：`first_frame`（重跑图和视频）或 `video`（只重跑视频，保留首帧）。
- 打错关口返回 409。例如镜头审阶段再调 `/reviews`，响应会要求改用 `shot-reviews`。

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
- 集成测试默认走 mock。带 `@pytest.mark.media` 的真媒体用例看的是**进程环境变量** `MEDIA_MODE`，不是 `.env` 文件。只改 `.env` 再跑测试仍会跳过；需要在同一进程里把 `MEDIA_MODE` 设为 `real`，并配好 `IMAGE_*` / `VIDEO_*`，再执行 `pytest tests -q -m media`。应用运行时的 Settings 会读 `.env`。
