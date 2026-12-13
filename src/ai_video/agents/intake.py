"""新建项目的需求对话。mock 模式按同一套规则走，real 模式调用模型工具。"""

from __future__ import annotations

import json
import re
from collections.abc import Callable
from typing import Any

from pydantic import BaseModel, Field

from ai_video.agents.intake_prompt import (
    ASK_USER_TOOL,
    GREETING,
    INTAKE_SYSTEM_PROMPT,
    INTAKE_TOOLS,
    THEME_QUESTION,
)
from ai_video.agents.purpose import DEFER_OBJECTIVE_LABEL, DEFERRED_OBJECTIVE_LINE
from ai_video.agents.providers.base import ContentLLMProvider

class AskOption(BaseModel):
    id: str = ""
    label: str = Field(min_length=4)


MAX_DURATION_SECONDS = 180
USER_CANCELLED = "用户取消回答"


class IntakeStopped(Exception):
    """用户点了停止。这一轮不要写入对话。"""
_CANNED_PHRASES = ("带走", "留下哪一句", "脑子里留下", "脑子里要留下", "看完要带走")
DEFAULT_DURATION_SECONDS = 60
DEFER_OBJECTIVE_ID = "defer-materials"
_OBJECTIVE_CUES = ("为了", "让", "讲清", "讲明白", "告诉", "目的", "看完", "明白", "理解", "学会", "知道")


def opening_messages() -> list[dict[str, str]]:
    return [{"role": "assistant", "content": GREETING}]


def empty_collected() -> dict[str, Any]:
    return {
        "topic": None,
        "objective": None,
        "objective_deferred": False,
        "audience": None,
        "audience_unspecified": False,
        "duration_seconds": None,
        "visual_style": None,
        "survey_open": False,
    }


def build_style_options(collected: dict[str, Any]) -> list[dict[str, str]]:
    """按这条对话的题材、目标和受众现写风格，不返回全局固定菜单。"""
    topic = _clip(str(collected.get("topic") or collected.get("objective") or "这件事"))
    blob = "".join(
        str(collected.get(key) or "")
        for key in ("topic", "objective", "audience")
    )
    options: list[dict[str, str]] = []
    if any(word in blob for word in ("儿童", "小朋友", "孩子", "幼儿")):
        options.append(
            {
                "id": "child-clear",
                "label": f"给孩子的干净画面：角色少、一句一个信息，把「{topic}」讲成一件事",
            }
        )
    if any(word in blob for word in ("历史", "古代", "韩愈", "朝代", "潮州")):
        options.append(
            {
                "id": "archive",
                "label": f"史料感：用和「{topic}」有关的地点、物件空镜，旁白把因果说完",
            }
        )
    if any(word in blob for word in ("美食", "火锅", "菜", "餐厅", "厨房")):
        options.append(
            {
                "id": "food-closeup",
                "label": f"食物特写：镜头停在「{topic}」的热气和手上的动作，少讲背景",
            }
        )
    fillers = (
        {
            "id": "one-conflict",
            "label": f"电影感短片：只保留「{topic}」的一个冲突，开头三秒先给结果",
        },
        {
            "id": "hosted",
            "label": f"人对着镜头讲「{topic}」，一句一个信息，字幕只留关键句",
        },
        {
            "id": "before-after",
            "label": f"前后对照：先看到「{topic}」的困境，再看到变化，中间不插别的故事",
        },
    )
    seen = {item["id"] for item in options}
    for item in fillers:
        if len(options) >= 3:
            break
        if item["id"] not in seen:
            options.append(item)
            seen.add(item["id"])
    return options[:3]


def build_audience_options(collected: dict[str, Any]) -> list[dict[str, str]]:
    """按这条对话现写「给谁看」，不返回全局人群枚举。"""
    topic = _clip(str(collected.get("topic") or "这件事"))
    blob = "".join(str(collected.get(key) or "") for key in ("topic", "objective"))
    options: list[dict[str, str]] = []
    if any(word in blob for word in ("儿童", "小朋友", "孩子", "幼儿", "小学生")):
        options.append({"id": "children", "label": f"小学课文里刚学到「{topic}」的孩子"})
    if "家长" in blob:
        options.append({"id": "parents", "label": "想讲给孩子听的家长"})
    fillers = (
        {"id": "adults", "label": f"想用几分钟了解「{topic}」的成年人"},
        {"id": "newcomers", "label": f"对「{topic}」几乎没有背景的人"},
    )
    seen = {item["id"] for item in options}
    for item in fillers:
        if len(options) >= 3:
            break
        if item["id"] not in seen:
            options.append(item)
            seen.add(item["id"])
    return options[:3]


def duration_options() -> list[dict[str, str]]:
    return [
        {"id": "30", "label": "30 秒"},
        {"id": "60", "label": "60 秒"},
        {"id": "90", "label": "90 秒"},
        {"id": "180", "label": "3 分钟"},
    ]


def _audience_settled(collected: dict[str, Any]) -> bool:
    return bool(collected.get("audience")) or bool(collected.get("audience_unspecified"))


def _audience_line(collected: dict[str, Any]) -> str:
    if collected.get("audience"):
        return str(collected["audience"])
    if collected.get("audience_unspecified"):
        return "未指定"
    return ""


def _canned_question(question: str, options: list[dict[str, str]]) -> str | None:
    blob = question + "".join(str(item.get("label") or "") for item in options)
    hit = next((phrase for phrase in _CANNED_PHRASES if phrase in blob), None)
    if hit is None:
        return None
    return (
        f"这问法不行，出现了「{hit}」。"
        "用白话，点名用户刚才说的内容，问这条片子想达到什么效果。"
        "不要用带走、留下哪一句、脑子里留下。"
    )


