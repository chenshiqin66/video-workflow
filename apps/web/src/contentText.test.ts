import { describe, expect, it } from "vitest";
import { dialogueLine, orderedArtifacts } from "./contentText";
import type { ArtifactRead } from "./types";

function artifact(
  type: string,
  version: number,
  content: Record<string, unknown>
): ArtifactRead {
  return {
    id: `${type}-${version}`,
    project_id: "p",
    artifact_type: type,
    title: type,
    version_number: version,
    status: "approved",
    content_json: content,
    schema_version: "1",
    created_by_task_id: null,
    created_at: "",
  };
}

describe("orderedArtifacts", () => {
  it("keeps the latest version and the content order", () => {
    const rows = orderedArtifacts([
      artifact("storyboard", 1, {}),
      artifact("research", 1, {}),
      artifact("research", 2, {}),
    ]);
    expect(rows.map((item) => item.id)).toEqual(["research-2", "storyboard-1"]);
  });
});

describe("dialogueLine", () => {
  it("finds the sentence by dialogue_ref", () => {
    const line = dialogueLine(
      [
        artifact("dialogue", 1, {
          segments: [
            { dialogue_ref: "dialogue-1", text: "窗台上的猫" },
            { dialogue_ref: "dialogue-2", text: "继续向前" },
          ],
        }),
      ],
      "dialogue-2"
    );
    expect(line).toBe("继续向前");
  });
});
