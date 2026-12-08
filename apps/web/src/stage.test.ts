import { describe, expect, it } from "vitest";
import {
  canSubmitReject,
  panelFor,
  shouldKeepPolling,
  shouldShowComposeButton,
} from "./stage";

describe("panelFor", () => {
  it("maps statuses", () => {
    expect(panelFor("running")).toBe("wait");
    expect(panelFor("content_approved")).toBe("wait");
    expect(panelFor("awaiting_review")).toBe("content_review");
    expect(panelFor("awaiting_shot_review")).toBe("shot_review");
    expect(panelFor("shots_approved")).toBe("audio_or_compose");
    expect(panelFor("composed")).toBe("composed");
    expect(panelFor("partial_failed")).toBe("partial_failed");
    expect(panelFor("failed")).toBe("failed");
  });
});

describe("guards", () => {
  it("rejects without redo_from", () => {
    expect(canSubmitReject(null)).toBe(false);
    expect(canSubmitReject("video")).toBe(true);
  });
  it("keeps polling during shot review", () => {
    expect(shouldKeepPolling("awaiting_shot_review")).toBe(true);
    expect(shouldKeepPolling("composed")).toBe(false);
  });
  it("compose button only when audio ready and not composed", () => {
    expect(
      shouldShowComposeButton({
        status: "shots_approved",
        audioStatuses: ["ready", "skipped"],
        compositionStatus: "idle",
      })
    ).toBe(true);
    expect(
      shouldShowComposeButton({
        status: "shots_approved",
        audioStatuses: ["pending"],
        compositionStatus: "idle",
      })
    ).toBe(false);
    expect(
      shouldShowComposeButton({
        status: "composed",
        audioStatuses: ["ready"],
        compositionStatus: "ready",
      })
    ).toBe(false);
  });
});
