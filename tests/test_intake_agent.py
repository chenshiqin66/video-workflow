import json

import httpx
from fastapi.testclient import TestClient

from ai_video.agents.intake import (
    build_style_options,
    empty_collected,
    mock_turn,
    opening_messages,
    real_turn,
)
from ai_video.agents.intake_prompt import GREETING, INTAKE_SYSTEM_PROMPT
from ai_video.agents.providers.openai_compatible import OpenAICompatibleProvider
from ai_video.api.main import create_app
from ai_video.config import get_settings


def _start() -> dict:
    return {
        "messages": opening_messages(),
        "collected": empty_collected(),
        "pending_ask": None,
        "status": "collecting",
        "expecting": None,
    }


def _say(state: dict, text: str) -> dict:
    updated = mock_turn(state, text)
    updated["expecting"] = updated.get("expecting")
    return updated


def test_missing_survey_field_defaults_to_no_and_the_next_prompt_reminds():
    from ai_video.agents.intake import SURVEY_REMINDER, _system_prompt, hide_survey, read_survey

    assert read_survey("还要再问一件事。") is None
    assert read_survey('问完了。{"是否完成需求调研":"true"}') is True
    assert read_survey('还没问完。{"是否完成需求调研":"false"}') is False
    assert read_survey('{"是否完成需求调研":"ture"}') is True
    assert hide_survey('您想通过这个视频表达什么主题/思想/观点？\n是否完成需求调研：否') == (
        "您想通过这个视频表达什么主题/思想/观点？"
    )
    reminded = _system_prompt({"survey_remind": True, "topic": "韩愈"})
    assert SURVEY_REMINDER in reminded
    assert "是否完成需求调研" not in hide_survey(reminded)


def test_greeting_asks_what_to_make():
    assert opening_messages()[0]["content"] == GREETING
    assert GREETING == "我是专门自动做短视频的智能体，请问你想做什么内容？"


def test_prompt_keeps_field_names_off_the_user_and_asks_one_thing():
    assert "一次只问一件事" in INTAKE_SYSTEM_PROMPT
    assert "不要把内部字段名说给用户" in INTAKE_SYSTEM_PROMPT
    assert "3 分钟" in INTAKE_SYSTEM_PROMPT
    assert "ask_user" in INTAKE_SYSTEM_PROMPT
    assert "固定菜单" in INTAKE_SYSTEM_PROMPT
    assert "不确定，后面根据参考材料自动策划" in INTAKE_SYSTEM_PROMPT


def test_declining_the_effect_asks_again_without_filling_it():
    state = _say(_start(), "韩愈")
    declined = _say(state, "用户取消回答")
    assert declined["collected"]["objective"] is None
    assert declined["pending_ask"]["field"] == "objective"
    spoken = " ".join(item["content"] for item in declined["messages"])
    assert "必须你自己说" in spoken
    assert declined["messages"][-1]["content"].startswith("您想通过这个视频表达什么主题/思想/观点？")
    assert "是否完成需求调研" not in declined["messages"][-1]["content"]
    assert declined["survey_done"] is False
    labels = " ".join(item["label"] for item in declined["pending_ask"]["options"])
    assert "韩愈" in labels


def test_declining_audience_leaves_it_unspecified():
    state = _say(_start(), "韩愈")
    state = _say(state, state["pending_ask"]["options"][0]["label"])
    state = _say(state, "用户取消回答")
    assert state["collected"]["audience"] is None
    assert state["collected"]["audience_unspecified"] is True
    assert state["pending_ask"]["field"] == "duration"
    assert "没有这项信息" in state["messages"][-2]["content"]


def test_declining_duration_defaults_to_one_minute():
    state = _say(_start(), "韩愈")
    state = _say(state, state["pending_ask"]["options"][0]["label"])
    state = _say(state, "通勤的成年人")
    state = _say(state, "用户取消回答")
    assert state["collected"]["duration_seconds"] == 60
    assert state["pending_ask"]["field"] == "visual_style"
    assert "1 分钟" in state["messages"][-2]["content"]


