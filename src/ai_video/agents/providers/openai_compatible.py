"""OpenAI Chat Completions 兼容的内容 Provider。"""

import json
import time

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
        retry_backoff: float = 0.1,
    ) -> None:
        if not api_key.strip():
            raise ValueError("CONTENT_LLM_API_KEY 未配置，无法使用 real 模式")
        self._api_key = api_key
        self._base_url = base_url.rstrip("/")
        self._model = model
        self._transport = transport
        self._timeout = timeout
        self._retry_backoff = retry_backoff

    def _post_with_retry(self, messages: list[dict[str, str]]) -> httpx.Response:
        last_error: httpx.TimeoutException | httpx.HTTPStatusError | None = None
        for attempt in range(2):
            try:
                with httpx.Client(
                    transport=self._transport,
                    timeout=self._timeout,
                ) as client:
                    response = client.post(
                        f"{self._base_url}/chat/completions",
                        headers={
                            "Authorization": f"Bearer {self._api_key}"
                        },
                        json={
                            "model": self._model,
                            "messages": messages,
                            "response_format": {"type": "json_object"},
                        },
                    )
                    response.raise_for_status()
                return response
            except httpx.TimeoutException as exc:
                last_error = exc
            except httpx.HTTPStatusError as exc:
                if exc.response.status_code < 500:
                    raise
                last_error = exc

            if attempt == 0:
                time.sleep(self._retry_backoff)

        assert last_error is not None
        raise last_error

    def complete(
        self,
        *,
        messages: list[dict],
        tools: list[dict] | None = None,
    ) -> dict:
        """带工具的一轮对话。返回模型的 message 对象。"""
        body: dict = {"model": self._model, "messages": messages, "temperature": 0.4}
        if tools:
            body["tools"] = tools
        last_error: httpx.TimeoutException | httpx.HTTPStatusError | None = None
        for attempt in range(2):
            try:
                with httpx.Client(
                    transport=self._transport,
                    timeout=self._timeout,
                ) as client:
                    response = client.post(
                        f"{self._base_url}/chat/completions",
                        headers={"Authorization": f"Bearer {self._api_key}"},
                        json=body,
                    )
                    response.raise_for_status()
                message = response.json()["choices"][0]["message"]
                if not isinstance(message, dict):
                    raise TypeError("模型 message 必须是对象")
                return message
            except httpx.TimeoutException as exc:
                last_error = exc
            except httpx.HTTPStatusError as exc:
                if exc.response.status_code < 500:
                    raise
                last_error = exc
            except (KeyError, TypeError, json.JSONDecodeError) as exc:
                raise ValueError("模型没有返回可用的 message") from exc
            if attempt == 0 and last_error is not None:
                time.sleep(self._retry_backoff)
        assert last_error is not None
        raise last_error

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
            response = self._post_with_retry(messages)

            try:
                content = response.json()["choices"][0]["message"]["content"]
                result = json.loads(content)
                if not isinstance(result, dict):
                    raise TypeError("模型响应必须是 JSON 对象")
                return result
            except (json.JSONDecodeError, TypeError, KeyError) as exc:
                last_error = exc

        raise ValueError("模型连续两次未返回有效 JSON 对象") from last_error

