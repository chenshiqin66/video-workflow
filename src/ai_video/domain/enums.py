import enum


class ProjectStatus(str, enum.Enum):
    CREATED = "created"
    RUNNING = "running"
    AWAITING_REVIEW = "awaiting_review"
    CONTENT_APPROVED = "content_approved"
    READY_FOR_COMPOSE = "ready_for_compose"
    FAILED = "failed"


class WorkflowRunStatus(str, enum.Enum):
    RUNNING = "running"
    AWAITING_REVIEW = "awaiting_review"
    CONTENT_APPROVED = "content_approved"
    READY_FOR_COMPOSE = "ready_for_compose"
    FAILED = "failed"


class ArtifactType(str, enum.Enum):
    CREATIVE_BRIEF = "creative_brief"
    RESEARCH = "research"
    STORY_OUTLINE = "story_outline"
    SCRIPT = "script"
    DIALOGUE = "dialogue"
    STORYBOARD = "storyboard"
    CONTENT_BUNDLE = "content_bundle"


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
