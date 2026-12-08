# Slice B 最终审查修复报告

## 修复结果

- 驳回重做改为仅失效 Graph State 中从 `redo_from` 起的显式 Artifact ID，并继续校验项目与内容角色范围；其他运行已批准的同类型产物不会被修改。
- 内容运行时把 Pydantic `model_json_schema()` 的完整 JSON Schema 写入模型提示，明确必填字段与结构约束。
- 工作流从 `Project` 读取 `target_duration`、`aspect_ratio`、`language`、`resolution`、`frame_rate`，通过 `upstream.project` 传给内容链及 mock provider。
- OpenAI 兼容 Provider 对 timeout 与 5xx 增加一次短退避重试；原有 JSON 解析重试和运行时 Schema 校验重试保持独立。

## 回归覆盖

- 当前运行重做时，旧运行的 approved Artifact 保持 approved。
- 模型提示包含真实 JSON Schema，用户载荷包含完整项目约束。
- timeout 与 5xx 均只重试一次后成功。
- 工作流节点生成的 mock 创意简报反映项目约束。

## 验证

- `.venv/Scripts/python.exe -m pytest -q`
- 结果：57 项全部通过。
- IDE lint：无错误。
- `git diff --check`：通过。
