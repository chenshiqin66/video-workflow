import uuid

import pytest
from sqlalchemy.exc import IntegrityError

from ai_video.db import SessionLocal, init_db
from ai_video.domain.enums import (
    AudioStatus,
    MediaType,
    ProjectStatus,
    ReferenceSlotStatus,
    ShotStatus,
    WorkflowRunStatus,
)
from ai_video.domain.models import ReferenceSlot, Shot
from ai_video.domain.services import (
    ACTIVE_RUN_STATUSES,
    TERMINAL_RUN_STATUSES,
    ActiveRunExistsError,
    PartialFailedBlocksNewRunError,
    TerminalProjectBlocksNewRunError,
    bind_slot_asset,
    build_progress,
    create_asset,
    create_project,
    create_shot,
    get_active_run,
    get_asset,
    get_or_create_first_frame_slot,
    get_or_create_generation_job,
    get_or_create_shots,
    get_shot,
    list_shots_for_project,
    list_storyboard_shots_capped,
    materialize_all_shots,
    mark_shot_audio,
    mark_shot_status,
    media_job_idempotency_key,
    set_run_stage,
    speech_job_idempotency_key,
    start_run,
)


@pytest.fixture()
def session():
    init_db()
    value = SessionLocal()
    try:
        yield value
        value.commit()
    finally:
        value.rollback()
        value.close()


def test_media_job_idempotency_key_includes_shot_kind_and_generation():
    run_id = uuid.uuid4()
    assert (
        media_job_idempotency_key(run_id, 2, "image", 3)
        == f"{run_id}:shot2:image:gen3"
    )
    assert (
        media_job_idempotency_key(run_id, 1, "video", 1)
        == f"{run_id}:shot1:video:gen1"
    )
    assert media_job_idempotency_key(
        run_id, 1, "image", 1
    ) != media_job_idempotency_key(run_id, 2, "image", 1)
    with pytest.raises(ValueError):
        media_job_idempotency_key(run_id, 1, "audio", 1)


def test_speech_job_idempotency_key():
    run_id = uuid.uuid4()
    assert speech_job_idempotency_key(run_id, 2, 3) == f"{run_id}:shot2:speech:gen3"


def test_refresh_prior_round_shot_resets_audio(session):
    project = create_project(session, title="t", source_prompt="p")
    session.flush()
    shot = create_shot(
        session,
        project_id=project.id,
        shot_number=1,
        visual_description="旧画面",
        status=ShotStatus.APPROVED,
    )
    session.flush()
    asset = create_asset(
        session,
        project_id=project.id,
        media_type=MediaType.AUDIO,
        storage_uri="memory://old.wav",
        mime_type="audio/wav",
    )
    session.flush()
    mark_shot_audio(session, shot, AudioStatus.READY, audio_asset_id=asset.id)
    assert shot.audio_status == AudioStatus.READY
    assert shot.audio_asset_id == asset.id

    ids = get_or_create_shots(
        session,
        project_id=project.id,
        shots=[{"shot_number": 1, "visual_description": "新画面"}],
    )
    refreshed = get_shot(session, ids[0])
    assert refreshed is not None
    assert refreshed.status == ShotStatus.PENDING
    assert refreshed.audio_status == AudioStatus.PENDING
    assert refreshed.audio_asset_id is None
    assert refreshed.visual_description == "新画面"


def test_build_progress_summarizes_audio_status(session):
    project = create_project(session, title="t", source_prompt="p")
    session.flush()
    ready = create_shot(session, project_id=project.id, shot_number=1)
    skipped = create_shot(session, project_id=project.id, shot_number=2)
    session.flush()
    mark_shot_audio(session, ready, AudioStatus.READY)
    mark_shot_audio(session, skipped, AudioStatus.SKIPPED)

    progress = build_progress(session, project.id)
    assert progress.audio_status == "ready"

    mark_shot_audio(session, skipped, AudioStatus.FAILED)
    progress = build_progress(session, project.id)
    assert progress.audio_status == "partial_failed"