def _apply_cancel(collected: dict[str, Any], field: str) -> str:
    """取消回答的兜底。效果不能代填，观众未指定，时长按 1 分钟。"""
    if field == "audience":
        collected["audience"] = None
        collected["audience_unspecified"] = True
        return "给谁看先不定，就当没有这项信息，谁都可能看。"
    if field == "duration":
        collected["duration_seconds"] = DEFAULT_DURATION_SECONDS
        return "时长没定，按 1 分钟。"
    if field == "visual_style":
        return "画面不能替你编。换个能拍的说法再问一次。"
    return "这条片子想达到什么效果，必须你自己说。不说这个，后面没法拍。"


def _next_ask_instruction(collected: dict[str, Any], anchor: str) -> str:
    ban = "问句和选项都禁止「带走」「留下哪一句」「脑子里留下」。"
    if not _objective_settled(collected):
        return (
            f"主题还没记下。题材是「{anchor}」。"
            f"调用 ask_user，field=objective。问句必须原样是「{THEME_QUESTION}」。"
            "只给 3 个选项，从刚才的对话里分析出三个主题、思想或观点。不要写第 4 个。"
            "系统会补上固定的「不确定，后面根据参考材料自动策划」。"
            + ban
        )
    if not _audience_settled(collected):
        lead = "效果已经有了。"
        if collected.get("objective_deferred") and not collected.get("objective"):
            lead = (
                "用户没有指定主题，这一项交给后面的参考材料。"
                "不要再问主题，也不要把「不确定，后面根据参考材料自动策划」记成效果。"
            )
        return (
            f"{lead}现在问给谁看，field=audience。"
            f"选项按「{anchor}」现写 2 到 3 个具体的人，不要写所有人。"
        )
    if not collected.get("duration_seconds"):
        return (
            "给谁看已经处理完。现在问时长，field=duration。"
            "选项必须是「30 秒」「60 秒」「90 秒」「3 分钟」，问句写明最长 3 分钟。"
        )
    return (
        f"时长已经有了。现在问画面怎么拍，field=visual_style。"
        f"按「{anchor}」写 2 到 3 个能拍的方案。不要用电影感、卡通、水墨。"
    )


def mock_turn(state: dict[str, Any], text: str) -> dict[str, Any]:
    """不调用模型，但按系统提示词的顺序推进。一次只问一件事，能点就不让用户空想。"""
    cleaned = text.strip()
    if not cleaned:
        raise ValueError("请先说一句话")
    messages = list(state["messages"])
    collected = dict(state["collected"])
    messages.append({"role": "user", "content": cleaned})

    if state["status"] == "ready":
        messages.append(
            {
                "role": "assistant",
                "content": "已经记下了。要改效果、给谁看、多长或画面，直接说改哪一项。",
            }
        )
        return _pack(messages, collected, None, "ready")

    if state.get("pending_ask"):
        if cleaned == USER_CANCELLED:
            field = str(state["pending_ask"].get("field") or "")
            messages.append({"role": "assistant", "content": _apply_cancel(collected, field)})
            if field == "audience":
                return _ask_duration(messages, collected)
            if field == "duration" or field == "visual_style":
                return _ask_style(messages, collected)
            return _ask_objective(messages, collected, str(collected.get("topic") or ""), again=True)
        return _answer_pending(messages, collected, state["pending_ask"], cleaned)

    if state.get("expecting") == "objective_free":
        if not _acceptable_objective(cleaned, collected):
            example = f"让人能讲出「{collected.get('topic') or '这件事'}」做过的一件事"
            messages.append(
                {
                    "role": "assistant",
                    "content": f"用一句话说这条片子想达到什么效果。例如：{example}",
                }
            )
            return _pack(messages, collected, None, "collecting", expecting="objective_free")
        collected["objective"] = cleaned
        return _ask_audience(messages, collected)

    if not collected.get("topic"):
        collected["topic"] = _topic_from(cleaned)
        return _ask_objective(messages, collected, cleaned)

    return _ask_next(messages, collected)


def parse_duration_seconds(text: str) -> int | None:
    compact = text.replace(" ", "")
    minute = re.search(r"(\d+(?:\.\d+)?)分钟", compact)
    if minute:
        return int(float(minute.group(1)) * 60)
    second = re.search(r"(\d+)秒", compact)
    if second:
        return int(second.group(1))
    fen = re.search(r"(\d+)分", compact)
    if fen:
        return int(fen.group(1)) * 60
    bare = re.fullmatch(r"\d+", compact)
    if bare:
        value = int(compact)
        if value <= 3:
            return value * 60
        return value
    return None


def apply_record_intake(collected: dict[str, Any], arguments: dict[str, Any]) -> str | None:
    """写入模型申报的字段。时长不合法时返回要说给用户的话，并且不写入。"""
    topic = arguments.get("topic")
    if isinstance(topic, str) and topic.strip():
        collected["topic"] = topic.strip()[:80]
    objective = arguments.get("objective")
    if isinstance(objective, str) and objective.strip() == DEFER_OBJECTIVE_LABEL:
        collected["objective"] = None
        collected["objective_deferred"] = True
    elif collected.get("objective_deferred"):
        pass
    elif isinstance(objective, str) and _looks_like_objective(objective.strip()):
        collected["objective"] = objective.strip()
        collected["objective_deferred"] = False
    audience = arguments.get("audience")
    if isinstance(audience, str) and audience.strip():
        collected["audience"] = audience.strip()[:40]
        collected["audience_unspecified"] = False
    if "duration_seconds" not in arguments or arguments.get("duration_seconds") is None:
        return None
    try:
        seconds = int(arguments["duration_seconds"])
    except (TypeError, ValueError):
        return "时长请控制在 3 分钟以内。请用秒数再说一次。"
    if seconds <= 0 or seconds > MAX_DURATION_SECONDS:
        return "时长请控制在 3 分钟以内。超过 180 秒的长度我不会记下。"
    collected["duration_seconds"] = seconds
    return None


