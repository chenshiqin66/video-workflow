from pathlib import Path

p = Path("tests/test_api_integration.py")
s = p.read_text(encoding="utf-8")

old = '''def test_empty_dialogue_skips_speech_job(monkeypatch):
    """镜 2 无对白 → audio_status=skipped，不创建 speech Job。"""
    from ai_video.agents.runtime import run_content_step as original    def wrapped(**kwargs):
        content = original(**kwargs)
        if kwargs.get("role") == "storyboard":
            content = dict(content)
            shots = [dict(shot) for shot in content["shots"]]
            shots[1]["dialogue_ref"] = None
            content["shots"] = shots
        return content    monkeypatch.setattr("ai_video.workflow.nodes.run_content_step", wrapped)'''
new = '''def test_empty_dialogue_skips_speech_job(monkeypatch):
    """镜 2 无旁白 → audio_status=skipped，不创建 speech Job。"""
    from ai_video.agents.storyboard_from_voiceover import (
        generate_storyboard_from_voiceover as original,
    )

    def wrapped(**kwargs):
        content = original(**kwargs)
        content = dict(content)
        shots = [dict(shot) for shot in content["shots"]]
        if len(shots) >= 2:
            shots[1]["narration"] = ""
            shots[1]["dialogue_ref"] = None
            shots[1]["voiceover_index"] = None
        content["shots"] = shots
        return content

    monkeypatch.setattr(
        "ai_video.workflow.nodes.generate_storyboard_from_voiceover", wrapped
    )'''
assert old in s, "empty dialogue test not found"
s = s.replace(old, new, 1)
p.write_text(s, encoding="utf-8")
print("empty dialogue test repatched")