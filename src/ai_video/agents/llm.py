"""文本模型。与隔壁项目一样：千问优先，走 LangChain 的 ChatOpenAI。"""

from langchain_openai import ChatOpenAI

from ai_video.config import get_settings


def get_llm(*, streaming: bool = False) -> ChatOpenAI:
    settings = get_settings()
    kwargs: dict = {
        "temperature": 0.4,
        "timeout": 90,
    }
    if streaming:
        kwargs["streaming"] = True
    if settings.qwen_api_key:
        return ChatOpenAI(
            model=settings.text_model or "qwen3.8-flash",
            api_key=settings.qwen_api_key,
            base_url=settings.qwen_base_url,
            **kwargs,
        )
    if settings.content_llm_api_key:
        return ChatOpenAI(
            model=settings.content_llm_model,
            api_key=settings.content_llm_api_key,
            base_url=settings.content_llm_base_url,
            **kwargs,
        )
    raise RuntimeError("没有可用的文本模型。请在 .env 里填 QWEN_API_KEY。")