def normalize_ask(arguments: dict[str, Any]) -> dict[str, Any] | None:
    question = arguments.get("question")
    options = arguments.get("options")
    field = arguments.get("field")
    if field not in {"objective", "audience", "duration", "visual_style"}:
        return None
    if not isinstance(question, str) or not question.strip():
        return None
    if not isinstance(options, list) or not 2 <= len(options) <= 4:
        return None
    cleaned: list[dict[str, str]] = []
    for index, item in enumerate(options, start=1):
        if not isinstance(item, dict):
            return None
        label = str(item.get("label") or "").strip()
        if len(label) < 4:
            return None
        option_id = str(item.get("id") or f"option-{index}").strip() or f"option-{index}"
        cleaned.append({"id": option_id, "label": label})
    return {"field": field, "question": question.strip(), "options": cleaned}


def missing_fields(collected: dict[str, Any]) -> list[str]:
    missing: list[str] = []
    if not _objective_settled(collected):
        missing.append("制作目标")
    if not _audience_settled(collected):
        missing.append("受众")
    if not collected.get("duration_seconds"):
        missing.append("时长")
    return missing


def source_prompt_from(collected: dict[str, Any]) -> str:
    if collected.get("objective_deferred") and not collected.get("objective"):
        objective_line = DEFERRED_OBJECTIVE_LINE
    else:
        objective_line = f"制作目标：{collected.get('objective') or ''}"
    seconds = collected.get("duration_seconds")
    duration_text = f"{seconds}秒" if seconds else "未定"
    return "\n".join(
        (
            f"主题：{collected.get('topic') or ''}",
            objective_line,
            f"受众：{_audience_line(collected)}",
            f"时长：{duration_text}",
            f"视觉风格：{collected.get('visual_style') or ''}",
        )
    )


PROJECT_NAME_LIMIT = 12
PROJECT_NAME_KEY = "project_name"
PROJECT_NAME_ATTEMPTED_KEY = "project_name_attempted"

_NAME_PREFIX = re.compile(r"^(项目名称|项目名|名称|名字|标题)\s*[:：]\s*")
_NAME_WRAP = "\"'`“”‘’「」『』《》〈〉【】[]（）()<> \t\r\n"
_NAME_TAIL = "。．.，,、；;：:！!？?~～ \t\r\n"


def _first_user_text(messages: list[Any] | None) -> str:
    for item in messages or []:
        if isinstance(item, dict) and item.get("role") == "user":
            text = str(item.get("content") or "").strip()
            if text and text != USER_CANCELLED:
                return text
    return ""


def project_title_from(collected: dict[str, Any]) -> str:
    named = str(collected.get(PROJECT_NAME_KEY) or "").strip()
    if named:
        return named[:255]
    title = str(collected.get("topic") or collected.get("objective") or "未命名项目")
    return title[:255]


def project_naming_inputs(
    collected: dict[str, Any], messages: list[Any] | None
) -> dict[str, Any] | None:
    """前两问都答过、而且这个项目还没起过名时，返回起名要用的内容；否则 None。

    第一问：开场问想做什么内容，回答记在 collected.topic（没记下时用第一条用户消息）。
    第二问：主题/思想/观点，回答记在 collected.objective；点「不确定」记 objective_deferred。
    点「取消回答」被再问一次时，这两项都不会写入，所以不算答过。
    """
    if collected.get(PROJECT_NAME_ATTEMPTED_KEY) or str(
        collected.get(PROJECT_NAME_KEY) or ""
    ).strip():
        return None
    topic = str(collected.get("topic") or "").strip() or _first_user_text(messages)
    if not topic:
        return None
    objective = str(collected.get("objective") or "").strip()
    if objective == DEFER_OBJECTIVE_LABEL:
        objective = ""
    deferred = bool(collected.get("objective_deferred")) and not objective
    if not objective and not deferred:
        return None
    return {"topic": topic[:300], "objective": objective[:300], "deferred": deferred}


def clean_project_name(raw: Any) -> str:
    """只留第一行，去掉「项目名：」前缀和包裹的引号、书名号，超过 12 个字截断。"""
    text = str(raw or "").strip()
    if not text:
        return ""
    lines = [line.strip() for line in text.splitlines() if line.strip()]
    text = lines[0] if lines else ""
    text = _NAME_PREFIX.sub("", text).strip(_NAME_WRAP)
    text = _NAME_PREFIX.sub("", text)
    text = re.sub(r"\s+", "", text)
    while True:
        trimmed = text.strip(_NAME_WRAP).rstrip(_NAME_TAIL)
        if trimmed == text:
            break
        text = trimmed
    return text[:PROJECT_NAME_LIMIT]


def generate_project_name(inputs: dict[str, Any], model: Any) -> str:
    """单独调一次模型起名。失败返回空串，调用方保持原来的标题。"""
    from langchain_core.messages import HumanMessage, SystemMessage

    theme = (
        "用户没有指定，选了「不确定，后面根据参考材料自动策划」。"
        if inputs.get("deferred")
        else str(inputs.get("objective") or "")
    )
    prompt = (
        f"用户想做的内容：{inputs.get('topic') or ''}\n"
        f"用户想表达的主题/思想/观点：{theme}\n\n"
        "请给这个短视频项目起一个名字。"
    )
    system = (
        "你给短视频项目起名。名字要具体、像一个项目名，点出人物、事件或观点，不要空泛。"
        f"不超过 {PROJECT_NAME_LIMIT} 个字。只输出名字本身，不要引号、书名号、标点和解释。"
    )
    try:
        reply = model.invoke([SystemMessage(content=system), HumanMessage(content=prompt)])
    except Exception:
        return ""
    content = getattr(reply, "content", reply)
    if isinstance(content, list):
        content = "".join(
            block.get("text", "")
            for block in content
            if isinstance(block, dict) and block.get("type") == "text"
        )
    return clean_project_name(content)


