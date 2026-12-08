from typing import Any

from fastapi import Request

from ai_video.db import get_session


def get_graph(request: Request) -> Any:
    """获取在应用生命周期内编译的 LangGraph。"""
    return request.app.state.graph


__all__ = ["get_graph", "get_session"]