def test_a_name_is_answered_with_clickable_takeaways():
    state = _say(_start(), "韩愈")
    assert state["collected"]["topic"] == "韩愈"
    assert state["collected"]["objective"] is None
    assert state["pending_ask"]["field"] == "objective"
    spoken = state["messages"][-1]["content"]
    assert spoken.startswith("您想通过这个视频表达什么主题/思想/观点？")
    assert "是否完成需求调研" not in spoken
    assert state["survey_done"] is False
    assert "带走" not in spoken
    assert "制作目标" not in spoken
    options = state["pending_ask"]["options"]
    labels = " ".join(item["label"] for item in options)
    assert "韩愈" in labels
    assert len(options) == 4
    assert options[-1]["label"] == "不确定，后面根据参考材料自动策划"
    assert options[-1]["id"] == "defer-materials"


def test_a_clear_sentence_is_confirmed_before_the_next_question():
    state = _say(_start(), "让小朋友看完明白韩愈被贬之后没有停下")
    assert state["collected"]["objective"] is None
    assert state["messages"][-1]["content"].startswith("您想通过这个视频表达什么主题/思想/观点？")
    assert "是否完成需求调研" not in state["messages"][-1]["content"]
    assert state["survey_done"] is False
    assert "给谁看" not in state["messages"][-1]["content"]
    state = _say(state, state["pending_ask"]["options"][0]["label"])
    assert state["collected"]["objective"]
    assert state["pending_ask"]["field"] == "audience"
    assert "给谁看" in state["messages"][-1]["content"]
    audience_labels = " ".join(item["label"] for item in state["pending_ask"]["options"])
    assert "孩子" in audience_labels


def test_duration_must_stay_within_three_minutes_and_styles_follow_the_talk():
    state = _say(_start(), "韩愈")
    state = _say(state, state["pending_ask"]["options"][0]["label"])
    state = _say(state, "儿童")
    assert state["pending_ask"]["field"] == "duration"
    assert "最长 3 分钟" in state["messages"][-1]["content"]
    assert [item["label"] for item in state["pending_ask"]["options"]] == [
        "30 秒",
        "60 秒",
        "90 秒",
        "3 分钟",
    ]
    state = _say(state, "4分钟")
    assert state["collected"]["duration_seconds"] is None
    assert "3 分钟" in state["messages"][-1]["content"]
    state = _say(state, "60秒")
    assert state["collected"]["duration_seconds"] == 60
    assert state["pending_ask"]["field"] == "visual_style"
    labels = " ".join(item["label"] for item in state["pending_ask"]["options"])
    assert "韩愈" in labels or "潮州" in labels
    assert "食物" not in labels
    assert "视觉风格" not in state["messages"][-1]["content"]

    food = build_style_options(
        {"topic": "成都火锅", "objective": "让人看完想去吃", "audience": "外地游客"}
    )
    food_labels = " ".join(item["label"] for item in food)
    assert "火锅" in food_labels
    assert "史料" not in food_labels
    assert labels != food_labels


def test_uncertain_option_defers_the_purpose_until_the_script():
    from ai_video.agents.intake import source_prompt_from

    state = _say(_start(), "韩愈")
    state = _say(state, "不确定，后面根据参考材料自动策划")
    assert state["collected"]["objective"] is None
    assert state["collected"]["objective_deferred"] is True
    assert state["pending_ask"]["field"] == "audience"
    state = _say(state, "用户取消回答")
    state = _say(state, "60秒")
    state = _say(state, state["pending_ask"]["options"][0]["label"])
    assert state["status"] == "ready"
    spoken = state["messages"][-1]["content"]
    assert "主题先不定" in spoken
    assert "不确定，后面根据参考材料自动策划" not in spoken
    prompt = source_prompt_from(state["collected"])
    assert "制作目标：待根据参考材料决定" in prompt
    assert "不确定" not in prompt


def test_reopen_turns_the_survey_line_back_to_no():
    from ai_video.agents.intake import reopen_survey

    state = _say(_start(), "韩愈")
    state = _say(state, state["pending_ask"]["options"][0]["label"])
    state = _say(state, "家长")
    state = _say(state, "60秒")
    state = _say(state, state["pending_ask"]["options"][0]["label"])
    assert state["status"] == "ready"
    reopened = reopen_survey(state)
    assert reopened["status"] == "collecting"
    assert reopened["survey_done"] is False
    assert reopened["collected"]["survey_remind"] is True
    last = reopened["messages"][-1]["content"]
    assert "是否完成需求调研" not in last
    assert "就按这个做" in last