class IntakeToolClient:
    """real 模式需要的最小工具调用接口。"""

    def complete(self, *, messages: list[dict[str, Any]], tools: list[dict[str, Any]]) -> dict[str, Any]:
        raise NotImplementedError


def _ask_misses_topic(ask: dict[str, Any] | None, topic: str) -> bool:
    """短题材必须出现在问题和选项里，挡掉「学一个方法 / 被戳中」这种万能句。"""
    if not ask or ask.get("field") != "objective":
        return False
    name = topic.strip()
    if not name or len(name) > 12:
        return False
    blob = str(ask.get("question") or "")
    blob += "".join(str(item.get("label") or "") for item in ask.get("options") or [])
    return name not in blob


def _last_ai_text(messages: list[Any]) -> str:
    for item in reversed(messages):
        content = getattr(item, "content", "")
        if getattr(item, "type", "") != "ai":
            continue
        if isinstance(content, str) and content.strip():
            return content.strip()
        if isinstance(content, list):
            parts = [
                block.get("text", "")
                for block in content
                if isinstance(block, dict) and block.get("type") == "text"
            ]
            joined = "".join(parts).strip()
            if joined:
                return joined
    return ""



def _partial_json_string_field(raw: str, field: str) -> str | None:
    """从尚未写完的 JSON 参数里抽出某个字符串字段已经生成的部分。"""
    match = re.search(
        rf'"{re.escape(field)}"\s*:\s*"((?:[^"\\]|\\.)*)',
        raw or "",
    )
    if not match:
        return None
    chunk = match.group(1)
    try:
        return json.loads(f'"{chunk}"')
    except json.JSONDecodeError:
        return chunk.replace('\\"', '"').replace('\\n', '\n').replace('\\\\', '\\')


def _survey_hold_split(buf: str) -> tuple[str, str]:
    """把可能是调研标记开头的尾巴扣住，前面可以安全发给用户。"""
    if not buf:
        return "", ""
    brace = buf.rfind("{")
    if brace >= 0:
        tail = buf[brace:]
        if _SURVEY_JSON.search(tail):
            return hide_survey(buf), ""
        candidates = (
            '{"是否完成需求调研":"true"}',
            '{"是否完成需求调研":"false"}',
            '{"是否完成需求调研": "true"}',
            '{"是否完成需求调研": "false"}',
            '{"是否完成需求调研":"ture"}',
        )
        if any(cand.startswith(tail) for cand in candidates):
            return buf[:brace], tail
        if len(tail) <= 24 and "\n" not in tail and "是否" not in tail:
            return buf[:brace], tail

    prose = "是否完成需求调研"
    prose_idx = buf.rfind(prose)
    if prose_idx >= 0:
        if not (brace >= 0 and brace < prose_idx):
            tail = buf[prose_idx:]
            if _SURVEY_PROSE.search(tail):
                return hide_survey(buf), ""
            return buf[:prose_idx], buf[prose_idx:]
    return buf, ""


class IntakeTokenHandler:
    """把模型正文和 ask_user.question 的增量推给页面。"""

    def __init__(self, on_delta: Callable[[str], None]):
        self._on_delta = on_delta
        self._hold = ""
        self._tool_args: dict[int, str] = {}
        self._tool_names: dict[int, str] = {}
        self._ask_emitted = 0
        self._handler = self._build_handler()

    def _build_handler(self) -> Any:
        from langchain_core.callbacks.base import BaseCallbackHandler

        outer = self

        class _Handler(BaseCallbackHandler):
            raise_error = True

            def on_llm_new_token(self, token, *, chunk=None, **kwargs):  # noqa: ANN001
                outer._on_token(token, chunk)

            def on_llm_end(self, response, **kwargs):  # noqa: ANN001, ARG002
                outer._flush_hold()

        return _Handler()

    @property
    def callback(self) -> Any:
        return self._handler

    def _emit(self, piece: str) -> None:
        if piece:
            self._on_delta(piece)

    def _on_token(self, token: Any, chunk: Any) -> None:
        if chunk is not None:
            message = getattr(chunk, "message", None)
            tool_chunks = getattr(message, "tool_call_chunks", None) or []
            for item in tool_chunks:
                if not isinstance(item, dict):
                    continue
                index = int(item.get("index") or 0)
                name = item.get("name")
                if name:
                    self._tool_names[index] = str(name)
                args = item.get("args")
                if args:
                    self._tool_args[index] = self._tool_args.get(index, "") + str(args)
                if self._tool_names.get(index) == "ask_user":
                    question = _partial_json_string_field(
                        self._tool_args.get(index, ""), "question"
                    )
                    if question and len(question) > self._ask_emitted:
                        self._emit(question[self._ask_emitted :])
                        self._ask_emitted = len(question)

        piece = ""
        if isinstance(token, str):
            piece = token
        elif isinstance(token, list):
            parts: list[str] = []
            for block in token:
                if isinstance(block, str):
                    parts.append(block)
                elif isinstance(block, dict) and block.get("type") == "text":
                    parts.append(str(block.get("text") or ""))
            piece = "".join(parts)
        if not piece and chunk is not None:
            message = getattr(chunk, "message", None)
            content = getattr(message, "content", None)
            if isinstance(content, str):
                piece = content
            elif isinstance(content, list):
                parts = []
                for block in content:
                    if isinstance(block, str):
                        parts.append(block)
                    elif isinstance(block, dict) and block.get("type") == "text":
                        parts.append(str(block.get("text") or ""))
                piece = "".join(parts)
        if piece:
            self._hold += piece
            safe, self._hold = _survey_hold_split(self._hold)
            self._emit(safe)

    def _flush_hold(self) -> None:
        if not self._hold:
            return
        if any(
            cand.startswith(self._hold)
            for cand in (
                '{"是否完成需求调研":"true"}',
                '{"是否完成需求调研":"false"}',
                '{"是否完成需求调研": "true"}',
                '{"是否完成需求调研": "false"}',
                "是否完成需求调研",
            )
        ) or _SURVEY_JSON.search(self._hold) or _SURVEY_PROSE.search(self._hold):
            cleaned = hide_survey(self._hold)
            self._hold = ""
            self._emit(cleaned)
            return
        leftover = self._hold
        self._hold = ""
        self._emit(hide_survey(leftover))


