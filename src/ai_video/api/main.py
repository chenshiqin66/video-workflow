from collections.abc import AsyncIterator
from contextlib import asynccontextmanager

from fastapi import FastAPI

from ai_video.api.routes import router
from ai_video.config import get_settings
from ai_video.db import SessionLocal, init_db
from ai_video.workflow.graph import build_graph, compile_audio_branch, make_checkpointer
from ai_video.workflow.nodes import WorkflowNodes


@asynccontextmanager
async def lifespan(app: FastAPI) -> AsyncIterator[None]:
    init_db()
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
        yield


def create_app() -> FastAPI:
    application = FastAPI(title="AI Video API", lifespan=lifespan)
    application.include_router(router)
    return application


app = create_app()