def test_generation_job_reuses_same_idempotency_key(session):
    project = create_project(session, title="t", source_prompt="p")
    session.flush()
    run = start_run(session, project.id)
    session.flush()
    key = media_job_idempotency_key(run.id, 1, "image", 1)

    first, created_first = get_or_create_generation_job(
        session,
        project_id=project.id,
        workflow_run_id=run.id,
        job_type="image",
        idempotency_key=key,
        provider="mock",
    )
    second, created_second = get_or_create_generation_job(
        session,
        project_id=project.id,
        workflow_run_id=run.id,
        job_type="image",
        idempotency_key=key,
        provider="mock",
    )
    video, created_video = get_or_create_generation_job(
        session,
        project_id=project.id,
        workflow_run_id=run.id,
        job_type="video",
        idempotency_key=media_job_idempotency_key(run.id, 1, "video", 1),
        provider="mock",
    )

    assert created_first is True
    assert created_second is False
    assert created_video is True
    assert first.id == second.id
    assert first.id != video.id
    assert first.job_type == "image"
    assert first.provider == "mock"
    assert first.idempotency_key == key
    assert video.job_type == "video"


def test_shots_approved_and_partial_failed_finish_run(session):
    assert WorkflowRunStatus.SHOTS_APPROVED in TERMINAL_RUN_STATUSES
    assert WorkflowRunStatus.PARTIAL_FAILED in TERMINAL_RUN_STATUSES
    project = create_project(session, title="t", source_prompt="p")
    session.flush()
    run = start_run(session, project.id)
    session.flush()

    set_run_stage(
        session,
        run,
        "mark_shots_approved",
        WorkflowRunStatus.SHOTS_APPROVED,
    )
    assert run.finished_at is not None
    assert project.status == ProjectStatus.SHOTS_APPROVED
    assert get_active_run(session, project.id) is None

    set_run_stage(
        session,
        run,
        "mark_partial_failed",
        WorkflowRunStatus.PARTIAL_FAILED,
    )
    assert run.finished_at is not None
    assert project.status == ProjectStatus.PARTIAL_FAILED
    assert get_active_run(session, project.id) is None
    with pytest.raises(PartialFailedBlocksNewRunError):
        start_run(session, project.id)


def test_shots_approved_and_composed_block_new_run(session):
    assert WorkflowRunStatus.COMPOSED in TERMINAL_RUN_STATUSES
    project = create_project(session, title="t", source_prompt="p")
    session.flush()
    run = start_run(session, project.id)
    session.flush()

    set_run_stage(
        session,
        run,
        "mark_shots_approved",
        WorkflowRunStatus.SHOTS_APPROVED,
    )
    with pytest.raises(TerminalProjectBlocksNewRunError, match="终态"):
        start_run(session, project.id)

    set_run_stage(
        session,
        run,
        "mark_composed",
        WorkflowRunStatus.COMPOSED,
    )
    assert project.status == ProjectStatus.COMPOSED
    with pytest.raises(TerminalProjectBlocksNewRunError, match="终态"):
        start_run(session, project.id)


def test_duplicate_shot_number_is_rejected(session):
    project = create_project(session, title="t", source_prompt="p")
    session.flush()
    create_shot(
        session,
        project_id=project.id,
        shot_number=1,
        sort_order=1,
    )
    session.flush()
    with pytest.raises(IntegrityError):
        with session.begin_nested():
            session.add(
                Shot(
                    project_id=project.id,
                    shot_number=1,
                    sort_order=1,
                )
            )
            session.flush()


def test_awaiting_shot_review_is_active_and_blocks_another_run(session):
    assert WorkflowRunStatus.AWAITING_SHOT_REVIEW in ACTIVE_RUN_STATUSES
    project = create_project(session, title="t", source_prompt="p")
    session.flush()
    run = start_run(session, project.id)
    session.flush()
    set_run_stage(
        session,
        run,
        "await_shot_review",
        WorkflowRunStatus.AWAITING_SHOT_REVIEW,
    )

    assert run.finished_at is None
    assert project.status == ProjectStatus.AWAITING_SHOT_REVIEW
    assert get_active_run(session, project.id) == run
    with pytest.raises(ActiveRunExistsError):
        start_run(session, project.id)