def agent_turn(
    state: dict[str, Any],
    text: str,
    model: Any,
    on_delta: Callable[[str], None] | None = None,
    should_stop: Callable[[], bool] | None = None,
) -> dict[str, Any]:
    """用 LangChain create_agent 跑一轮。工具循环是框架的，不是手写 HTTP。"""
    from langchain.agents import create_agent
    from langchain_core.messages import AIMessage, HumanMessage
    from langchain_core.tools import tool

    cleaned = text.strip()
    if not cleaned:
        raise ValueError("请先说一句话")
    messages = list(state["messages"])
    collected = dict(state["collected"])
    messages.append({"role": "user", "content": cleaned})

    declined = cleaned == USER_CANCELLED
    if state.get("pending_ask") and declined:
        field = str(state["pending_ask"].get("field") or "")
        messages.append({"role": "assistant", "content": _apply_cancel(collected, field)})
    elif state.get("pending_ask"):
        answered = _answer_pending(
            messages, collected, state["pending_ask"], cleaned, script_next=False
        )
        if answered["status"] != "collecting" or answered.get("expecting") == "objective_free":
            return answered
        messages = answered["messages"]
        collected = answered["collected"]

    box: dict[str, Any] = {"ask": None, "warning": None}

    @tool
    def record_intake(
        topic: str = "",
        objective: str = "",
        audience: str = "",
        duration_seconds: int | None = None,
    ) -> str:
        """记下已经说清楚的主题、片子想达到的效果、给谁看或时长秒数。没说清的字段留空，不要替用户编效果。"""
        warning = apply_record_intake(
            collected,
            {
                "topic": topic,
                "objective": objective,
                "audience": audience,
                "duration_seconds": duration_seconds,
            },
        )
        if warning:
            box["warning"] = warning
            return warning
        return "已记下。"

    @tool
    def ask_user(field: str, question: str, options: list[AskOption]) -> str:
        """把当前这一问做成可点的选项。field 只能是 objective、audience、duration、visual_style。"""
        ask = normalize_ask(
            {
                "field": field,
                "question": question,
                "options": [item.model_dump() for item in options],
            }
        )
        if ask is None:
            return "ask_user 需要 field、问题和 2 到 4 个选项。"
        canned = _canned_question(ask["question"], ask["options"])
        if canned:
            return canned
        if not _ask_field_ready(ask["field"], collected):
            return _ask_blocked_reason(ask["field"], collected)
        box["ask"] = _with_defer_option(ask)
        return "选项已交给用户。不要再调用工具。"

    system = _system_prompt(collected)
    agent = create_agent(model, [record_intake, ask_user], system_prompt=system)
    history = []
    for item in messages:
        if item["role"] == "user":
            history.append(HumanMessage(content=item["content"]))
        elif item["role"] == "assistant":
            history.append(AIMessage(content=item["content"]))
    def ensure_running() -> None:
        if should_stop is not None and should_stop():
            raise IntakeStopped()

    invoke_config: dict[str, Any] = {}
    if on_delta is not None:
        stream_handler = IntakeTokenHandler(on_delta)
        invoke_config["callbacks"] = [stream_handler.callback]
    ensure_running()
    result = agent.invoke({"messages": history}, config=invoke_config or None)
    spoken = _last_ai_text(result.get("messages") or [])
    anchor = str(collected.get("topic") or cleaned).strip()
    ensure_running()
    if (
        box["warning"] is None
        and not (not missing_fields(collected) and collected.get("visual_style"))
        and (box["ask"] is None or _ask_misses_topic(box["ask"], anchor))
    ):
        box["ask"] = None
        followup = list(result.get("messages") or history)
        followup.append(HumanMessage(content=_next_ask_instruction(collected, anchor)))
        ensure_running()
        result = agent.invoke({"messages": followup}, config=invoke_config or None)
        spoken = _last_ai_text(result.get("messages") or []) or spoken

    final_answer = spoken or ""
    if box["ask"] is not None:
        final_answer += "\n" + str(box["ask"].get("question") or "")
    done = read_survey(final_answer) is True
    if done:
        messages.append(
            {
                "role": "assistant",
                "content": hide_survey(spoken) or _ready_text(collected),
            }
        )
        return _pack(messages, collected, None, "ready")
    if box["warning"] and box["ask"] is None:
        messages.append({"role": "assistant", "content": hide_survey(box["warning"])})
        return _pack(messages, collected, None, "collecting")
    if box["ask"] is not None:
        messages.append({"role": "assistant", "content": hide_survey(box["ask"]["question"])})
        return _pack(messages, collected, box["ask"], "awaiting_choice")
    messages.append(
        {
            "role": "assistant",
            "content": hide_survey(spoken)
            or "我没接住这句。用一句话说这条片子想达到什么效果。",
        }
    )
    return _pack(messages, collected, None, "collecting")


