export type ProjectRead = {
  id: string;
  title: string;
  source_prompt: string;
  status: string;
  target_duration: number;
  aspect_ratio: string;
  resolution: string;
  frame_rate: number;
  language: string;
  created_at: string;
  updated_at: string;
};

export type WorkflowRunRead = {
  id: string;
  project_id: string;
  thread_id: string;
  status: string;
  current_stage: string;
  started_at: string;
  finished_at: string | null;
  last_error: string | null;
};

export type ArtifactRead = {
  id: string;
  project_id: string;
  artifact_type: string;
  title: string;
  version_number: number;
  status: string;
  content_json: Record<string, unknown>;
  schema_version: string;
  created_by_task_id: string | null;
  created_at: string;
};

export type GenerationJobRead = {
  id: string;
  project_id: string;
  workflow_run_id: string;
  job_type: string;
  status: string;
  idempotency_key: string;
  provider: string | null;
  provider_task_id: string | null;
  request_summary: string | null;
  result_uri: string | null;
  error_message: string | null;
  created_at: string;
  updated_at: string;
};

export type ShotRead = {
  id: string;
  project_id: string;
  shot_number: number;
  duration_seconds: number | null;
  visual_description: string | null;
  dialogue_ref: string | null;
  status: string;
  approved_video_asset_id: string | null;
  preview_video_asset_id: string | null;
  audio_status: string;
  audio_asset_id: string | null;
  sort_order: number;
  created_at: string;
  updated_at: string;
};

export type ProgressRead = {
  project_id: string;
  status: string;
  current_stage: string | null;
  workflow_run: WorkflowRunRead | null;
  artifacts: ArtifactRead[];
  generation_jobs: GenerationJobRead[];
  shots: ShotRead[];
  audio_status: string;
  composition_status: string;
  composition_asset_id: string | null;
};

export type ReviewDecision = "approve" | "reject";

export type ReviewPayload = {
  decision: ReviewDecision;
  comment?: string | null;
  redo_from?: string | null;
};

export type ShotReviewPayload = ReviewPayload & {
  shot_id: string;
};