def test_shot_approved_finishes_run_but_content_approved_still_does(session):
    project = create_project(session, title="t", source_prompt="p")
    session.flush()
    run = start_run(session, project.id)
    session.flush()

    set_run_stage(
        session,
        run,
        "mark_shot_approved",
        WorkflowRunStatus.SHOT_APPROVED,
    )
    assert run.finished_at is not None
    assert project.status == ProjectStatus.SHOT_APPROVED
    assert get_active_run(session, project.id) is None

    set_run_stage(
        session,
        run,
        "mark_content_approved",
        WorkflowRunStatus.CONTENT_APPROVED,
    )
    assert run.finished_at is not None
    assert project.status == ProjectStatus.CONTENT_APPROVED

    set_run_stage(
        session,
        run,
        "materialize_shot_1",
        WorkflowRunStatus.RUNNING,
    )
    assert run.finished_at is None


def test_shot_slot_and_asset_services(session):
    project = create_project(session, title="t", source_prompt="p")
    session.flush()

    shot = create_shot(
        session,
        project_id=project.id,
        shot_number=1,
        duration_seconds=3.0,
        visual_description="晨光中的猫",
        dialogue_ref="line-1",
        sort_order=1,
    )
    later = create_shot(
        session,
        project_id=project.id,
        shot_number=2,
        sort_order=2,
    )
    session.flush()

    assert get_shot(session, shot.id) == shot
    assert get_shot(session, uuid.uuid4()) is None
    assert list_shots_for_project(session, project.id) == [shot, later]

    slot, created = get_or_create_first_frame_slot(
        session,
        project_id=project.id,
        shot_id=shot.id,
    )
    again, created_again = get_or_create_first_frame_slot(
        session,
        project_id=project.id,
        shot_id=shot.id,
    )
    assert created is True
    assert created_again is False
    assert slot.id == again.id
    assert slot.slot_type == "first_frame"
    assert slot.required is True
    assert slot.status == ReferenceSlotStatus.MISSING

    asset = create_asset(
        session,
        project_id=project.id,
        media_type=MediaType.IMAGE,
        storage_uri="storage/frame.png",
        mime_type="image/png",
        width=1920,
        height=1080,
    )
    session.flush()
    assert get_asset(session, asset.id) == asset
    assert get_asset(session, uuid.uuid4()) is None

    bind_slot_asset(session, slot, asset.id)
    assert slot.selected_asset_id == asset.id
    assert slot.status == ReferenceSlotStatus.READY

    mark_shot_status(
        session,
        shot,
        ShotStatus.APPROVED,
        approved_video_asset_id=asset.id,
    )
    assert shot.status == ShotStatus.APPROVED
    assert shot.approved_video_asset_id == asset.id

    mark_shot_status(session, shot, ShotStatus.AWAITING_REVIEW)
    assert shot.status == ShotStatus.AWAITING_REVIEW
    assert shot.approved_video_asset_id == asset.id

    progress = build_progress(session, project.id)
    assert [item.id for item in progress.shots] == [shot.id, later.id]


def test_duplicate_first_frame_slot_is_rejected(session):
    project = create_project(session, title="t", source_prompt="p")
    session.flush()
    shot = create_shot(
        session,
        project_id=project.id,
        shot_number=1,
        sort_order=1,
    )
    session.flush()
    get_or_create_first_frame_slot(
        session,
        project_id=project.id,
        shot_id=shot.id,
    )
    with pytest.raises(IntegrityError):
        with session.begin_nested():
            session.add(
                ReferenceSlot(
                    project_id=project.id,
                    shot_id=shot.id,
                    slot_type="first_frame",
                    required=True,
                )
            )
            session.flush()


