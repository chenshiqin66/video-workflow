"""内容创作 Agent 的结构化输出 Schema。"""

from typing import Any, Literal

from pydantic import BaseModel, Field


class ContentOutput(BaseModel):
    schema_version: Literal["1"] = "1"
    source_prompt: str
    revision_note: str | None = None


class ResearchOut(ContentOutput):
    key_points: list[str]
    sources: list[dict[str, Any]]
    facts: list[str]
    inferences: list[str]


class StoryOutlineOut(ContentOutput):
    title: str
    premise: str
    conflict: str
    beats: list[str]
    emotional_arc: str


class ScriptScene(BaseModel):
    scene_number: int = Field(gt=0)
    setting: str
    action: str
    narration: str | None = None


class ScriptOut(ContentOutput):
    scenes: list[ScriptScene]


class DialogueSegment(BaseModel):
    dialogue_ref: str
    speaker: str
    text: str
    kind: Literal["dialogue", "narration", "monologue"]


class DialogueOut(ContentOutput):
    segments: list[DialogueSegment]


class StoryboardShot(BaseModel):
    shot_number: int = Field(gt=0)
    duration_seconds: float = Field(gt=0)
    visual_description: str
    dialogue_ref: str | None = None
    # 分镜页上的「运镜」「运动」；「台词」是 narration（口播稿这一段的旁白原文）
    camera_movement: str | None = None
    motion: str | None = None
    narration: str | None = None
    voiceover_index: int | None = None


class StoryboardOut(ContentOutput):
    shots: list[StoryboardShot]