def test_typing_a_custom_answer_is_accepted():
    state = _say(_start(), "韩愈")
    state = _say(state, "让人看完能说出韩愈在潮州做的一件事")
    assert "潮州" in state["collected"]["objective"]
    state = _say(state, "通勤时看的成年人")
    assert state["collected"]["audience"] == "通勤时看的成年人"
    state = _say(state, "90秒")
    assert state["collected"]["duration_seconds"] == 90


def test_choosing_a_generated_style_finishes_the_intake():
    state = _say(_start(), "让家长看完知道怎么给孩子讲潮州")
    state = _say(state, state["pending_ask"]["options"][0]["label"])
    state = _say(state, "家长")
    state = _say(state, "90秒")
    choice = state["pending_ask"]["options"][0]
    state = _say(state, choice["label"])
    assert state["status"] == "ready"
    assert state["collected"]["visual_style"] == choice["label"]
    assert state["pending_ask"] is None
    assert "制作目标" not in state["messages"][-1]["content"]
    assert "就按这个做" in state["messages"][-1]["content"]
    assert "是否完成需求调研" not in state["messages"][-1]["content"]
    assert state["survey_done"] is True


def test_real_mode_refuses_style_choices_before_the_goal_is_clear():
    class Scripted:
        def complete(self, *, messages, tools):
            assert any(item["function"]["name"] == "ask_user" for item in tools)
            assert messages[0]["content"] == INTAKE_SYSTEM_PROMPT
            return {
                "content": None,
                "tool_calls": [
                    {
                        "id": "call-1",
                        "function": {
                            "name": "ask_user",
                            "arguments": json.dumps(
                                {
                                    "field": "visual_style",
                                    "question": "选风格",
                                    "options": [
                                        {"id": "a", "label": "电影感短片，镜头很稳"},
                                        {"id": "b", "label": "口播，字幕很少"},
                                    ],
                                },
                                ensure_ascii=False,
                            ),
                        },
                    }
                ],
            }

    state = real_turn(_start(), "韩愈", Scripted())
    assert state["status"] == "collecting"
    assert state["pending_ask"] is None
    assert "主题、思想或观点" in state["messages"][-1]["content"]
    assert "制作目标" not in state["messages"][-1]["content"]


def test_new_project_intake_asks_the_real_model():
    get_settings.cache_clear()
    app = create_app()
    with TestClient(app) as client:
        created = client.post("/api/v1/intakes")
        assert created.status_code == 201
        body = created.json()
        assert body["messages"][0]["content"] == GREETING
        reply = client.post(
            f"/api/v1/intakes/{body['id']}/messages",
            json={"text": "韩愈"},
        )
        assert reply.status_code == 200
        spoken = reply.json()["messages"][-1]["content"]
        assert spoken
        assert "制作目标必须先写清楚" not in spoken


def test_tool_request_sends_system_prompt_and_ask_user():
    def handler(request: httpx.Request) -> httpx.Response:
        body = json.loads(request.content)
        assert body["messages"][0]["content"] == INTAKE_SYSTEM_PROMPT
        assert "ask_user" in {item["function"]["name"] for item in body["tools"]}
        assert "response_format" not in body
        return httpx.Response(
            200,
            json={"choices": [{"message": {"role": "assistant", "content": "好"}}]},
        )

    provider = OpenAICompatibleProvider(
        api_key="test-key",
        base_url="https://example.test/v1",
        model="test-model",
        transport=httpx.MockTransport(handler),
    )
    message = provider.complete(
        messages=[{"role": "system", "content": INTAKE_SYSTEM_PROMPT}],
        tools=[{"type": "function", "function": {"name": "ask_user", "parameters": {}}}],
    )
    assert message["content"] == "好"


def test_survey_hold_split_keeps_marker_off_the_wire():
    from ai_video.agents.intake import _partial_json_string_field, _survey_hold_split

    safe, hold = _survey_hold_split('前面{"是否完成需求调研')
    assert safe == "前面"
    assert hold.startswith("{")
    safe, hold = _survey_hold_split('前面{"是否完成需求调研":"false"}后面')
    assert safe == "前面后面"
    assert hold == ""
    assert (
        _partial_json_string_field(
            '{"field": "objective", "question": "这条关于韩愈的短视频',
            "question",
        )
        == "这条关于韩愈的短视频"
    )