def real_turn(state: dict[str, Any], text: str, client: IntakeToolClient) -> dict[str, Any]:
    cleaned = text.strip()
    if not cleaned:
        raise ValueError("请先说一句话")
    messages = list(state["messages"])
    collected = dict(state["collected"])
    messages.append({"role": "user", "content": cleaned})

    if state.get("pending_ask") and cleaned == USER_CANCELLED:
        field = str(state["pending_ask"].get("field") or "")
        messages.append({"role": "assistant", "content": _apply_cancel(collected, field)})
    elif state.get("pending_ask"):
        answered = _answer_pending(
            messages, collected, state["pending_ask"], cleaned, script_next=False
        )
        if answered["status"] != "collecting" or answered.get("expecting") == "objective_free":
            return answered
        messages = answered["messages"]
        collected = answered["collected"]

    conversation: list[dict[str, Any]] = [
        {"role": "system", "content": INTAKE_SYSTEM_PROMPT},
        {
            "role": "system",
            "content": "目前已记下的字段：" + json.dumps(collected, ensure_ascii=False),
        },
    ]
    if collected.get("survey_remind"):
        conversation.append({"role": "system", "content": SURVEY_REMINDER})
    conversation.extend({"role": item["role"], "content": item["content"]} for item in messages)
    pending_ask = None
    status = "collecting"
    for _ in range(3):
        message = client.complete(messages=conversation, tools=INTAKE_TOOLS)
        tool_calls = message.get("tool_calls") or []
        content = message.get("content")
        if isinstance(content, str) and content.strip() and not tool_calls:
            messages.append({"role": "assistant", "content": content.strip()})
            status = "ready" if read_survey(content) is True else "collecting"
            return _pack(messages, collected, None, status)
        if not tool_calls:
            break
        conversation.append(message)
        for call in tool_calls:
            name = call.get("function", {}).get("name")
            raw_arguments = call.get("function", {}).get("arguments") or "{}"
            if isinstance(raw_arguments, dict):
                arguments = raw_arguments
            else:
                try:
                    arguments = json.loads(raw_arguments)
                except json.JSONDecodeError:
                    arguments = {}
            if not isinstance(arguments, dict):
                arguments = {}
            if name == "record_intake":
                warning = apply_record_intake(collected, arguments)
                result = warning or "已记下。"
                if warning:
                    messages.append({"role": "assistant", "content": warning})
                    return _pack(messages, collected, None, "collecting")
            elif name == "ask_user":
                ask = normalize_ask(arguments)
                canned = _canned_question(ask["question"], ask["options"]) if ask else None
                if ask is None:
                    result = "ask_user 需要 field、问题和 2 到 4 个选项。"
                elif canned:
                    result = canned
                elif not _ask_field_ready(ask["field"], collected):
                    result = _ask_blocked_reason(ask["field"], collected)
                    messages.append({"role": "assistant", "content": result})
                    return _pack(messages, collected, None, "collecting")
                else:
                    ask = _with_defer_option(ask)
                    messages.append({"role": "assistant", "content": ask["question"]})
                    return _pack(messages, collected, ask, "awaiting_choice")
            else:
                result = "未知工具。"
            conversation.append(
                {
                    "role": "tool",
                    "tool_call_id": call.get("id") or name,
                    "content": result,
                }
            )
        status = "collecting"
        pending_ask = None
    messages.append(
        {
            "role": "assistant",
            "content": "我没接住这句。用一句话说这条片子想达到什么效果。",
        }
    )
    return _pack(messages, collected, None, "collecting")


SURVEY_REMINDER = (
    '请记得根据实际情况输出JSON{"是否完成需求调研":"true"}'
    '或者{"是否完成需求调研":"false"}'
)
_SURVEY_JSON = re.compile(r"\{[^{}]*是否完成需求调研[^{}]*\}")
_SURVEY_PROSE = re.compile(r"是否完成需求调研\s*[:：]\s*[是否]")
_SURVEY_TRUE = {"true", "ture", "是", "yes", "1"}


def _system_prompt(collected: dict[str, Any]) -> str:
    system = INTAKE_SYSTEM_PROMPT + "\n\n目前已记下的字段：" + json.dumps(
        collected, ensure_ascii=False
    )
    if collected.get("survey_remind"):
        system += "\n" + SURVEY_REMINDER
    return system


def read_survey(text: str) -> bool | None:
    """最终回答里的字段。没有这个字段就返回 None，调用方按否处理。"""
    if not text:
        return None
    for match in _SURVEY_JSON.finditer(text):
        raw = match.group(0)
        try:
            payload = json.loads(raw)
        except json.JSONDecodeError:
            payload = None
        value = payload.get("是否完成需求调研") if isinstance(payload, dict) else None
        if value is None:
            loose = re.search(r"是否完成需求调研[\"'\s:：]*([A-Za-z是否]+)", raw)
            value = loose.group(1) if loose else None
        if value is None:
            continue
        return str(value).strip().lower() in _SURVEY_TRUE
    prose = list(_SURVEY_PROSE.finditer(text))
    if not prose:
        return None
    return "是" in prose[-1].group(0)


def hide_survey(text: str) -> str:
    """这个字段只给运行时看，不能留在给用户看的句子里。"""
    cleaned = _SURVEY_JSON.sub("", text or "")
    cleaned = _SURVEY_PROSE.sub("", cleaned)
    cleaned = re.sub(r"[ \t]+\n", "\n", cleaned)
    cleaned = re.sub(r"\n{3,}", "\n\n", cleaned).strip()
    return cleaned


def strip_survey_messages(messages: list[dict[str, Any]]) -> list[dict[str, Any]]:
    stripped: list[dict[str, Any]] = []
    for item in messages:
        copied = dict(item)
        if copied.get("role") == "assistant":
            copied["content"] = hide_survey(str(copied.get("content") or ""))
        stripped.append(copied)
    return stripped


def reopen_survey(state: dict[str, Any]) -> dict[str, Any]:
    """继续沟通。运行时把完成标记改回否，不调用模型，也不把标记写进对话。"""
    if state.get("status") != "ready":
        raise ValueError("需求还没到确认这一步")
    collected = dict(state["collected"])
    collected["survey_open"] = True
    messages = [dict(item) for item in state["messages"]]
    return _pack(messages, collected, None, "collecting")


