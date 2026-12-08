# AI Video — 骨架切片 A

## 完整运行流程

启动 PostgreSQL、准备配置并安装项目及开发依赖：

```bash
docker compose -f infra/docker/docker-compose.yml up -d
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
uv run pytest
```

如果本机没有 `uv`，可直接使用项目的 `.venv`：

```powershell
python -m venv .venv
.\.venv\Scripts\pip install -e ".[dev]"
.\.venv\Scripts\python.exe -m uvicorn ai_video.api.main:app --app-dir src --reload
.\.venv\Scripts\python.exe -m pytest
```
