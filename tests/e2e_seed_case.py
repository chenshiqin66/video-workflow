"""把 E2E 项目种成网页案例：补需求对话 collected、给每镜 5 坑位填真图。

用法: PYTHONPATH=src python tests/e2e_seed_case.py [project_id]
"""

import io
import json
import sys
import urllib.request
import uuid
from pathlib import Path

from sqlalchemy import select

from ai_video.config import get_settings
from ai_video.db import SessionLocal, init_db
from ai_video.domain.models import Asset, GenerationJob, IntakeSession, LibraryItem, Project
from ai_video.domain.services import resolve_asset_file_path

BASE = "http://127.0.0.1:8020"
DEFAULT_PID = "8e2d7f70-8b4a-417e-ae83-3bb46bd88c62"


def http_json(path, method="GET", data=None):
    body = json.dumps(data).encode("utf-8") if data is not None else None
    req = urllib.request.Request(
        BASE + path,
        data=body,
        headers={"Content-Type": "application/json"} if body else {},
        method=method,
    )
    with urllib.request.urlopen(req, timeout=120) as resp:
        raw = resp.read()
        return json.loads(raw) if raw else None


def upload_slot(pid, shot_number, slot, filename, mime, blob):
    boundary = "----seedcase"
    head = (
        f"--{boundary}\r\nContent-Disposition: form-data; name=\"file\"; "
        f"filename=\"{filename}\"\r\nContent-Type: {mime}\r\n\r\n"
    ).encode("utf-8")
    tail = f"\r\n--{boundary}--\r\n".encode("utf-8")
    req = urllib.request.Request(
        f"{BASE}/api/v1/projects/{pid}/shots/{shot_number}/references/{slot}/upload",
        data=head + blob + tail,
        headers={"Content-Type": f"multipart/form-data; boundary={boundary}"},
        method="POST",
    )
    with urllib.request.urlopen(req, timeout=120) as resp:
        resp.read()


def main():
    pid = sys.argv[1] if len(sys.argv) > 1 else DEFAULT_PID
    init_db()

    with SessionLocal() as session:
        project = session.get(Project, uuid.UUID(pid))
        if project is None:
            print("项目不存在")
            sys.exit(1)
        intake = session.scalar(
            select(IntakeSession).where(IntakeSession.project_id == project.id)
        )
        if intake is None:
            print("项目没有 intake 记录，先跑列表接口补挂")
            sys.exit(1)

        # 1. 需求对话：完整问答 + collected 五要素 + survey_done
        intake.messages = [
            {"role": "assistant", "content": "您好，我是 AI 视频策划助手。想做个什么主题的视频？"},
            {"role": "user", "content": project.source_prompt},
            {"role": "assistant", "content": "橘猫晒太阳，很治愈的题材。这条视频主要想让观众看完记住什么？"},
            {"role": "user", "content": "让观众感到安静、放松，忙碌一天后看完心里能静下来。"},
            {"role": "assistant", "content": "好的。这条视频主要给谁看？"},
            {"role": "user", "content": "下班后的年轻人，压力大的都市人。"},
            {"role": "assistant", "content": "想做多长？"},
            {"role": "user", "content": "20 秒左右。"},
            {"role": "assistant", "content": "画面风格偏好哪种？"},
            {"role": "user", "content": "温暖写实，晨光质感，像纪录片空镜。"},
            {"role": "assistant", "content": "需求已整理完整，可以开始检索资料了。"},
        ]
        intake.collected = {
            "topic": "橘猫窗台晒太阳",
            "objective": "让观众感到安静、放松，看完心里能静下来",
            "objective_deferred": False,
            "audience": "下班后的都市年轻人",
            "audience_unspecified": False,
            "duration_seconds": project.target_duration,
            "visual_style": "温暖写实，晨光质感，纪录片空镜",
            "project_name": project.title,
            "survey_done": True,
        }
        intake.pending_ask = None
        intake.expecting = None
        intake.status = "ready"
        session.commit()
        print("需求对话已补全")

        # 2. 每镜首帧：用真实万相首帧 Asset 的字节走 slot upload
        first_frames = list(
            session.scalars(
                select(Asset)
                .where(Asset.project_id == project.id, Asset.media_type == "image")
                .order_by(Asset.created_at)
            )
        )
        print(f"真实首帧图: {len(first_frames)} 张")
        # 3. 素材库真图：三视图/环境/物品坑位用
        library_items = list(session.scalars(select(LibraryItem).limit(30)))
        print(f"素材库图片: {len(library_items)} 张")

        root = get_settings().storage_root
        progress = http_json(f"/api/v1/projects/{pid}/progress")
        shots = progress.get("shots") or []

        # 首帧按 GenerationJob 幂等键精确映射镜号
        run_id = progress["workflow_run"]["id"]
        jobs = list(
            session.scalars(
                select(GenerationJob).where(
                    GenerationJob.project_id == project.id,
                    GenerationJob.job_type == "image",
                )
            )
        )
        ff_by_shot: dict[int, Path] = {}
        for job in jobs:
            key = job.idempotency_key or ""
            try:
                n = int(key.split(":")[1].replace("shot", ""))
            except (IndexError, ValueError):
                continue
            asset = session.scalar(
                select(Asset).where(Asset.created_by_job_id == job.id)
            )
            if asset is None:
                continue
            path = resolve_asset_file_path(root, asset.storage_uri)
            if path and path.is_file():
                ff_by_shot[n] = path

        lib_pool = []
        for item in library_items:
            if item.size_bytes < 20_000:  # 跳过冒烟测试留下的占位小图
                continue
            path = resolve_asset_file_path(root, item.storage_uri)
            if path and path.is_file():
                lib_pool.append((item.filename, path, item.mime_type))

        for shot in shots:
            n = shot["shot_number"]
            frame = ff_by_shot.get(n)
            if frame is not None:
                upload_slot(pid, n, "first_frame", f"shot{n}_first.png", "image/png", frame.read_bytes())
            # 三视图/物品：从素材库轮转取真图
            for i, slot in enumerate(["three_view", "prop"]):
                if lib_pool:
                    fname, fpath, mime = lib_pool[(n + i) % len(lib_pool)]
                    upload_slot(pid, n, slot, fname, mime, fpath.read_bytes())
            filled = "Y" if frame else "N"
            print(f"镜头{n}: 首帧={filled} 库图轮转={len(lib_pool)}")

    print("SEED DONE")


if __name__ == "__main__":
    main()
