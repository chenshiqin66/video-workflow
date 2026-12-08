# 任务 3 报告：FastAPI 托管 apps/web/dist 与 SPA 深链

**状态：** 完成（GREEN）  
**分支：** `feat/workbench-slice-g`（未合入 master，未推送）  
**提交：** `7f1eae7` `feat: FastAPI 托管前端深链`

## RED

命令：

```
.\.venv\Scripts\python.exe -m pytest tests/test_spa_fallback.py -q
```

结果：`FF.`

- 2 失败：`GET /` 无 dist 仍为 404；`GET /p/{uuid}` 在 monkeypatch dist 后仍非 html。
- 1 通过（假绿）：`GET /api/v1/projects/{uuid}` 本就走 API 路由返回 404 JSON。
- 会话结束 `PermissionError: [WinError 5]`（pytest tmp 清理）；按约定以进度条为准。

## GREEN

实现（`include_router` 之后注册 catch-all GET）：

- `web_dist_dir() -> Path`：`Path(__file__).resolve().parents[3] / "apps/web/dist"`。
- 无 `index.html`：`GET /` → 200 纯文本，含「前端未构建」。
- 有 dist：先返回存在的静态文件，否则回退 `index.html`（深链）。
- `full_path` 以 `api/` 开头：404 JSON，不吞 `/api/v1/*`。

命令：

```
.\.venv\Scripts\python.exe -m pytest tests/test_spa_fallback.py tests/test_api_integration.py::test_create_project -q
```

结果：`....`（4 通过）。teardown 再次 WinError 5，按约定视为通过。`POST /api/v1/projects` 未被 html 劫持。

## 关注点

- catch-all 用 `dist / full_path` 未做 `is_relative_to` 约束；`../` 可能逃出 dist（任务 2 素材路径有此防护，此处规格未要求）。
- 仅注册 GET；HEAD/POST 深链不走 SPA。
- `app = create_app()` 模块级实例在 import 时固定路由；测试必须 `create_app()` 且 monkeypatch `web_dist_dir` 在创建 app 之前或于请求时调用（当前在 handler 内读取，可 monkeypatch）。

## 重要发现补丁

- `spa_fallback`：`candidate = dist / full_path` 后 `resolve()`，须 `is_relative_to(dist.resolve())` 才 `FileResponse`，否则当缺失（index 或纯文本）。
- 假设无 dist 的测试：`monkeypatch web_dist_dir` 到空 `tmp_path`（无 `index.html`）。
- 新增：有 `index.html` 时 `GET /api/v1/not-a-route` 仍为 JSON 404。
- 新增：`GET /%2e%2e/secret.txt` 不得返回 dist 外文件（裸 `/../` 会被 TestClient 规范化，测不到逃逸）。

### RED

命令：

```
.\.venv\Scripts\python.exe -m pytest tests/test_spa_fallback.py::test_parent_path_does_not_serve_files_outside_dist -q
```

结果：`F`（`LEAK` 被当作静态文件返回）。teardown `PermissionError: [WinError 5]`，按约定以进度条为准。

### GREEN

命令：

```
.\.venv\Scripts\python.exe -m pytest tests/test_spa_fallback.py tests/test_api_integration.py::test_create_project -q
```

结果：`......`（6 通过）。teardown 再次 WinError 5，按约定视为通过。
