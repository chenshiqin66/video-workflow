export type Panel =
  | "wait"
  | "content_review"
  | "shot_review"
  | "audio_or_compose"
  | "composed"
  | "partial_failed"
  | "failed";

const WAIT_STATUSES = new Set([
  "created",
  "running",
  "content_approved",
  "ready_for_compose",
  "shot_approved",
]);

const PANEL_BY_STATUS: Record<string, Panel> = {
  awaiting_review: "content_review",
  awaiting_shot_review: "shot_review",
  shots_approved: "audio_or_compose",
  composed: "composed",
  partial_failed: "partial_failed",
  failed: "failed",
};

export function panelFor(status: string): Panel {
  if (WAIT_STATUSES.has(status)) {
    return "wait";
  }
  return PANEL_BY_STATUS[status] ?? "wait";
}

export function canSubmitReject(
  redoFrom: string | null | undefined
): boolean {
  return Boolean(redoFrom);
}

export function shouldKeepPolling(status: string): boolean {
  return status !== "composed" && status !== "failed";
}

export function shouldShowComposeButton(args: {
  status: string;
  audioStatuses: string[];
  compositionStatus: string;
}): boolean {
  if (args.status !== "shots_approved") {
    return false;
  }
  if (args.compositionStatus !== "idle" && args.compositionStatus !== "failed") {
    return false;
  }
  return args.audioStatuses.every(
    (audioStatus) => audioStatus === "ready" || audioStatus === "skipped"
  );
}
