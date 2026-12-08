"""确定性的本地内容 Provider。"""

import json
from typing import Any

from ai_video.agents.mock_runtime import build_for_role


class MockContentLLMProvider:
    """使用固定 fixture 实现内容生成。"""

    def generate_json(
        self,
        *,
        system: str,
        user: str,
        schema_name: str,
    ) -> dict:
        del system
        payload: dict[str, Any] = json.loads(user)
        upstream_artifacts = payload.get("upstream_artifacts", [])
        return build_for_role(
            schema_name,
            source_prompt=str(payload["source_prompt"]),
            upstream={"artifacts": upstream_artifacts},
            revision_note=payload.get("revision_note"),
        )

