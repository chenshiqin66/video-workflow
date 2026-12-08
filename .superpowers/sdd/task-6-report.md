# Task 6 报告：镜头读接口与 shot-reviews

## Status

DONE

## Commit

`feat: 添加镜头/素材查询与 shot-reviews API`

## 做了什么

- `GET /projects/{id}/shots`、`GET /shots/{shot_id}`、`GET /shots/{shot_id}/reference-slots`、`GET /assets/{asset_id}`。镜头或素材不存在返回 404。
- `POST /projects/{id}/shot-reviews` 仅在 `awaiting_shot_review` 时 `Command(resume=...)`，成功后写入 `ReviewDecision(target_type=shot)`，目标为状态为 `awaiting_review` 的镜头。
- 内容审 `POST .../reviews` 在 `awaiting_shot_review` 返回 409，并提示改用 `shot-reviews`。镜头审打在内容关口 `awaiting_review` 也是 409。`ShotReviewCreate` 校验失败为 422。
- `progress` 沿用已有聚合：媒体阶段可见 `await_shot_review` / `shot_approved`，`generation_jobs` 含 `image` 与 `video`。
- 旧集成测试里「内容批准即 `content_approved` 且无 Job」改为停在 `awaiting_shot_review`。镜头驳回重跑、重启恢复仍留给任务 7。

## 测试

`pytest tests -q --basetemp tests/.tmp-pytest`：90 passed。

先红后绿：缺路由时 shot-reviews 为 404（期望 409/422），空项目镜头列表为 404（期望 200）。内容审打在镜头关口的 409 在改路由前已由状态判断通过。

## 自审

- 待审视频的 asset id 不在镜头读模型里。`approved_video_asset_id` 要等通过后才有；等待期间只能从槽位拿到首帧图。客户端若只靠新读接口，审视频时不知道打哪个 `/assets/{id}`。任务 7 或后续应在 progress/shot 上露出当前 `video_asset_id`。
- 审核决定在图恢复成功之后才插入。进程若在图提交后、决定写入前退出，关口已经走过，但没有 `ReviewDecision`。内容审是同一模式。
- 422 发生在状态判断之前。人在内容关口提交非法镜头审体，得到 422 而不是 409。
- 镜头目标按「状态为 awaiting_review 的第一支镜头」选取，不读 interrupt 里的 `shot_id`。本切片只有 shot 1；多镜时会审错对象。
- 测试函数名 `test_happy_path_approves_content_chain_without_generation_job` 已与行为不符，任务 7 改写时一并换掉。
