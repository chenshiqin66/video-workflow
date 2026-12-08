# AI Video — Skeleton Slice A

Start PostgreSQL:

```powershell
docker compose -f infra/docker/docker-compose.yml up -d
```

Copy `.env.example` to `.env`, then install the project:

```powershell
uv sync --extra dev
```

If `uv` is unavailable:

```powershell
python -m venv .venv
.\.venv\Scripts\pip install -e ".[dev]"
```

Run the tests:

```powershell
pytest
```
