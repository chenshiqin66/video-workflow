from ai_video.agents.mock_runtime import build_content_bundle, build_creative_brief


def test_brief_contains_prompt():
    brief = build_creative_brief("一只猫的旅行")

    assert brief["schema_version"] == "1"
    assert brief["source_prompt"] == "一只猫的旅行"
    assert "title" in brief
    assert "constraints" in brief


def test_content_bundle_revision_note():
    brief = build_creative_brief("x")
    bundle = build_content_bundle(brief, revision_note="更搞笑一点")

    assert bundle["schema_version"] == "1"
    assert bundle["revision_note"] == "更搞笑一点"
    assert "story" in bundle and "script" in bundle