def _pack(
    messages: list[dict[str, str]],
    collected: dict[str, Any],
    pending_ask: dict[str, Any] | None,
    status: str,
    *,
    expecting: str | None = None,
) -> dict[str, Any]:
    done = status == "ready"
    collected["survey_done"] = done
    collected["survey_remind"] = not done
    return {
        "messages": strip_survey_messages(messages),
        "collected": collected,
        "pending_ask": pending_ask,
        "status": status,
        "expecting": expecting,
        "survey_done": done,
    }


def _looks_like_objective(text: str) -> bool:
    return len(text.strip()) >= 12 and any(cue in text for cue in _OBJECTIVE_CUES)


def _topic_from(text: str) -> str:
    titled = re.search(r"《([^》]{1,40})》", text)
    if titled:
        return titled.group(1)
    stripped = text.strip()
    if len(stripped) <= 18 and not _looks_like_objective(stripped):
        return stripped
    named = re.search(r"([\u4e00-\u9fff]{2,4})(?:被|在)", stripped)
    if named and named.group(1) not in {"小朋友", "孩子", "儿童", "观众", "家长"}:
        return named.group(1)
    return stripped[:18]


def _clip(text: str) -> str:
    compact = re.sub(r"\s+", "", text).strip("，。！？、")
    return compact[:18] or "这件事"


def _match_option(options: list[dict[str, str]], text: str) -> dict[str, str] | None:
    folded = text.strip()
    for option in options:
        if folded == option["id"] or folded == option["label"]:
            return option
    if len(folded) < 4:
        return None
    for option in options:
        if option.get("id") == DEFER_OBJECTIVE_ID:
            continue
        if folded in option["label"]:
            return option
    return None


def _ready_text(collected: dict[str, Any]) -> str:
    audience = collected.get("audience") or "谁都可能看，这项先不定"
    if collected.get("objective_deferred") and not collected.get("objective"):
        effect = "主题先不定，写脚本时按参考材料定一个目的。"
    else:
        effect = f"这条片子要达到的效果是：{collected.get('objective')}。"
    return (
        "就按这个做。"
        f"{effect}"
        f"给{audience}看。"
        f"长度 {collected.get('duration_seconds')} 秒，不超过 3 分钟。"
        f"画面按这个拍：{collected.get('visual_style')}。"
    )


def _theme_options(collected: dict[str, Any], source: str) -> list[dict[str, str]]:
    topic = str(collected.get("topic") or "这件事")
    options: list[dict[str, str]] = []
    if _looks_like_objective(source):
        options.append({"id": "heard", "label": source.strip()[:80]})
    options.extend(
        [
            {"id": "done", "label": f"把「{topic}」做成过的一件事讲成一个观点"},
            {"id": "relate", "label": f"「{topic}」里值得站住的一个看法"},
            {"id": "stand", "label": f"围绕「{topic}」说出你站得住的一个主张"},
        ]
    )
    seen: list[str] = []
    unique: list[dict[str, str]] = []
    for item in options:
        if item["label"] in seen:
            continue
        seen.append(item["label"])
        unique.append(item)
    return unique[:3]


def _with_defer_option(ask: dict[str, Any]) -> dict[str, Any]:
    """主题这一问固定问法。三个选项来自对话，第四个是固定的「先不定」。"""
    if ask.get("field") != "objective":
        return ask
    options: list[dict[str, str]] = []
    for item in ask.get("options") or []:
        if item.get("id") == DEFER_OBJECTIVE_ID or item.get("label") == DEFER_OBJECTIVE_LABEL:
            continue
        options.append(item)
        if len(options) == 3:
            break
    options.append({"id": DEFER_OBJECTIVE_ID, "label": DEFER_OBJECTIVE_LABEL})
    return {"field": "objective", "question": THEME_QUESTION, "options": options}


def _ask_objective(
    messages: list[dict[str, str]],
    collected: dict[str, Any],
    source: str,
    *,
    again: bool = False,
) -> dict[str, Any]:
    del again
    ask = _with_defer_option(
        {
            "field": "objective",
            "question": THEME_QUESTION,
            "options": _theme_options(collected, source),
        }
    )
    messages.append({"role": "assistant", "content": ask["question"]})
    return _pack(messages, collected, ask, "awaiting_choice")


def _ask_audience(messages: list[dict[str, str]], collected: dict[str, Any]) -> dict[str, Any]:
    ask = {
        "field": "audience",
        "question": "这条给谁看？",
        "options": build_audience_options(collected),
    }
    messages.append({"role": "assistant", "content": ask["question"]})
    return _pack(messages, collected, ask, "awaiting_choice")


def _ask_duration(messages: list[dict[str, str]], collected: dict[str, Any]) -> dict[str, Any]:
    ask = {
        "field": "duration",
        "question": "这条多长？最长 3 分钟。",
        "options": duration_options(),
    }
    messages.append({"role": "assistant", "content": ask["question"]})
    return _pack(messages, collected, ask, "awaiting_choice")


def _ask_style(messages: list[dict[str, str]], collected: dict[str, Any]) -> dict[str, Any]:
    ask = {
        "field": "visual_style",
        "question": "画面怎么拍？",
        "options": build_style_options(collected),
    }
    messages.append({"role": "assistant", "content": ask["question"]})
    return _pack(messages, collected, ask, "awaiting_choice")


def _ask_next(messages: list[dict[str, str]], collected: dict[str, Any]) -> dict[str, Any]:
    if not _objective_settled(collected):
        return _ask_objective(messages, collected, str(collected.get("topic") or ""))
    if not collected.get("audience"):
        return _ask_audience(messages, collected)
    if not collected.get("duration_seconds"):
        return _ask_duration(messages, collected)
    return _ask_style(messages, collected)


