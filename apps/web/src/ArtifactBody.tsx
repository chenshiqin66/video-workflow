import type { ArtifactRead } from "./types";
import { dialogueLine, stringList, textOf } from "./contentText";

export function ArtifactBody({
  artifact,
  artifacts,
}: {
  artifact: ArtifactRead;
  artifacts: ArtifactRead[];
}) {
  const content = artifact.content_json;
  if (artifact.artifact_type === "creative_brief") {
    return <Brief content={content} />;
  }
  if (artifact.artifact_type === "research") {
    return (
      <div className="artifact-grid">
        <Field title="要点" items={stringList(content.key_points)} />
        <Sources value={content.sources} />
        <Field title="事实" items={stringList(content.facts)} />
        <Field title="推断" items={stringList(content.inferences)} />
      </div>
    );
  }
  if (artifact.artifact_type === "story_outline") {
    return (
      <div className="stack">
        <p>{textOf(content.premise)}</p>
        <p>冲突：{textOf(content.conflict)}</p>
        <ol>
          {stringList(content.beats).map((beat) => (
            <li key={beat}>{beat}</li>
          ))}
        </ol>
        <p>情绪：{textOf(content.emotional_arc)}</p>
      </div>
    );
  }
  if (artifact.artifact_type === "script") {
    return <Scenes value={content.scenes} />;
  }
  if (artifact.artifact_type === "dialogue") {
    return <Lines value={content.segments} />;
  }
  if (artifact.artifact_type === "storyboard") {
    return <Board value={content.shots} artifacts={artifacts} />;
  }
  if (artifact.artifact_type === "video_prompt") {
    return (
      <div className="stack">
        <p>镜头 {textOf(content.shot_number)}</p>
        <p>{textOf(content.prompt)}</p>
      </div>
    );
  }
  return <Brief content={content} />;
}

function Brief({ content }: { content: Record<string, unknown> }) {
  const constraints = content.constraints;
  const rows =
    constraints && typeof constraints === "object"
      ? Object.entries(constraints as Record<string, unknown>)
      : [];
  return (
    <div className="stack">
      <p>{textOf(content.objective) || textOf(content.source_prompt)}</p>
      {rows.length > 0 ? (
        <ul>
          {rows.map(([key, value]) => (
            <li key={key}>
              {key}：{textOf(value)}
            </li>
          ))}
        </ul>
      ) : null}
    </div>
  );
}

function Field({ title, items }: { title: string; items: string[] }) {
  return (
    <section className="card">
      <h3>{title}</h3>
      {items.length === 0 ? <p className="muted">没有</p> : null}
      <ul>
        {items.map((item) => (
          <li key={item}>{item}</li>
        ))}
      </ul>
    </section>
  );
}

function Sources({ value }: { value: unknown }) {
  const sources = Array.isArray(value) ? value : [];
  return (
    <section className="card">
      <h3>来源</h3>
      {sources.length === 0 ? <p className="muted">没有来源</p> : null}
      {sources.map((item, index) => {
        const record =
          item && typeof item === "object"
            ? (item as Record<string, unknown>)
            : {};
        return (
          <p key={textOf(record.url) || String(index)}>
            {textOf(record.title) || "未命名来源"}
            {record.placeholder ? " · 占位" : ""}
          </p>
        );
      })}
    </section>
  );
}

function Scenes({ value }: { value: unknown }) {
  const scenes = Array.isArray(value) ? value : [];
  return (
    <div className="stack">
      {scenes.map((item, index) => {
        const scene =
          item && typeof item === "object"
            ? (item as Record<string, unknown>)
            : {};
        return (
          <article className="card" key={textOf(scene.scene_number) || index}>
            <h3>
              场 {textOf(scene.scene_number) || index + 1} · {textOf(scene.setting)}
            </h3>
            <p>动作：{textOf(scene.action)}</p>
            <p>旁白：{textOf(scene.narration)}</p>
          </article>
        );
      })}
    </div>
  );
}

function Lines({ value }: { value: unknown }) {
  const lines = Array.isArray(value) ? value : [];
  return (
    <div className="stack">
      {lines.map((item, index) => {
        const line =
          item && typeof item === "object"
            ? (item as Record<string, unknown>)
            : {};
        return (
          <article className="card" key={textOf(line.dialogue_ref) || index}>
            <h3>
              {textOf(line.speaker) || "未署名"} · {textOf(line.dialogue_ref)}
            </h3>
            <p>{textOf(line.text)}</p>
          </article>
        );
      })}
    </div>
  );
}

function Board({
  value,
  artifacts,
}: {
  value: unknown;
  artifacts: ArtifactRead[];
}) {
  const shots = Array.isArray(value) ? value : [];
  return (
    <div className="stack">
      {shots.map((item, index) => {
        const shot =
          item && typeof item === "object"
            ? (item as Record<string, unknown>)
            : {};
        const ref = textOf(shot.dialogue_ref);
        const line = dialogueLine(artifacts, ref);
        return (
          <article className="card" key={textOf(shot.shot_number) || index}>
            <h3>
              镜头 {textOf(shot.shot_number) || index + 1} ·{" "}
              {textOf(shot.duration_seconds)} 秒
            </h3>
            <p>{textOf(shot.visual_description)}</p>
            <p className="muted">
              {ref}
              {line ? ` · ${line}` : ""}
            </p>
          </article>
        );
      })}
    </div>
  );
}
