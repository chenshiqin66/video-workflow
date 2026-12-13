import type {
  ProgressRead,
  ProjectRead,
  ReviewPayload,
  ShotReviewPayload,
  WorkflowRunRead,
} from "./types";

const API_PREFIX = "/api/v1";

export class ApiError extends Error {
  readonly status: number;
  readonly detail: unknown;

  constructor(status: number, detail: unknown, message: string) {
    super(message);
    this.name = "ApiError";
    this.status = status;
    this.detail = detail;
  }
}

export function isApiError(error: unknown): error is ApiError {
  return error instanceof ApiError;
}

export function isAbortError(error: unknown): boolean {
  return error instanceof Error && error.name === "AbortError";
}

export function formatDetail(detail: unknown): string {
  if (detail == null) {
    return "请求失败";
  }
  if (typeof detail === "string") {
    return detail;
  }
  if (Array.isArray(detail)) {
    const parts = detail.map((item) => formatDetailItem(item)).filter(Boolean);
    return parts.join("；") || "请求失败";
  }
  if (typeof detail === "object") {
    const record = detail as Record<string, unknown>;
    if (typeof record.message === "string" && record.message.trim()) {
      return record.message;
    }
    if ("detail" in record) {
      return formatDetail(record.detail);
    }
    try {
      return JSON.stringify(detail);
    } catch {
      return "请求失败";
    }
  }
  return String(detail);
}

function formatDetailItem(item: unknown): string {
  if (item && typeof item === "object" && "msg" in item) {
    const record = item as Record<string, unknown>;
    const loc = Array.isArray(record.loc)
      ? record.loc.filter((part) => part !== "body").join(".")
      : "";
    return loc ? `${loc}: ${String(record.msg)}` : String(record.msg);
  }
  return formatDetail(item);
}

export async function jsonFetch<T>(
  path: string,
  init?: RequestInit
): Promise<T> {
  let response: Response;
  try {
    response = await fetch(`${API_PREFIX}${path}`, {
      ...init,
      headers: {
        Accept: "application/json",
        ...(init?.body ? { "Content-Type": "application/json" } : {}),
        ...init?.headers,
      },
    });
  } catch (error) {
    if (isAbortError(error)) {
      throw error;
    }
    throw new ApiError(0, "网络错误", "网络错误");
  }

  const text = await response.text();
  let body: unknown = null;
  if (text) {
    try {
      body = JSON.parse(text) as unknown;
    } catch {
      body = text;
    }
  }

  if (!response.ok) {
    const detail =
      body && typeof body === "object" && "detail" in body
        ? (body as { detail: unknown }).detail
        : body;
    throw new ApiError(response.status, detail, formatDetail(detail));
  }

  return body as T;
}

export type ReferenceSlotRead = {
  id: string;
  project_id: string;
  shot_id: string;
  slot_type: string;
  required: boolean;
  status: string;
  selected_asset_id: string | null;
};

export function getReferenceSlots(shotId: string): Promise<ReferenceSlotRead[]> {
  return jsonFetch<ReferenceSlotRead[]>(`/shots/${shotId}/reference-slots`);
}

export function assetFileUrl(id: string, download = false): string {
  const path = `/api/v1/assets/${id}/file`;
  return download ? `${path}?download=1` : path;
}

export function createProject(body: {
  title: string;
  source_prompt: string;
}): Promise<ProjectRead> {
  return jsonFetch<ProjectRead>("/projects", {
    method: "POST",
    body: JSON.stringify(body),
  });
}

export function getProject(projectId: string): Promise<ProjectRead> {
  return jsonFetch<ProjectRead>(`/projects/${projectId}`);
}

export function startRun(projectId: string): Promise<WorkflowRunRead> {
  return jsonFetch<WorkflowRunRead>(`/projects/${projectId}/runs`, {
    method: "POST",
  });
}

export function getProgress(
  projectId: string,
  signal?: AbortSignal
): Promise<ProgressRead> {
  return jsonFetch<ProgressRead>(`/projects/${projectId}/progress`, { signal });
}

export function postCompose(projectId: string): Promise<unknown> {
  return jsonFetch(`/projects/${projectId}/compose`, {
    method: "POST",
  });
}

export function postShotRetry(shotId: string): Promise<unknown> {
  return jsonFetch(`/shots/${shotId}/retry`, {
    method: "POST",
  });
}

export function postAudioRetry(shotId: string): Promise<unknown> {
  return jsonFetch(`/shots/${shotId}/audio-retry`, {
    method: "POST",
  });
}

export function postReview(
  projectId: string,
  payload: ReviewPayload
): Promise<unknown> {
  return jsonFetch(`/projects/${projectId}/reviews`, {
    method: "POST",
    body: JSON.stringify(payload),
  });
}

export function postShotReview(
  projectId: string,
  payload: ShotReviewPayload
): Promise<unknown> {
  return jsonFetch(`/projects/${projectId}/shot-reviews`, {
    method: "POST",
    body: JSON.stringify(payload),
  });
}
