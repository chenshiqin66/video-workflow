from typing import Any

from fastapi import Request

from ai_video.db import get_session


def get_graph(request: Request) -> Any:
    """获取在应用生命周期内编译的 LangGraph。"""
    return request.app.state.graph


def get_audio_graph(request: Request) -> Any:
    """获取独立编译的声音子图，供 audio-retry 使用。"""
    return request.app.state.audio_graph


def get_shot_branch(request: Request) -> Any:
    """获取独立编译的单镜媒体子图，供镜头独立线程使用。"""
    return request.app.state.shot_branch
__all__ = ["get_audio_graph", "get_graph", "get_shot_branch", "get_session"]
