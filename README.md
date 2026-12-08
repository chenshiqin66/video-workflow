# AI Video — 内容创作切片 B

本切片实现内容创作闭环：
`creative_brief → research → story_outline → script → dialogue → storyboard`
→ 内容总审。审核通过后的终态为 `content_approved`，不会创建
`GenerationJob`，也不执行生图、生视频或 FFmpeg 合成。

驳回审核时必须通过 `redo_from` 指定从
`brief`、`research`、`story`、`script`、`dialogue` 或 `storyboard`
中的哪一步开始重做。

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