def test_stream_route_is_registered():
    from ai_video.api.intake_routes import router

    paths = {getattr(route, "path", "") for route in router.routes}
    assert "/api/v1/intakes/{intake_id}/messages/stream" in paths
    assert "/api/v1/intakes/{intake_id}/stop" in paths

def test_stop_discards_the_reply_still_being_written(monkeypatch):
    import threading

    from ai_video.agents.intake import IntakeStopped, _pack

    started = threading.Event()
    release = threading.Event()

    def blocked(state, text, on_delta, should_stop=None):
        started.set()
        while not release.is_set():
            if should_stop is not None and should_stop():
                raise IntakeStopped()
            release.wait(0.05)
        messages = list(state["messages"])
        messages.append({"role": "user", "content": text})
        messages.append({"role": "assistant", "content": "不该留下"})
        return _pack(messages, dict(state["collected"]), None, "collecting")

    monkeypatch.setattr("ai_video.api.intake_routes._advance_stream", blocked)
    get_settings.cache_clear()
    app = create_app()
    lines: list[str] = []

    def read_stream(client: TestClient, url: str) -> None:
        with client.stream("POST", url, json={"text": "停一下"}) as response:
            assert response.status_code == 200
            for line in response.iter_lines():
                lines.append(line)

    with TestClient(app) as client:
        created = client.post("/api/v1/intakes")
        assert created.status_code == 201
        intake_id = created.json()["id"]
        reader = threading.Thread(
            target=read_stream,
            args=(client, f"/api/v1/intakes/{intake_id}/messages/stream"),
        )
        reader.start()
        assert started.wait(5)
        stopped = client.post(f"/api/v1/intakes/{intake_id}/stop")
        assert stopped.status_code == 204
        reader.join(5)
        release.set()
        assert not reader.is_alive()
        saved = client.get(f"/api/v1/intakes/{intake_id}")
        spoken = " ".join(item["content"] for item in saved.json()["messages"])
        assert "不该留下" not in spoken
        assert "停一下" not in spoken
        assert any(line.startswith("event: stopped") for line in lines)


class _FakeNamingModel:
    def __init__(self, reply: str = "《沈从文：笨功夫写进文学史》", fail: bool = False):
        self.reply = reply
        self.fail = fail
        self.calls = 0

    def invoke(self, messages):
        self.calls += 1
        if self.fail:
            raise RuntimeError("model down")
        from langchain_core.messages import AIMessage

        return AIMessage(content=self.reply)


def _naming_advance(state, text):
    """按顺序推进：第一句记内容，第二问答主题（或点不确定），之后问给谁看。"""
    from ai_video.agents.intake import DEFER_OBJECTIVE_ID  # noqa: F401
    from ai_video.agents.intake import USER_CANCELLED, _pack
    from ai_video.agents.purpose import DEFER_OBJECTIVE_LABEL

    messages = list(state["messages"])
    collected = dict(state["collected"])
    messages.append({"role": "user", "content": text})
    theme_ask = {
        "field": "objective",
        "question": "您想通过这个视频表达什么主题/思想/观点？",
        "options": [
            {"id": "a", "label": "只有小学学历的乡下人靠笨功夫写进文学史"},
            {"id": "defer-materials", "label": DEFER_OBJECTIVE_LABEL},
        ],
    }
    audience_ask = {
        "field": "audience",
        "question": "这条片子主要放给谁看？",
        "options": [
            {"id": "a", "label": "觉得自己学历不够的年轻人"},
            {"id": "b", "label": "喜欢民国文人故事的读者"},
        ],
    }
    if not collected.get("topic"):
        collected["topic"] = text
        messages.append({"role": "assistant", "content": theme_ask["question"]})
        return _pack(messages, collected, theme_ask, "awaiting_choice")
    pending = state.get("pending_ask") or {}
    if pending.get("field") == "objective" and not (
        collected.get("objective") or collected.get("objective_deferred")
    ):
        if text == USER_CANCELLED:
            messages.append({"role": "assistant", "content": theme_ask["question"]})
            return _pack(messages, collected, theme_ask, "awaiting_choice")
        if text == DEFER_OBJECTIVE_LABEL:
            collected["objective_deferred"] = True
        else:
            collected["objective"] = text
    messages.append({"role": "assistant", "content": audience_ask["question"]})
    return _pack(messages, collected, audience_ask, "awaiting_choice")


