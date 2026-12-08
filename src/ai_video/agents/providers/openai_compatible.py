"""OpenAI Chat Completions 兼容的内容 Provider。"""

import json

import httpx


class OpenAICompatibleProvider:
    """通过 OpenAI 兼容接口生成 JSON 对象。"""

    def __init__(
        self,
        *,
        api_key: str,
        base_url: str,
        model: str,
        transport: httpx.BaseTransport | None = None,
        timeout: float = 30.0,
    ) -> None:
        if not api_key.strip():
            raise ValueError("CONTENT_LLM_API_KEY 未配置，无法使用 real 模式")
        self._api_key = api_key
        self._base_url = base_url.rstrip("/")
        self._model = model
        self._transport = transport
        self._timeout = timeout

    def generate_json(
        self,
        *,
        system: str,
        user: str,
        schema_name: str,
    ) -> dict:
        messages = [
            {"role": "system", "content": system},
            {"role": "user", "content": user},
        ]
        last_error: (json.JSONDecodeError | TypeError | KeyError) | None = None

        for attempt in range(2):
            if attempt:
                messages.append(
                    {
                        "role": "system",
                        "content": (
                            "上次响应不是有效的 JSON 对象。"
                            f"请仅返回符合 {schema_name} 的 JSON 对象。"
                        ),
                    }
                )
            with httpx.Client(
                transport=self._transport,
                timeout=self._timeout,
            ) as client:
                response = client.post(
                    f"{self._base_url}/chat/completions",
                    headers={"Authorization": f"Bearer {self._api_key}"},
                    json={
                        "model": self._model,
                        "messages": messages,
                        "response_format": {"type": "json_object"},
                    },
                )
                response.raise_for_status()

            try:
                content = response.json()["choices"][0]["message"]["content"]
                result = json.loads(content)
                if not isinstance(result, dict):
                    raise TypeError("模型响应必须是 JSON 对象")
                return result
            except (json.JSONDecodeError, TypeError, KeyError) as exc:
                last_error = exc

        raise ValueError("模型连续两次未返回有效 JSON 对象") from last_error

