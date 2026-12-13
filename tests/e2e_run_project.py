"""端到端跑一个真实项目：内容链 → 内容审 → 真图/真TTS/真视频 → 镜头审 → 合成。

用法: PYTHONPATH=src python tests/e2e_run_project.py
只走 HTTP（经 4174 代理或直连 8020），不改代码。
"""

import json
import sys
import time
import urllib.error
import urllib.request

BASE = "http://127.0.0.1:8020"
LONG = 45 * 60  # 单次请求最长等待（媒体链在请求线程里同步跑）


def call(path, method="GET", data=None, timeout=60):
    body = json.dumps(data).encode("utf-8") if data is not None else None
    headers = {"Content-Type": "application/json"} if body else {}
    req = urllib.request.Request(BASE + path, data=body, headers=headers, method=method)
    for attempt in range(2):
        try:
            with urllib.request.urlopen(req, timeout=timeout) as resp:
                raw = resp.read()
                if not raw:
                    return resp.status, None
                return resp.status, json.loads(raw)
        except urllib.error.HTTPError as err:
            raw = err.read()
            try:
                payload = json.loads(raw) if raw else None
            except json.JSONDecodeError:
                payload = raw.decode("utf-8", "replace")[:300]
            return err.code, payload
        except (TimeoutError, urllib.error.URLError) as err:
            print(f"  ! {method} {path} 连接异常({err})，重试 {attempt + 1}/2", flush=True)
            time.sleep(5)
    raise RuntimeError(f"{method} {path} 最终失败")


def log(msg):
    print(f"[{time.strftime('%H:%M:%S')}] {msg}", flush=True)


def wait_state(project_id, wanted, note, limit_min):
    """轮询直到 run/project 状态命中 wanted 之一，或超时。"""
    deadline = time.time() + limit_min * 60
    last = ""
    while time.time() < deadline:
        status, data = call(f"/api/v1/projects/{project_id}/progress")
        if status != 200:
            time.sleep(5)
            continue
        run = data.get("workflow_run") or {}
        cur = f"project={data.get('status')} run={run.get('status')} stage={run.get('current_stage')}"
        if cur != last:
            log(f"  {note}: {cur}")
            last = cur
        for key in wanted:
            if data.get("status") == key or run.get("status") == key:
                return data
        if run.get("status") in {"failed", "partial_failed"}:
            return data
        time.sleep(5)
    raise TimeoutError(f"等待 {wanted} 超时（{note}）")