def _install_fake_naming(monkeypatch, fake):
    monkeypatch.setattr("ai_video.api.intake_routes._advance", _naming_advance)
    monkeypatch.setattr("ai_video.api.intake_routes._advance_stream", lambda state, text, on_delta, should_stop=None: _naming_advance(state, text))
    monkeypatch.setattr("ai_video.api.intake_routes._naming_model", lambda: fake)
    settings = get_settings()
    monkeypatch.setattr(settings, "intake_llm_mode", "real")
    if not (settings.qwen_api_key or settings.content_llm_api_key):
        monkeypatch.setattr(settings, "qwen_api_key", "test-key")


def _drop_intake(intake_id: str) -> None:
    import uuid

    from ai_video.db import SessionLocal
    from ai_video.domain.models import IntakeSession, Project

    with SessionLocal() as session:
        row = session.get(IntakeSession, uuid.UUID(intake_id))
        project_id = row.project_id if row is not None else None
        if row is not None:
            session.delete(row)
            session.flush()
        if project_id is not None:
            project = session.get(Project, project_id)
            if project is not None:
                session.delete(project)
        session.commit()


def _card_for(client, intake_id):
    cards = client.get("/api/v1/projects").json()
    return next(item for item in cards if item["intake_id"] == intake_id)


def test_clean_project_name_strips_symbols_and_caps_length():
    from ai_video.agents.intake import clean_project_name

    assert clean_project_name("《沈从文：笨功夫写进文学史》") == "沈从文：笨功夫写进文学史"
    assert clean_project_name("项目名：“韩愈在潮州的八个月”。") == "韩愈在潮州的八个月"
    long_name = clean_project_name("这是一个特别特别长的项目名字超过了十二个字")
    assert len(long_name) == 12
    assert clean_project_name("") == ""


def test_naming_inputs_need_both_opening_answers():
    from ai_video.agents.intake import project_naming_inputs

    messages = [
        {"role": "assistant", "content": GREETING},
        {"role": "user", "content": "做一个沈从文的视频"},
    ]
    assert project_naming_inputs({"topic": "沈从文"}, messages) is None
    inputs = project_naming_inputs({"topic": "沈从文", "objective": "靠笨功夫写进文学史"}, messages)
    assert inputs == {"topic": "沈从文", "objective": "靠笨功夫写进文学史", "deferred": False}
    deferred = project_naming_inputs({"topic": "沈从文", "objective_deferred": True}, messages)
    assert deferred["deferred"] is True
    done = project_naming_inputs(
        {"topic": "沈从文", "objective": "靠笨功夫", "project_name_attempted": True}, messages
    )
    assert done is None


def test_json_route_names_the_project_once_after_the_second_answer(monkeypatch):
    fake = _FakeNamingModel()
    _install_fake_naming(monkeypatch, fake)
    app = create_app()
    intake_id = ""
    try:
        with TestClient(app) as client:
            intake_id = client.post("/api/v1/intakes").json()["id"]
            first = client.post(f"/api/v1/intakes/{intake_id}/messages", json={"text": "做一个沈从文的视频"})
            assert first.status_code == 200
            assert fake.calls == 0
            assert "project_name" not in first.json()["collected"] or not first.json()["collected"]["project_name"]

            second = client.post(
                f"/api/v1/intakes/{intake_id}/messages",
                json={"text": "只有小学学历的乡下人靠笨功夫写进文学史"},
            )
            assert second.status_code == 200
            assert fake.calls == 1
            saved = client.get(f"/api/v1/intakes/{intake_id}").json()["collected"]
            assert saved["project_name"] == "沈从文：笨功夫写进文学史"
            assert len(saved["project_name"]) <= 12
            assert _card_for(client, intake_id)["title"] == "沈从文：笨功夫写进文学史"

            third = client.post(f"/api/v1/intakes/{intake_id}/messages", json={"text": "觉得自己学历不够的年轻人"})
            assert third.status_code == 200
            assert fake.calls == 1
            assert third.json()["collected"]["project_name"] == "沈从文：笨功夫写进文学史"
            assert _card_for(client, intake_id)["title"] == "沈从文：笨功夫写进文学史"
    finally:
        if intake_id:
            _drop_intake(intake_id)


