"""内容 LLM Provider 的公共接口。"""

from typing import Protocol


class ContentLLMProvider(Protocol):
    """内容 Agent 所需的最小模型调用接口。"""

    def generate_json(
        self,
        *,
        system: str,
        user: str,
        schema_name: str,
    ) -> dict:
        """生成一个 JSON 对象。"""

