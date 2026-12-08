# AI Video — 骨架切片 A

启动 PostgreSQL Compose 服务：

```powershell
docker compose -f infra/docker/docker-compose.yml up -d
```

复制环境变量示例文件：

```powershell
Copy-Item .env.example .env
```

安装项目及开发依赖：

```powershell
uv sync --extra dev
```

如果本机没有 `uv`，可使用以下方式：

```powershell
python -m venv .venv
.\.venv\Scripts\pip install -e ".[dev]"
```

运行测试：

```powershell
.\.venv\Scripts\python.exe -m pytest
```

启动开发服务器：

```powershell
.\.venv\Scripts\python.exe -m uvicorn ai_video.api.main:app --reload
```