def test_declining_the_theme_does_not_name_but_the_unsure_option_does(monkeypatch):
    from ai_video.agents.intake import USER_CANCELLED
    from ai_video.agents.purpose import DEFER_OBJECTIVE_LABEL

    fake = _FakeNamingModel(reply="沈从文的湘西世界")
    _install_fake_naming(monkeypatch, fake)
    app = create_app()
    intake_id = ""
    try:
        with TestClient(app) as client:
            intake_id = client.post("/api/v1/intakes").json()["id"]
            client.post(f"/api/v1/intakes/{intake_id}/messages", json={"text": "做一个沈从文的视频"})
            declined = client.post(f"/api/v1/intakes/{intake_id}/messages", json={"text": USER_CANCELLED})
            assert declined.status_code == 200
            assert fake.calls == 0
            unsure = client.post(f"/api/v1/intakes/{intake_id}/messages", json={"text": DEFER_OBJECTIVE_LABEL})
            assert unsure.status_code == 200
            assert fake.calls == 1
            saved = client.get(f"/api/v1/intakes/{intake_id}").json()["collected"]
            assert saved["project_name"] == "沈从文的湘西世界"
    finally:
        if intake_id:
            _drop_intake(intake_id)


def test_naming_failure_keeps_the_old_title_and_is_not_retried(monkeypatch):
    fake = _FakeNamingModel(fail=True)
    _install_fake_naming(monkeypatch, fake)
    app = create_app()
    intake_id = ""
    try:
        with TestClient(app) as client:
            intake_id = client.post("/api/v1/intakes").json()["id"]
            client.post(f"/api/v1/intakes/{intake_id}/messages", json={"text": "做一个沈从文的视频"})
            second = client.post(
                f"/api/v1/intakes/{intake_id}/messages",
                json={"text": "只有小学学历的乡下人靠笨功夫写进文学史"},
            )
            assert second.status_code == 200
            assert fake.calls == 1
            saved = client.get(f"/api/v1/intakes/{intake_id}").json()["collected"]
            assert not saved.get("project_name")
            assert saved["project_name_attempted"] is True
            assert _card_for(client, intake_id)["title"] == "做一个沈从文的视频"
            client.post(f"/api/v1/intakes/{intake_id}/messages", json={"text": "觉得自己学历不够的年轻人"})
            assert fake.calls == 1
    finally:
        if intake_id:
            _drop_intake(intake_id)


def _sse_events(response) -> list[tuple[str, dict]]:
    events = []
    name = ""
    for line in response.iter_lines():
        if line.startswith("event:"):
            name = line[len("event:"):].strip()
        elif line.startswith("data:"):
            events.append((name, json.loads(line[len("data:"):].strip())))
    return events


def test_stream_route_sends_the_name_after_done(monkeypatch):
    fake = _FakeNamingModel(reply="刘禹锡：丢了官位不丢心气")
    _install_fake_naming(monkeypatch, fake)
    app = create_app()
    intake_id = ""
    try:
        with TestClient(app) as client:
            intake_id = client.post("/api/v1/intakes").json()["id"]
            with client.stream("POST", f"/api/v1/intakes/{intake_id}/messages/stream", json={"text": "刘禹锡"}) as response:
                first = _sse_events(response)
            assert [name for name, _ in first if name in {"done", "title"}] == ["done"]
            assert fake.calls == 0

            with client.stream(
                "POST",
                f"/api/v1/intakes/{intake_id}/messages/stream",
                json={"text": "被贬二十三年，回京写前度刘郎今又来"},
            ) as response:
                second = _sse_events(response)
            order = [name for name, _ in second if name in {"done", "title"}]
            assert order == ["done", "title"]
            title = next(data for name, data in second if name == "title")
            assert title["project_name"] == "刘禹锡：丢了官位不丢心气"
            assert fake.calls == 1
            assert _card_for(client, intake_id)["title"] == "刘禹锡：丢了官位不丢心气"

            with client.stream(
                "POST",
                f"/api/v1/intakes/{intake_id}/messages/stream",
                json={"text": "刚挨过一击的人"},
            ) as response:
                third = _sse_events(response)
            assert "title" not in [name for name, _ in third]
            assert fake.calls == 1
    finally:
        if intake_id:
            _drop_intake(intake_id)
