from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from pathlib import Path

from fastapi import FastAPI, HTTPException
from fastapi.responses import FileResponse, PlainTextResponse

from ai_video.api.intake_routes import router as intake_router
from ai_video.api.library_routes import router as library_router
from ai_video.api.routes import router
from ai_video.api.shot_routes import router as shot_router
from ai_video.config import get_settings
from ai_video.db import SessionLocal, init_db
from ai_video.workflow.research_progress import fail_interrupted_runs
from ai_video.workflow.graph import (
    build_graph,
    compile_audio_branch,
    compile_shot_branch,
    make_checkpointer,
)
from ai_video.workflow.nodes import WorkflowNodes


def web_dist_dir() -> Path:
    return Path(__file__).resolve().parents[3] / "apps" / "web" / "dist"


@asynccontextmanager
async def lifespan(app: FastAPI) -> AsyncIterator[None]:
    init_db()
    fail_interrupted_runs()
    settings = get_settings()
    with make_checkpointer(settings.checkpoint_database_url) as checkpointer:
        app.state.checkpointer = checkpointer
        app.state.graph = build_graph(checkpointer)
        app.state.audio_graph = compile_audio_branch(
            WorkflowNodes(
                session_factory=SessionLocal,
                storage_root=settings.storage_root,
            ),
            checkpointer,
        )
        # 单镜独立线程：每个镜头一条 checkpoint，重试互不影响。
        app.state.shot_branch = compile_shot_branch(
            WorkflowNodes(
                session_factory=SessionLocal,
                storage_root=settings.storage_root,
            ),
            checkpointer,
        )
        yield


def create_app() -> FastAPI:
    application = FastAPI(title="AI Video API", lifespan=lifespan)
    application.include_router(router)
    application.include_router(intake_router)
    application.include_router(library_router)
    application.include_router(shot_router)

    @application.get("/{full_path:path}")
    def spa_fallback(full_path: str):
        if full_path.startswith("api/"):
            raise HTTPException(status_code=404, detail="Not Found")
        dist = web_dist_dir()
        candidate = dist / full_path
        try:
            resolved = candidate.resolve()
        except OSError:
            resolved = None
        if (
            full_path
            and resolved is not None
            and resolved.is_relative_to(dist.resolve())
            and resolved.is_file()
        ):
            return FileResponse(resolved)
        index = dist / "index.html"
        if index.is_file():
            return FileResponse(index)
        return PlainTextResponse("前端未构建")

    return application


app = create_app()
