import pytest

from ai_video.agents.purpose import (
    DEFERRED_OBJECTIVE_LINE,
    decide_purpose_from_materials,
    resolve_script_source_prompt,
)


class _PurposeModel:
    def __init__(self, purpose: str) -> None:
        self.purpose = purpose
        self.seen = ""

    def with_structured_output(self, schema):
        self.schema = schema
        return self

    def invoke(self, messages):
        self.seen = messages[-1].content
        return self.schema(purpose=self.purpose)


def test_a_user_written_objective_is_not_rewritten():
    text = "主题：韩愈\n制作目标：让人讲清潮州办学\n受众：未指定\n时长：60秒\n视觉风格：旁白"
    assert resolve_script_source_prompt(text, {"facts": ["有材料"]}, model=_PurposeModel("不该用")) == text


def test_deferred_objective_is_decided_from_the_research_notes():
    model = _PurposeModel("韩愈把古文从空话拉回到有话可说")
    text = "主题：韩愈\n" + DEFERRED_OBJECTIVE_LINE + "\n受众：未指定\n时长：60秒\n视觉风格：旁白"
    research = {
        "facts": ["韩愈反对骈文，主张文以载道。"],
        "sources": [{"title": "古文运动", "snippet": "他用古文写论说文。"}],
    }
    updated = resolve_script_source_prompt(text, research, model=model)
    assert "制作目标：韩愈把古文从空话拉回到有话可说" in updated
    assert "待根据参考材料决定" not in updated
    assert "文以载道" in model.seen


def test_empty_materials_stop_instead_of_inventing_a_purpose():
    with pytest.raises(RuntimeError, match="没有参考材料"):
        decide_purpose_from_materials(topic="韩愈", research={"facts": [], "sources": []}, model=_PurposeModel("编的"))


def test_a_purpose_that_copies_the_defer_label_is_rejected():
    model = _PurposeModel("不确定，后面根据参考材料自动策划")
    with pytest.raises(RuntimeError, match="没能从参考材料里定出目的"):
        decide_purpose_from_materials(
            topic="韩愈",
            research={"facts": ["韩愈被贬潮州后仍办学。"]},
            model=model,
        )
