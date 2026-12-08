import enum


class ProjectStatus(str, enum.Enum):
    CREATED = "created"
    RUNNING = "running"
    AWAITING_REVIEW = "awaiting_review"
    CONTENT_APPROVED = "content_approved"
    AWAITING_SHOT_REVIEW = "awaiting_shot_review"
    SHOT_APPROVED = "shot_approved"
    SHOTS_APPROVED = "shots_approved"
    PARTIAL_FAILED = "partial_failed"
    READY_FOR_COMPOSE = "ready_for_compose"
    COMPOSED = "composed"
    FAILED = "failed"


class WorkflowRunStatus(str, enum.Enum):
    RUNNING = "running"
    AWAITING_REVIEW = "awaiting_review"
    CONTENT_APPROVED = "content_approved"
    AWAITING_SHOT_REVIEW = "awaiting_shot_review"
    SHOT_APPROVED = "shot_approved"
    SHOTS_APPROVED = "shots_approved"
    PARTIAL_FAILED = "partial_failed"
    READY_FOR_COMPOSE = "ready_for_compose"
    COMPOSED = "composed"
    FAILED = "failed"


class ArtifactType(str, enum.Enum):
    CREATIVE_BRIEF = "creative_brief"
    RESEARCH = "research"
    STORY_OUTLINE = "story_outline"
    SCRIPT = "script"
    DIALOGUE = "dialogue"
    STORYBOARD = "storyboard"
    CONTENT_BUNDLE = "content_bundle"
    VIDEO_PROMPT = "video_prompt"
    IMAGE_PROMPT = "image_prompt"


class ArtifactStatus(str, enum.Enum):
    DRAFT = "draft"
    PENDING_REVIEW = "pending_review"
    APPROVED = "approved"
    REJECTED = "rejected"
    SUPERSEDED = "superseded"


class GenerationJobStatus(str, enum.Enum):
    CREATED = "created"
    QUEUED = "queued"
    SUBMITTED = "submitted"
    RUNNING = "running"
    SUCCEEDED = "succeeded"
    FAILED = "failed"


class ReviewDecisionType(str, enum.Enum):
    APPROVE = "approve"
    REJECT = "reject"


class ShotStatus(str, enum.Enum):
    PENDING = "pending"
    GENERATING = "generating"
    AWAITING_REVIEW = "awaiting_review"
    APPROVED = "approved"
    REJECTED = "rejected"
    FAILED = "failed"


class ReferenceSlotStatus(str, enum.Enum):
    MISSING = "missing"
    GENERATING = "generating"
    READY = "ready"
    FAILED = "failed"


class MediaType(str, enum.Enum):
    IMAGE = "image"
    VIDEO = "video"
    AUDIO = "audio"
    COMPOSITION = "composition"


class AudioStatus(str, enum.Enum):
    PENDING = "pending"
    GENERATING = "generating"
    READY = "ready"
    SKIPPED = "skipped"
    FAILED = "failed"
