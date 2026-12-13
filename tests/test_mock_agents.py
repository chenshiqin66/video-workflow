import pytest
from pydantic import BaseModel

from ai_video.agents.mock_runtime import (
    build_content_bundle,
    build_for_role,
)
from ai_video.agents.schemas import (
    DialogueOut,
    ResearchOut,
    ScriptOut,
    StoryboardOut,
    StoryOutlineOut,
)


ROLE_SCHEMAS: dict[str, type[BaseModel]] = {
    "research": ResearchOut,
    "story": StoryOutlineOut,
    "script": ScriptOut,
    "dialogue": DialogueOut,
    "storyboard": StoryboardOut,
}


def test_content_bundle_revision_note():
    bundle = build_content_bundle(
        {"source_prompt": "x", "title": "标题"},
        revision_note="更搞笑一点",
    )

    assert bundle["schema_version"] == "1"
    assert bundle["revision_note"] == "更搞笑一点"
    assert "story" in bundle and "script" in bundle


@pytest.mark.parametrize(("role", "schema"), ROLE_SCHEMAS.items())
def test_role_fixture_passes_its_output_schema(role, schema):
    output = build_for_role(
        role,
        source_prompt="一只猫的旅行",
        upstream={"project": {"target_duration": 60}},
        revision_note="更有悬念",
    )

    validated = schema.model_validate(output)

    assert validated.schema_version == "1"


def test_research_fixture_contains_source_placeholders():
    output = build_for_role(
        "research",
        source_prompt="海洋保护",
        upstream={},
        revision_note=None,
    )

    research = ResearchOut.model_validate(output)

    assert research.sources
    assert research.facts
    assert research.inferences


def test_storyboard_fixture_contains_ordered_shots():
    output = build_for_role(
        "storyboard",
        source_prompt="太空旅行",
        upstream={},
        revision_note=None,
    )

    storyboard = StoryboardOut.model_validate(output)

    assert [shot.shot_number for shot in storyboard.shots] == [1, 2]
    assert all(shot.duration_seconds > 0 for shot in storyboard.shots)


def test_unknown_role_is_rejected():
    with pytest.raises(ValueError, match="unsupported role"):
        build_for_role(
            "unknown",
            source_prompt="x",
            upstream={},
            revision_note=None,
        )
