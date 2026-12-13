"""资料检索。查询规划用 LangChain，联网检索用千问 Responses API 的 web_search。

这一跳和隔壁项目相同：web_search 不在 Chat Completions 里，ChatOpenAI 的 bind_tools 调不到它。
"""

from __future__ import annotations

import httpx
from langchain_core.messages import HumanMessage, SystemMessage
from pydantic import BaseModel, Field

from ai_video.agents.llm import get_llm
from ai_video.config import get_settings
from ai_video.workflow.research_progress import publish_research_note

MAX_SOURCES = 12
QUERY_SYSTEM = """你在为一条短视频准备资料。根据需求写出 2 到 4 条中文搜索查询。
要求：互相补充，覆盖事实、背景和具体细节；查询要短，能直接丢进搜索引擎；不要写问句套话。"""


class _QueryPlan(BaseModel):
    queries: list[str] = Field(min_length=2, max_length=4, description="2 到 4 条互相补充的搜索查询")


def research_topic(*, source_prompt: str, revision_note: str | None = None) -> dict:
    """搜资料并收成内容工作流要求的 ResearchOut。"""
    publish_research_note("开始联网搜索")
    queries = _plan_queries(source_prompt, revision_note)
    found = _collect_qwen(queries)
    sources = _merge(found)
    if not sources:
        raise RuntimeError("没有搜到可用资料")
    facts = [item["snippet"] for item in sources if item["snippet"]]
    return {
        "schema_version": "1",
        "source_prompt": source_prompt,
        "revision_note": revision_note,
        "key_points": [item["title"] for item in sources],
        "sources": sources,
        "facts": facts or [item["title"] for item in sources],
        "inferences": [],
    }


def _plan_queries(source_prompt: str, revision_note: str | None) -> list[str]:
    note = f"\n要修正的地方：{revision_note}" if revision_note else ""
    plan = get_llm().with_structured_output(_QueryPlan).invoke(
        [
            SystemMessage(content=QUERY_SYSTEM),
            HumanMessage(content=f"需求：{source_prompt}{note}"),
        ]
    )
    parsed = plan if isinstance(plan, _QueryPlan) else _QueryPlan.model_validate(plan)
    seen: list[str] = []
    for query in parsed.queries:
        text = query.strip()
        if text and text not in seen:
            seen.append(text)
    return seen[:4] or [source_prompt.strip()[:40] or "短视频"]


def _collect_qwen(queries: list[str]) -> list[tuple[str, dict]]:
    settings = get_settings()
    if not settings.qwen_api_key:
        raise RuntimeError("没有可用的检索后端。请在 .env 里填 QWEN_API_KEY。")
    found: list[tuple[str, dict]] = []
    url = f"{settings.qwen_base_url.rstrip('/')}/responses"
    for query in queries:
        publish_research_note(f"开始联网搜索，关键字：{query}", _merge(found))
        body = {
            "model": settings.text_model or "qwen3.8-flash",
            "input": (
                f"搜索并整理资料：{query}\n"
                "请严格按下面的 Markdown 输出，不要写别的：\n"
                "每一条资料一行，格式为 `- 标题 || 一句话摘要`，"
                "标题要能看出这是哪篇内容（不要用数字文件名或域名），"
                "摘要 30 到 60 字，只列你实际检索到的来源，最多 6 条。"
            ),
            "tools": [{"type": "web_search"}],
        }
        response = _post(url, settings.qwen_api_key, body)
        links = [str(item.get("url") or "").strip() for item in _qwen_sources(response)]
        links = [link for link in links if link]
        described = _parse_descriptions(_qwen_answer(response))
        for index, link in enumerate(links):
            title, snippet = described[index] if index < len(described) else ("", "")
            found.append(
                (
                    query,
                    {
                        "url": link,
                        "title": title or _title_from_url(link),
                        "snippet": snippet,
                    },
                )
            )
        publish_research_note(
            f"搜索结果{len(found)}条已返回", _merge(found)
        )
    return found


def _parse_descriptions(answer: str) -> list[tuple[str, str]]:
    items: list[tuple[str, str]] = []
    for raw in (answer or "").splitlines():
        line = raw.strip().lstrip("-*").strip()
        if "||" not in line:
            continue
        title, _, snippet = line.partition("||")
        title = title.strip().strip("`").strip()
        snippet = snippet.strip().strip("`").strip()
        if title:
            items.append((title[:80], snippet[:400]))
    return items


def _post(url: str, api_key: str, body: dict) -> dict:
    try:
        response = httpx.post(
            url,
            headers={"Authorization": f"Bearer {api_key}", "Content-Type": "application/json"},
            json=body,
            timeout=180,
        )
    except httpx.HTTPError as exc:
        raise RuntimeError(f"检索请求失败：{exc.__class__.__name__}") from exc
    if response.status_code >= 400:
        text = " ".join(response.text.split())[:300]
        raise RuntimeError(f"检索 HTTP {response.status_code}: {text}")
    data = response.json()
    if not isinstance(data, dict):
        raise RuntimeError("检索接口返回的不是对象")
    error = data.get("error")
    if error:
        message = error.get("message") if isinstance(error, dict) else str(error)
        raise RuntimeError(f"检索接口报错：{message}")
    return data


def _qwen_answer(response: dict) -> str:
    text = response.get("output_text")
    if isinstance(text, str) and text.strip():
        return text.strip()
    parts: list[str] = []
    for item in response.get("output") or []:
        if not isinstance(item, dict) or item.get("type") != "message":
            continue
        for block in item.get("content") or []:
            if isinstance(block, dict) and isinstance(block.get("text"), str):
                parts.append(block["text"])
    return "\n".join(parts).strip()


def _qwen_sources(response: dict) -> list[dict]:
    sources: list[dict] = []
    for item in response.get("output") or []:
        if not isinstance(item, dict) or item.get("type") != "web_search_call":
            continue
        action = item.get("action")
        if not isinstance(action, dict):
            continue
        for source in action.get("sources") or []:
            if isinstance(source, dict):
                sources.append(source)
            elif isinstance(source, str):
                sources.append({"url": source})
    return sources


def _title_from_url(url: str) -> str:
    from urllib.parse import unquote, urlparse

    parsed = urlparse(url)
    segment = unquote(parsed.path.rstrip("/").rsplit("/", 1)[-1]).replace("_", " ").replace("-", " ").strip()
    if segment and not segment.isdigit():
        return segment[:80]
    return parsed.netloc or url[:80]


def _merge(found: list[tuple[str, dict]]) -> list[dict]:
    best: dict[str, tuple[str, dict]] = {}
    for query, item in found:
        url = str(item.get("url") or "").strip()
        if not url or url in best:
            continue
        best[url] = (query, item)
    sources: list[dict] = []
    for query, item in list(best.values())[:MAX_SOURCES]:
        sources.append(
            {
                "title": str(item.get("title") or "未命名资料").strip()[:80],
                "url": str(item.get("url") or "").strip(),
                "snippet": str(item.get("snippet") or "").strip()[:400],
                "query": query,
            }
        )
    return sources