def main():
    t0 = time.time()

    # 1. 建项目（短视频，减少镜头数与费用）
    status, project = call(
        "/api/v1/projects",
        "POST",
        {
            "title": f"E2E真视频-{time.strftime('%m%d%H%M')}",
            "source_prompt": "一只橘猫在窗台晒太阳打盹，醒来伸个懒腰跳下窗台。",
            "target_duration": 20,
        },
    )
    assert status == 201, (status, project)
    pid = project["id"]
    log(f"项目已建 {pid}")

    # 2. 开跑内容链（请求会阻塞到第一个 interrupt：awaiting_review）
    log("POST /runs（research→story→script→dialogue→storyboard，真实 LLM）")
    status, run = call(f"/api/v1/projects/{pid}/runs", "POST", timeout=LONG)
    if status == 409:
        log("已有活动运行（上次请求超时但服务端仍在跑），继续轮询")
    elif status not in (201, 200):
        log(f"runs 返回 {status}: {json.dumps(run, ensure_ascii=False)[:300]}")
        sys.exit(1)
    else:
        log(f"run={run['id']} status={run['status']} stage={run['current_stage']}")

    data = wait_state(pid, {"awaiting_review"}, "等内容审", 10)
    if data["status"] != "awaiting_review":
        log(f"没有进入内容审，实际: {data['status']} / {(data.get('workflow_run') or {}).get('last_error')}")
        sys.exit(1)

    # 3. 内容总审通过 → 并行媒体链（真图 + 真TTS + 真视频），阻塞到镜头审
    log("POST /reviews approve（之后进入真实媒体生产：万相图 / qwen TTS / 派欧云视频）")
    status, review = call(
        f"/api/v1/projects/{pid}/reviews",
        "POST",
        {"decision": "approve"},
        timeout=LONG,
    )
    log(f"reviews -> {status}")
    if status not in (200, 409):  # 409=上次请求超时但已批准，轮询兜底
        log(json.dumps(review, ensure_ascii=False)[:400])
        sys.exit(1)

    # 4. 等镜头审（媒体链可能已在请求里跑完，也可能还在跑）
    data = wait_state(
        pid,
        {"awaiting_shot_review", "shots_approved", "composed", "partial_failed"},
        "等镜头生产",
        40,
    )

    # 5. 逐镜通过
    approved_rounds = 0
    while True:
        status, data = call(f"/api/v1/projects/{pid}/progress")
        shots = data.get("shots") or []
        pending = [s for s in shots if s["status"] == "awaiting_review"]
        if not pending:
            break
        approved_rounds += 1
        if approved_rounds > 12:
            log("镜头审轮次超限")
            sys.exit(1)
        for shot in pending:
            st, resp = call(
                f"/api/v1/projects/{pid}/shot-reviews",
                "POST",
                {"shot_id": shot["id"], "decision": "approve"},
                timeout=LONG,
            )
            log(f"  镜头{shot['shot_number']} approve -> {st}")
            if st not in (200, 409):
                log(json.dumps(resp, ensure_ascii=False)[:300])
        data = wait_state(
            pid,
            {"awaiting_shot_review", "shots_approved", "composed", "partial_failed"},
            "等下一批镜头",
            40,
        )

    # 6. 齐套后补跑合成（自动只试一次）
    status, data = call(f"/api/v1/projects/{pid}/progress")
    run = data.get("workflow_run") or {}
    final = data.get("status")
    log(f"镜头齐后: project={final} run={run.get('status')} audio={data.get('audio_status')} compose={data.get('composition_status')}")
    if final == "shots_approved":
        st, comp = call(f"/api/v1/projects/{pid}/compose", "POST", timeout=LONG)
        log(f"POST /compose -> {st}: {json.dumps(comp, ensure_ascii=False)[:200]}")

    # 7. 终局报告
    status, data = call(f"/api/v1/projects/{pid}/progress")
    run = data.get("workflow_run") or {}
    log("=" * 60)
    log(f"项目终态: {data.get('status')}  run: {run.get('status')}")
    log(f"audio_status: {data.get('audio_status')}  composition_status: {data.get('composition_status')}")
    comp_asset = data.get("composition_asset_id")
    log(f"composition_asset_id: {comp_asset}")
    for s in data.get("shots") or []:
        log(
            f"  镜{s['shot_number']}: status={s['status']} video_asset={'Y' if s.get('approved_video_asset_id') else 'N'}"
            f" audio={s.get('audio_status')} dur={s.get('duration_seconds')}"
        )
    if comp_asset:
        req = urllib.request.Request(f"{BASE}/api/v1/assets/{comp_asset}/file")
        with urllib.request.urlopen(req, timeout=120) as resp:
            blob = resp.read()
        log(f"成片下载: {len(blob)} bytes, mp4={b'ftyp' in blob[:16]}")
    # 真实视频判定：镜头视频资产应远大于占位 clip.mp4(3.7KB)
    real = 0
    for s in data.get("shots") or []:
        vid = s.get("approved_video_asset_id")
        if not vid:
            continue
        req = urllib.request.Request(f"{BASE}/api/v1/assets/{vid}/file")
        try:
            with urllib.request.urlopen(req, timeout=120) as resp:
                size = len(resp.read())
            tag = "REAL" if size > 20000 else "stub"
            real += size > 20000
            log(f"  镜{s['shot_number']} 视频文件 {size} bytes -> {tag}")
        except Exception as err:
            log(f"  镜{s['shot_number']} 视频下载失败: {err}")
    log(f"真视频镜头数: {real}")
    log(f"总耗时: {(time.time() - t0) / 60:.1f} 分钟")
    ok = data.get("status") == "composed" and real > 0
    log("E2E " + ("PASS" if ok else "FAIL"))
    sys.exit(0 if ok else 2)


if __name__ == "__main__":
    main()
