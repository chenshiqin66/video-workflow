import type { ArtifactRead } from "./types";

export const ARTIFACT_ORDER = [
  "research",
  "story_outline",
  "script",
  "dialogue",
  "storyboard",
  "video_prompt",
] as const;

export const ARTIFACT_LABEL: Record<string, string> = {
  research: "调研",
  story_outline: "故事",
  script: "剧本",
  dialogue: "台词",
  storyboard: "分镜",
  video_prompt: "视频提示词",
};

export function orderedArtifacts(artifacts: ArtifactRead[]): ArtifactRead[] {
  const latest = new Map<string, ArtifactRead>();
  for (const artifact of artifacts) {
    const previous = latest.get(artifact.artifact_type);
    if (!previous || artifact.version_number >= previous.version_number) {
      latest.set(artifact.artifact_type, artifact);
    }
  }
  const main = ARTIFACT_ORDER.filter((type) => type !== "video_prompt").flatMap(
    (type) => {
      const artifact = latest.get(type);
      return artifact ? [artifact] : [];
    }
  );
  const prompts = artifacts
    .filter((artifact) => artifact.artifact_type === "video_prompt")
    .sort((left, right) => left.version_number - right.version_number);
  return [...main, ...prompts];
}

export function dialogueLine(
  artifacts: ArtifactRead[],
  dialogueRef: string | null | undefined
): string {
  if (!dialogueRef) {
    return "";
  }
  const dialogue = orderedArtifacts(artifacts).find(
    (artifact) => artifact.artifact_type === "dialogue"
  );
  const segments = dialogue?.content_json.segments;
  if (!Array.isArray(segments)) {
    return "";
  }
  for (const item of segments) {
    if (!item || typeof item !== "object") {
      continue;
    }
    const record = item as Record<string, unknown>;
    if (record.dialogue_ref === dialogueRef) {
      return textOf(record.text);
    }
  }
  return "";
}

export function textOf(value: unknown): string {
  if (typeof value === "string") {
    return value;
  }
  if (typeof value === "number" || typeof value === "boolean") {
    return String(value);
  }
  return "";
}

export function stringList(value: unknown): string[] {
  if (!Array.isArray(value)) {
    return [];
  }
  return value.map((item) => textOf(item)).filter(Boolean);
}
