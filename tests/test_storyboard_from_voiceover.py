"""口播稿确认后按段落生成分镜，以及生视频提示词带上分镜各字段。"""

import uuid

from fastapi.testclient import TestClient

from ai_video.api.main import create_app
from ai_video.db import SessionLocal, get_engine
from ai_video.domain.enums import ArtifactStatus, ArtifactType, ProjectStatus, WorkflowRunStatus
from ai_video.domain.models import WorkflowRun
from ai_video.domain.services import create_artifact, create_project, delete_project_tree
from ai_video.media.prompts import build_video_prompt
from ai_video.workflow import storyboard_run


class _QuietThread:
    def __init__(self, target=None, args=(), kwargs=None, daemon=None, name=None):
        self.target = target
        self.args = args
        self.kwargs = kwargs or {}
        self.name = name

    def start(self):
        if self.name in {"script-heartbeat", "research-heartbeat", "storyboard-heartbeat"}:
            return
        if self.target:
            self.target(*self.args, **self.kwargs)


VOICEOVER = {
    "schema_version": "1",
    "kind": "voiceover",
    "segments": [
        {"index": 1, "duration_seconds": 10, "text": "小朋友，韩愈被贬到潮州。", "cite_index": 1, "cite_title": "论佛骨表"},
        {"index": 2, "duration_seconds": 8, "text": "路上他写下《左迁至蓝关示侄孙湘》。", "cite_index": 2, "cite_title": "左迁至蓝关示侄孙湘"},
    ],
}


def _drop(project_id):
    with SessionLocal() as session, session.begin():
        delete_project_tree(session, project_id)


def test_confirm_voiceover_creates_one_shot_per_segment(monkeypatch):
    monkeypatch.setattr("ai_video.api.routes.threading.Thread", _QuietThread)

    def fake_storyboard(*, source_prompt, voiceover, revision_note=None):
        from ai_video.agents.storyboard_from_voiceover import align_shots_to_segments

        model_output = {
            "shots": [
                {
                    "shot_number": 1,
                    "duration_seconds": 3,
                    "visual_description": "船缓缓驶近潮州码头。",
                    "camera_movement": "中景固定，缓慢推进人物",
                    "motion": "船缓缓靠岸，韩愈抬头望向岸边",
                    "narration": "模型自己改写的台词",
                },
                {
                    "shot_number": 2,
                    "duration_seconds": 3,
                    "visual_description": "韩愈在蓝关雪地里驻马。",
                    "camera_movement": "远景，镜头缓缓拉远",
                    "motion": "雪花飘落，马停在关前",
                },
            ]
        }
        return {
            "schema_version": "1",
            "source_prompt": source_prompt,
            "kind": "voiceover_storyboard",
            "shots": align_shots_to_segments(model_output, voiceover["segments"]),
        }

    monkeypatch.setattr(storyboard_run, "generate_storyboard_from_voiceover", fake_storyboard)
    get_engine()
    app = create_app()
    project_id = uuid.uuid4()
    try:
        with TestClient(app) as client:
            with SessionLocal() as session, session.begin():
                project = create_project(session, "口播稿接分镜", "主题：韩愈")
                project_id = project.id
                project.status = ProjectStatus.AWAITING_REVIEW
                session.add(
                    WorkflowRun(
                        id=uuid.uuid4(),
                        project_id=project.id,
                        thread_id=str(uuid.uuid4()),
                        status=WorkflowRunStatus.AWAITING_REVIEW,
                        current_stage="await_script_review",
                    )
                )
                create_artifact(
                    session,
                    project_id=project.id,
                    artifact_type=ArtifactType.SCRIPT,
                    title="口播稿",
                    content_json=VOICEOVER,
                    schema_version="1",
                    status=ArtifactStatus.PENDING_REVIEW,
                )
            response = client.post(f"/api/v1/projects/{project_id}/storyboard")
            assert response.status_code == 202, response.text
            assert response.json()["status"] == "started"

            data = client.get(f"/api/v1/projects/{project_id}/progress").json()
            assert data["workflow_run"]["current_stage"] == "await_storyboard_review"
            boards = [a for a in data["artifacts"] if a["artifact_type"] == "storyboard"]
            assert len(boards) == 1
            shots = boards[0]["content_json"]["shots"]
            assert len(shots) == 2
            assert shots[0]["narration"] == "小朋友，韩愈被贬到潮州。"
            assert shots[1]["narration"] == "路上他写下《左迁至蓝关示侄孙湘》。"
            assert shots[0]["duration_seconds"] == 10
            assert shots[0]["camera_movement"] == "中景固定，缓慢推进人物"
            assert shots[1]["motion"] == "雪花飘落，马停在关前"

            again = client.post(f"/api/v1/projects/{project_id}/storyboard")
            assert again.status_code == 202
            assert again.json()["status"] == "ready"
    finally:
        _drop(project_id)


def test_video_prompt_contains_storyboard_fields():
    data = build_video_prompt(
        shot={"shot_number": 1, "duration_seconds": 10},
        first_frame_uri="file://first-frame.png",
        storyboard_shot={
            "visual_description": "船缓缓驶近潮州码头。",
            "camera_movement": "中景固定，缓慢推进人物",
            "motion": "船缓缓靠岸，韩愈抬头望向岸边",
            "narration": "小朋友，韩愈被贬到潮州。",
        },
    )
    prompt = data["prompt"]
    for piece in [
        "镜头 1",
        "画面：船缓缓驶近潮州码头。",
        "运镜：中景固定，缓慢推进人物",
        "运动：船缓缓靠岸，韩愈抬头望向岸边",
        "台词（旁白）：小朋友，韩愈被贬到潮州。",
        "时长：10秒",
        "首帧 file://first-frame.png",
    ]:
        assert piece in prompt