def _storyboard(*shots: dict) -> dict:
    return {"shots": list(shots)}


def test_list_storyboard_shots_capped_renumbers_and_truncates():
    content = _storyboard(
        {
            "shot_number": 5,
            "visual_description": "第一镜画面",
            "duration_seconds": 3,
            "dialogue_ref": "d1",
        },
        {"shot_number": 5, "visual_description": "第二镜画面", "duration_seconds": 4},
        {"shot_number": 9, "visual_description": "被截掉"},
    )

    capped = list_storyboard_shots_capped(content, limit=2)

    assert capped.original_count == 3
    assert capped.kept_count == 2
    assert capped.truncated is True
    assert [shot["shot_number"] for shot in capped.shots] == [1, 2]
    assert capped.shots[0]["visual_description"] == "第一镜画面"
    assert capped.shots[0]["dialogue_ref"] == "d1"
    assert capped.shots[0]["duration_seconds"] == 3.0
    assert capped.shots[1]["visual_description"] == "第二镜画面"
    assert content["shots"][0]["shot_number"] == 5


def test_list_storyboard_shots_capped_rejects_bad_input():
    with pytest.raises(ValueError):
        list_storyboard_shots_capped({"shots": []}, limit=0)
    with pytest.raises(ValueError):
        list_storyboard_shots_capped({"shots": "nope"}, limit=2)
    with pytest.raises(ValueError):
        list_storyboard_shots_capped({"shots": ["bad"]}, limit=1)

    empty = list_storyboard_shots_capped({}, limit=8)
    assert empty.shots == []
    assert empty.original_count == 0
    assert empty.truncated is False


def test_materialize_all_shots_creates_missing_rows_and_reuses(session):
    project = create_project(session, title="t", source_prompt="p")
    session.flush()
    existing = create_shot(
        session,
        project_id=project.id,
        shot_number=1,
        visual_description="已有画面",
        duration_seconds=1.5,
    )
    session.flush()
    content = _storyboard(
        {"shot_number": 7, "visual_description": "新的第一镜", "duration_seconds": 9},
        {"shot_number": 7, "visual_description": "第二镜", "dialogue_ref": "line-2"},
        {"shot_number": 3, "visual_description": "第三镜"},
    )

    first = materialize_all_shots(
        session, project_id=project.id, content_json=content, limit=8
    )
    second = materialize_all_shots(
        session, project_id=project.id, content_json=content, limit=8
    )

    shots = list_shots_for_project(session, project.id)
    assert first.truncated is False
    assert first.original_count == 3
    assert first.kept_count == 3
    assert first.shot_ids == second.shot_ids
    assert first.shot_ids[0] == existing.id
    assert [shot.shot_number for shot in shots] == [1, 2, 3]
    assert shots[0].visual_description == "已有画面"
    assert shots[0].duration_seconds == 1.5
    assert shots[1].visual_description == "第二镜"
    assert shots[1].dialogue_ref == "line-2"
    assert shots[1].status == ShotStatus.PENDING
    assert shots[2].visual_description == "第三镜"


