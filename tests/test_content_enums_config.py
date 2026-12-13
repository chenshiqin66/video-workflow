import pytest
from pydantic import ValidationError

from ai_video.config import Settings
from ai_video.domain.enums import ArtifactType, ProjectStatus, WorkflowRunStatus
from ai_video.domain.schemas import ReviewCreate


def test_content_slice_enum_values_exist():
    assert ProjectStatus.CONTENT_APPROVED.value == "content_approved"
    assert WorkflowRunStatus.CONTENT_APPROVED.value == "content_approved"
    assert {
        ArtifactType.RESEARCH.value,
        ArtifactType.STORY_OUTLINE.value,
        ArtifactType.SCRIPT.value,
        ArtifactType.DIALOGUE.value,
        ArtifactType.STORYBOARD.value,
    } == {
        "research",
        "story_outline",
        "script",
        "dialogue",
        "storyboard",
    }


def test_review_reject_requires_redo_from():
    with pytest.raises(ValidationError):
        ReviewCreate(decision="reject", comment="x", redo_from=None)


def test_review_redo_from_rejects_unknown_stage():
    with pytest.raises(ValidationError):
        ReviewCreate(decision="reject", redo_from="unsupported")


@pytest.mark.parametrize(
    "stage",
    ["research", "story", "script", "dialogue", "storyboard"],
)
def test_review_redo_from_accepts_allowed_stage(stage):
    review = ReviewCreate(decision="reject", redo_from=stage)
    assert review.redo_from == stage


def test_review_redo_from_rejects_brief():
    with pytest.raises(ValidationError):
        ReviewCreate(decision="reject", redo_from="brief")


def test_settings_content_llm_defaults_to_mock():
    settings = Settings(_env_file=None)

    assert settings.content_llm_mode == "mock"
    assert settings.content_llm_api_key == ""
    assert settings.content_llm_base_url == "https://api.openai.com/v1"
    assert settings.content_llm_model == "gpt-4o-mini"


def test_settings_rejects_unknown_content_llm_mode():
    with pytest.raises(ValidationError):
        Settings(_env_file=None, content_llm_mode="unsupported")
