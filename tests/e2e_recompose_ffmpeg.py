"""把已 composed 的项目退回 shots_approved，用 ffmpeg 重新合成（不重跑生成，零成本）。

用法: PYTHONPATH=src python tests/e2e_recompose_ffmpeg.py <project_id>
"""

import json
import sys
import time
import urllib.request
import uuid

from sqlalchemy import select

from ai_video.db import SessionLocal, init_db
from ai_video.domain.enums import ProjectStatus, WorkflowRunStatus
from ai_video.domain.models import WorkflowEvent, WorkflowRun, Project

BASE = "http://127.0.0.1:8020"


def main() -> None:
    project_id = uuid.UUID(sys.argv[1])
    init_db()

    with SessionLocal() as session, session.begin():
        run = session.scalar(
            select(WorkflowRun)
            .where(WorkflowRun.project_id == project_id)
            .order_by(WorkflowRun.started_at.desc())
            .limit(1)
        )
        if run is None:
            print("项目没有运行记录")
            sys.exit(1)
        print(f"run={run.id} status={run.status.value} stage={run.current_stage}")
        if run.status != WorkflowRunStatus.SHOTS_APPROVED:
            run.status = WorkflowRunStatus.SHOTS_APPROVED
            run.current_stage = "shots_approved"
            project = session.get(Project, project_id)
            if project is not None:
                project.status = ProjectStatus.SHOTS_APPROVED
            session.add(
                WorkflowEvent(
                    id=uuid.uuid4(),
                    project_id=project_id,
                    workflow_run_id=run.id,
                    event_type="recompose_reset",
                    payload_json={"reason": "switch to ffmpeg compose"},
                )
            )
            print("已重置为 shots_approved")

    req = urllib.request.Request(
        f"{BASE}/api/v1/projects/{project_id}/compose", method="POST"
    )
    t0 = time.time()
    with urllib.request.urlopen(req, timeout=600) as resp:
        body = json.loads(resp.read() or b"{}")
    print(f"compose -> {json.dumps(body, ensure_ascii=False)}  ({time.time()-t0:.1f}s)")

    req = urllib.request.Request(f"{BASE}/api/v1/projects/{project_id}/progress")
    with urllib.request.urlopen(req, timeout=60) as resp:
        data = json.loads(resp.read())
    asset_id = data.get("composition_asset_id")
    print(f"final status: {data.get('status')} composition_status={data.get('composition_status')}")
    print(f"composition_asset_id: {asset_id}")
    if not asset_id:
        sys.exit(2)

    req = urllib.request.Request(f"{BASE}/api/v1/assets/{asset_id}/file")
    with urllib.request.urlopen(req, timeout=300) as resp:
        blob = resp.read()
    print(f"成片: {len(blob)} bytes, mp4={b'ftyp' in blob[:16]}")
    # mock 复制只有 ~3.7KB；5 镜真拼接应远大于此
    print("RECOMPOSE " + ("PASS (real concat)" if len(blob) > 100_000 else "WARN: size looks like mock copy"))


if __name__ == "__main__":
    main()