def test_materialize_all_shots_resets_prior_round_and_keeps_inflight(session):
    """上一轮终态镜头进入新一轮时回到 pending；同一次运行中的镜头不动。"""
    project = create_project(session, title="t", source_prompt="p")
    session.flush()
    approved = create_shot(
        session,
        project_id=project.id,
        shot_number=1,
        visual_description="旧画面",
        duration_seconds=1.5,
        dialogue_ref="old-line",
        status=ShotStatus.APPROVED,
    )
    failed = create_shot(
        session,
        project_id=project.id,
        shot_number=2,
        visual_description="旧失败",
        status=ShotStatus.FAILED,
    )
    rejected = create_shot(
        session,
        project_id=project.id,
        shot_number=3,
        visual_description="旧驳回",
        status=ShotStatus.REJECTED,
    )
    pending = create_shot(
        session,
        project_id=project.id,
        shot_number=4,
        visual_description="进行中",
        duration_seconds=2.0,
        status=ShotStatus.PENDING,
    )
    generating = create_shot(
        session,
        project_id=project.id,
        shot_number=5,
        visual_description="生成中",
        status=ShotStatus.GENERATING,
    )
    awaiting = create_shot(
        session,
        project_id=project.id,
        shot_number=6,
        visual_description="待审",
        status=ShotStatus.AWAITING_REVIEW,
    )
    session.flush()
    asset = create_asset(
        session,
        project_id=project.id,
        media_type=MediaType.VIDEO,
        storage_uri="memory://old.mp4",
    )
    session.flush()
    mark_shot_status(
        session,
        approved,
        ShotStatus.APPROVED,
        approved_video_asset_id=asset.id,
    )
    content = _storyboard(
        {
            "visual_description": "新的第一镜",
            "duration_seconds": 9,
            "dialogue_ref": "new-line",
        },
        {"visual_description": "新的第二镜"},
        {"visual_description": "新的第三镜", "dialogue_ref": "d3"},
        {"visual_description": "不该覆盖进行中"},
        {"visual_description": "不该覆盖生成中"},
        {"visual_description": "不该覆盖待审"},
    )

    first = materialize_all_shots(
        session, project_id=project.id, content_json=content, limit=8
    )
    second = materialize_all_shots(
        session, project_id=project.id, content_json=content, limit=8
    )

    shots = list_shots_for_project(session, project.id)
    assert first.shot_ids == second.shot_ids
    assert [shot.id for shot in shots] == [
        approved.id,
        failed.id,
        rejected.id,
        pending.id,
        generating.id,
        awaiting.id,
    ]
    assert shots[0].status == ShotStatus.PENDING
    assert shots[0].approved_video_asset_id is None
    assert shots[0].visual_description == "新的第一镜"
    assert shots[0].duration_seconds == 9
    assert shots[0].dialogue_ref == "new-line"
    assert shots[1].status == ShotStatus.PENDING
    assert shots[1].visual_description == "新的第二镜"
    assert shots[1].dialogue_ref is None
    assert shots[2].status == ShotStatus.PENDING
    assert shots[2].visual_description == "新的第三镜"
    assert shots[2].dialogue_ref == "d3"
    assert shots[3].status == ShotStatus.PENDING
    assert shots[3].visual_description == "进行中"
    assert shots[3].duration_seconds == 2.0
    assert shots[4].status == ShotStatus.GENERATING
    assert shots[4].visual_description == "生成中"
    assert shots[5].status == ShotStatus.AWAITING_REVIEW
    assert shots[5].visual_description == "待审"


def test_materialize_all_shots_caps_without_writing_truncation_event(session):
    project = create_project(session, title="t", source_prompt="p")
    session.flush()
    content = _storyboard(
        *[
            {"shot_number": 1, "visual_description": f"镜{index}"}
            for index in range(1, 10)
        ]
    )

    result = materialize_all_shots(
        session, project_id=project.id, content_json=content, limit=8
    )

    shots = list_shots_for_project(session, project.id)
    assert result.truncated is True
    assert result.original_count == 9
    assert result.kept_count == 8
    assert [shot.shot_number for shot in shots] == list(range(1, 9))
    assert [shot.id for shot in shots] == result.shot_ids
    assert shots[-1].visual_description == "镜8"
    progress = build_progress(session, project.id)
    assert all(event.event_type != "shots_truncated" for event in progress.events)


def test_get_or_create_shots_collapses_duplicate_numbers(session):
    project = create_project(session, title="t", source_prompt="p")
    session.flush()
    ids = get_or_create_shots(
        session,
        project_id=project.id,
        shots=[
            {"shot_number": 2, "visual_description": "先写入"},
            {"shot_number": 2, "visual_description": "后写入"},
        ],
    )
    shots = list_shots_for_project(session, project.id)
    assert ids[0] == ids[1]
    assert len(shots) == 1
    assert shots[0].visual_description == "先写入"
