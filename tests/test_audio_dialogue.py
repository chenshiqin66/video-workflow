from ai_video.domain.enums import AudioStatus
from ai_video.domain.services import resolve_shot_dialogue_text, summarize_audio_status


def test_resolve_by_dialogue_ref():
    data = {"segments": [
        {"dialogue_ref": "dialogue-1", "text": "你好"},
        {"dialogue_ref": "dialogue-2", "text": "  "},
    ]}
    assert resolve_shot_dialogue_text(data, dialogue_ref="dialogue-1", shot_number=1) == "你好"
    assert resolve_shot_dialogue_text(data, dialogue_ref="dialogue-2", shot_number=2) is None
    assert resolve_shot_dialogue_text(data, dialogue_ref=None, shot_number=9) is None
    assert resolve_shot_dialogue_text(data, dialogue_ref="missing", shot_number=1) is None


def test_resolve_fallback_shot_number():
    data = {"segments": [{"shot_number": 2, "text": "第二镜"}]}
    assert resolve_shot_dialogue_text(data, dialogue_ref=None, shot_number=2) == "第二镜"


def test_resolve_by_segment_id_and_content():
    data = {"segments": [
        {"id": "line-a", "content": "  用 id 命中  "},
    ]}
    assert (
        resolve_shot_dialogue_text(data, dialogue_ref="line-a", shot_number=3)
        == "用 id 命中"
    )


def test_resolve_missing_segments_is_none():
    assert resolve_shot_dialogue_text({}, dialogue_ref="x", shot_number=1) is None
    assert resolve_shot_dialogue_text({"segments": []}, dialogue_ref=None, shot_number=1) is None


def test_summarize_audio_status_ready_and_skipped():
    class S:
        def __init__(self, v):
            self.audio_status = v
    assert summarize_audio_status([S(AudioStatus.READY), S(AudioStatus.SKIPPED)]) == "ready"
    assert summarize_audio_status([S(AudioStatus.READY), S(AudioStatus.FAILED)]) == "partial_failed"


def test_summarize_audio_status_priority():
    class S:
        def __init__(self, v):
            self.audio_status = v

    assert summarize_audio_status([]) == "pending"
    assert summarize_audio_status([S(AudioStatus.GENERATING)]) == "generating"
    assert summarize_audio_status([S(AudioStatus.PENDING), S(AudioStatus.READY)]) == "pending"
    assert summarize_audio_status(
        [S(AudioStatus.FAILED), S(AudioStatus.GENERATING)]
    ) == "partial_failed"