def _answer_pending(
    messages: list[dict[str, str]],
    collected: dict[str, Any],
    ask: dict[str, Any],
    cleaned: str,
    *,
    script_next: bool = True,
) -> dict[str, Any]:
    choice = _match_option(ask.get("options") or [], cleaned)
    if choice is not None and choice["id"] == "edit":
        example = ask["options"][0]["label"]
        messages.append(
            {
                "role": "assistant",
                "content": f"那你用一句话说这条片子想达到什么效果。例如：{example}",
            }
        )
        return _pack(messages, collected, None, "collecting", expecting="objective_free")

    value = choice["label"] if choice is not None else cleaned
    field = ask.get("field")
    if field == "objective":
        if _is_defer_choice(choice, value):
            collected["objective"] = None
            collected["objective_deferred"] = True
            if not script_next:
                return _pack(messages, collected, None, "collecting")
            return _ask_audience(messages, collected)
        if not _acceptable_objective(value, collected):
            messages.append(
                {
                    "role": "assistant",
                    "content": "这句还看不出这条片子想达到什么效果。可以点上面一条，或打一句完整的。",
                }
            )
            return _pack(messages, collected, ask, "awaiting_choice")
        collected["objective"] = value
        collected["objective_deferred"] = False
        if not script_next:
            return _pack(messages, collected, None, "collecting")
        return _ask_audience(messages, collected)
    if field == "audience":
        if len(value.strip()) < 2:
            messages.append({"role": "assistant", "content": "这条给谁看？点上面一个，或直接打一群人。"})
            return _pack(messages, collected, ask, "awaiting_choice")
        collected["audience"] = value.strip()[:40]
        collected["audience_unspecified"] = False
        if not script_next:
            return _pack(messages, collected, None, "collecting")
        return _ask_duration(messages, collected)
    if field == "duration":
        seconds = _seconds_from_choice(choice, value)
        if seconds is None:
            messages.append(
                {
                    "role": "assistant",
                    "content": "可以点上面的一个，或打 60 秒、2 分钟这种。最长 3 分钟。",
                }
            )
            return _pack(messages, collected, ask, "awaiting_choice")
        if seconds <= 0:
            messages.append(
                {
                    "role": "assistant",
                    "content": "长度要大于 0 秒，最长 3 分钟。",
                }
            )
            return _pack(messages, collected, ask, "awaiting_choice")
        if seconds > MAX_DURATION_SECONDS:
            messages.append(
                {
                    "role": "assistant",
                    "content": f"你说的大约 {seconds} 秒，超过了 3 分钟。请改到 3 分钟以内。",
                }
            )
            return _pack(messages, collected, ask, "awaiting_choice")
        collected["duration_seconds"] = seconds
        if not script_next:
            return _pack(messages, collected, None, "collecting")
        return _ask_style(messages, collected)
    if field == "visual_style":
        if len(value.strip()) < 4:
            messages.append({"role": "assistant", "content": "画面怎么拍？点上面一条，或直接打一句能拿去拍的话。"})
            return _pack(messages, collected, ask, "awaiting_choice")
        collected["visual_style"] = value.strip()
        messages.append({"role": "assistant", "content": _ready_text(collected)})
        return _pack(messages, collected, None, "ready")
    messages.append({"role": "assistant", "content": "我没接住这句。请再选一次，或在下面直接打。"})
    return _pack(messages, collected, ask, "awaiting_choice")


def _seconds_from_choice(choice: dict[str, str] | None, text: str) -> int | None:
    if choice is not None and str(choice.get("id") or "").isdigit():
        return int(choice["id"])
    return parse_duration_seconds(text)


def _acceptable_objective(text: str, collected: dict[str, Any]) -> bool:
    cleaned = text.strip()
    topic = str(collected.get("topic") or "").strip()
    if not cleaned:
        return False
    if cleaned == topic and not _looks_like_objective(cleaned):
        return False
    return _looks_like_objective(cleaned) or len(cleaned) >= 8


def _objective_settled(collected: dict[str, Any]) -> bool:
    if collected.get("objective"):
        return True
    return bool(collected.get("objective_deferred"))


def _is_defer_choice(choice: dict[str, str] | None, value: str) -> bool:
    if choice is not None and (
        choice.get("id") == DEFER_OBJECTIVE_ID or choice.get("label") == DEFER_OBJECTIVE_LABEL
    ):
        return True
    return value.strip() == DEFER_OBJECTIVE_LABEL


def _ask_blocked_reason(field: str, collected: dict[str, Any]) -> str:
    if field == "objective" and _objective_settled(collected):
        return "主题这一问已经处理完。不要再问主题，去问还没问的下一项。"
    return "这一问还早。先让用户自己说这条片子想表达的主题、思想或观点。"


def _ask_field_ready(field: str, collected: dict[str, Any]) -> bool:
    settled = _objective_settled(collected)
    if field == "objective":
        return not settled
    if field == "audience":
        return settled
    if field == "duration":
        return bool(settled and _audience_settled(collected))
    if field == "visual_style":
        return not missing_fields(collected)
    return False


def assert_prompt_contract() -> None:
    """给测试用：系统提示词必须带上制作约束和 ask_user。"""
    if "制作目标" not in INTAKE_SYSTEM_PROMPT:
        raise RuntimeError("系统提示词缺少制作目标")
    if "3 分钟" not in INTAKE_SYSTEM_PROMPT:
        raise RuntimeError("系统提示词缺少时长上限")
    if "ask_user" not in INTAKE_SYSTEM_PROMPT:
        raise RuntimeError("系统提示词没有要求使用 ask_user")
    if ASK_USER_TOOL["function"]["name"] != "ask_user":
        raise RuntimeError("ask_user 工具名不对")
    if not isinstance(ContentLLMProvider, type):
        return
