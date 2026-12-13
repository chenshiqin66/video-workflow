import { useEffect, useMemo, useState } from "react";
import { Link, useNavigate, useParams } from "react-router-dom";
import { ArtifactBody } from "../ArtifactBody";
import {
  assetFileUrl,
  getProgress,
  getProject,
  getReferenceSlots,
  isAbortError,
  isApiError,
  postAudioRetry,
  postCompose,
  postReview,
  postShotRetry,
  postShotReview,
  type ReferenceSlotRead,
} from "../api";
import { ARTIFACT_LABEL, dialogueLine, orderedArtifacts } from "../contentText";
import {
  canSubmitReject,
  shouldKeepPolling,
  shouldShowComposeButton,
} from "../stage";
import type { GenerationJobRead, ProgressRead, ProjectRead } from "../types";

const POLL_MS = 2000;
const MISSING_NOTICE = "项目不存在";

const CONTENT_REDO = [
  ["brief", "需求"],
  ["research", "调研"],
  ["story", "故事"],
  ["script", "剧本"],
  ["dialogue", "台词"],
  ["storyboard", "分镜"],
] as const;

const SHOT_REDO = [
  ["first_frame", "首帧"],
  ["video", "视频"],
] as const;

type Section = "content" | "shots" | "film";

export function Studio() {
  const { projectId } = useParams();
  const navigate = useNavigate();
  const [project, setProject] = useState<ProjectRead | null>(null);
  const [progress, setProgress] = useState<ProgressRead | null>(null);
  const [section, setSection] = useState<Section>("content");
  const [sectionChosen, setSectionChosen] = useState(false);
  const [slots, setSlots] = useState<Record<string, ReferenceSlotRead[]>>({});
  const [selectedShotId, setSelectedShotId] = useState<string | null>(null);
  const [pollError, setPollError] = useState<string | null>(null);
  const [actionError, setActionError] = useState<string | null>(null);
  const [busy, setBusy] = useState(false);
  const [contentRedo, setContentRedo] = useState("");
  const [contentComment, setContentComment] = useState("");
  const [shotRedo, setShotRedo] = useState("");
  const [shotComment, setShotComment] = useState("");

  useEffect(() => {
    if (!projectId) {
      goHome(navigate, MISSING_NOTICE);
      return;
    }
    let cancelled = false;
    void getProject(projectId)
      .then((data) => {
        if (!cancelled) {
          setProject(data);
        }
      })
      .catch((error: unknown) => {
        if (!cancelled && isMissingProject(error)) {
          goHome(navigate, MISSING_NOTICE);
        }
      });
    return () => {
      cancelled = true;
    };
  }, [projectId, navigate]);

  useEffect(() => {
    if (!projectId) {
      return;
    }
    let cancelled = false;
    let stopped = false;
    let intervalId: ReturnType<typeof setInterval> | undefined;
    let abortController: AbortController | null = null;
    const stopPolling = () => {
      stopped = true;
      abortController?.abort();
      if (intervalId !== undefined) {
        clearInterval(intervalId);
      }
    };
    const poll = async () => {
      if (stopped || document.visibilityState !== "visible") {
        return;
      }
      abortController?.abort();
      abortController = new AbortController();
      try {
        const data = await getProgress(projectId, abortController.signal);
        if (cancelled || abortController.signal.aborted) {
          return;
        }
        setProgress(data);
        setPollError(null);
        if (!sectionChosen) {
          setSection(sectionFor(data.status));
        }
        if (!shouldKeepPolling(data.status)) {
          stopPolling();
        }
      } catch (error) {
        if (cancelled || abortController.signal.aborted || isAbortError(error)) {
          return;
        }
        if (isMissingProject(error)) {
          stopPolling();
          goHome(navigate, MISSING_NOTICE);
          return;
        }
        setPollError("进度暂时读不到");
      }
    };
    intervalId = setInterval(() => {
      void poll();
    }, POLL_MS);
    void poll();
    return () => {
      cancelled = true;
      stopPolling();
    };
  }, [projectId, navigate, sectionChosen]);

  const shots = useMemo(
    () =>
      [...(progress?.shots ?? [])].sort(
        (left, right) => left.shot_number - right.shot_number
      ),
    [progress]
  );
  const artifacts = useMemo(
    () => orderedArtifacts(progress?.artifacts ?? []),
    [progress]
  );
  const selected =
    shots.find((shot) => shot.id === selectedShotId) ?? shots[0] ?? null;

  useEffect(() => {
    let cancelled = false;
    void Promise.all(
      shots.map(async (shot) => [shot.id, await getReferenceSlots(shot.id)] as const)
    ).then((rows) => {
      if (!cancelled) {
        setSlots(Object.fromEntries(rows));
      }
    });
    return () => {
      cancelled = true;
    };
  }, [shots]);

  async function approveContent(decision: "approve" | "reject") {
    if (!projectId || busy) {
      return;
    }
    if (decision === "reject" && !canSubmitReject(contentRedo)) {
      return;
    }
    setBusy(true);
    setActionError(null);
    try {
      await postReview(projectId, {
        decision,
        comment: contentComment.trim() || null,
        redo_from: decision === "reject" ? contentRedo : null,
      });
      setProgress(await getProgress(projectId));
    } catch (error) {
      setActionError(messageOf(error));
    } finally {
      setBusy(false);
    }
  }

  async function reviewShot(decision: "approve" | "reject") {
    if (!projectId || !selected || busy) {
      return;
    }
    if (decision === "reject" && !canSubmitReject(shotRedo)) {
      return;
    }
    setBusy(true);
    setActionError(null);
    try {
      await postShotReview(projectId, {
        shot_id: selected.id,
        decision,
        comment: shotComment.trim() || null,
        redo_from: decision === "reject" ? shotRedo : null,
      });
      const next = await getProgress(projectId);
      setProgress(next);
      const waiting = next.shots.find((shot) => shot.status === "awaiting_review");
      if (waiting) {
        setSelectedShotId(waiting.id);
      }
    } catch (error) {
      setActionError(messageOf(error));
    } finally {
      setBusy(false);
    }
  }

  async function runAction(action: () => Promise<unknown>) {
    if (busy) {
      return;
    }
    setBusy(true);
    setActionError(null);
    try {
      await action();
      if (projectId) {
        setProgress(await getProgress(projectId));
      }
    } catch (error) {
      setActionError(messageOf(error));
    } finally {
      setBusy(false);
    }
  }

  const frame = selected
    ? (slots[selected.id] ?? []).find((slot) => slot.slot_type === "first_frame")
    : undefined;
  const videoId = selected
    ? selected.approved_video_asset_id ?? selected.preview_video_asset_id
    : null;

  return (
    <div className="studio">
      <aside className="studio-nav">
        <p className="mark">片场</p>
        <h1>{project?.title ?? "加载中…"}</h1>
        <button
          type="button"
          aria-pressed={section === "content"}
          onClick={() => choose("content")}
        >
          内容
        </button>
        <button
          type="button"
          aria-pressed={section === "shots"}
          onClick={() => choose("shots")}
        >
          镜头
        </button>
        <button
          type="button"
          aria-pressed={section === "film"}
          onClick={() => choose("film")}
        >
          成片
        </button>
        <p className="muted">
          {progress?.status ?? "—"}
          <br />
          声音 {progress?.audio_status ?? "—"}
          <br />
          成片 {progress?.composition_status ?? "—"}
        </p>
        <Link to="/">回首页</Link>
      </aside>
      <main className="studio-main">
        {pollError ? <p className="banner banner-info">{pollError}</p> : null}
        {actionError ? (
          <p className="banner banner-error" role="alert">
            {actionError}
          </p>
        ) : null}
        {progress?.workflow_run?.last_error ? (
          <p className="banner banner-error">{progress.workflow_run.last_error}</p>
        ) : null}
        {!progress ? <p>正在读取项目…</p> : null}
        {progress && section === "content" ? (
          <section>
            <h2>内容</h2>
            <p className="muted">
              调研、故事、剧本、台词、分镜都在这里看。批准一次整份内容；驳回要选从哪一步重做。
            </p>
            {artifacts.length === 0 ? <p>内容还没写出来。</p> : null}
            {artifacts.map((artifact) => (
              <article key={artifact.id} className="artifact">
                <header>
                  <h2>
                    {ARTIFACT_LABEL[artifact.artifact_type] ?? artifact.artifact_type}
                  </h2>
                  <p className="muted">
                    {artifact.status} · 第 {artifact.version_number} 版
                  </p>
                </header>
                <ArtifactBody artifact={artifact} artifacts={artifacts} />
              </article>
            ))}
            {progress.status === "awaiting_review" ? (
              <div className="dock">
                <label>
                  驳回时从哪重做
                  <select
                    value={contentRedo}
                    onChange={(event) => setContentRedo(event.target.value)}
                  >
                    <option value="">请选择</option>
                    {CONTENT_REDO.map(([value, label]) => (
                      <option key={value} value={value}>
                        {label}
                      </option>
                    ))}
                  </select>
                </label>
                <label>
                  意见
                  <input
                    value={contentComment}
                    onChange={(event) => setContentComment(event.target.value)}
                  />
                </label>
                <button
                  type="button"
                  disabled={busy || !canSubmitReject(contentRedo)}
                  onClick={() => void approveContent("reject")}
                >
                  驳回
                </button>
                <button
                  type="button"
                  disabled={busy}
                  onClick={() => void approveContent("approve")}
                >
                  批准内容
                </button>
              </div>
            ) : (
              <p className="muted">当前不在内容审核。状态：{progress.status}</p>
            )}
          </section>
        ) : null}
        {progress && section === "shots" ? (
          <section className="desk">
            <div>
              {shots.length === 0 ? <p>镜头还没拆出来。</p> : null}
              {shots.map((shot) => (
                <button
                  key={shot.id}
                  type="button"
                  className="shot-pick"
                  aria-pressed={selected?.id === shot.id}
                  onClick={() => setSelectedShotId(shot.id)}
                >
                  镜头 {shot.shot_number}
                  <small>
                    {shot.duration_seconds ?? "—"} 秒 · {shot.status} · 声音{" "}
                    {shot.audio_status}
                  </small>
                </button>
              ))}
            </div>
            {selected ? (
              <>
                <div>
                  <div className="stage-media">
                    {frame?.selected_asset_id ? (
                      <img
                        alt={`镜头 ${selected.shot_number} 首帧`}
                        src={assetFileUrl(frame.selected_asset_id)}
                      />
                    ) : (
                      <p>首帧还没有</p>
                    )}
                  </div>
                  {selected.audio_asset_id ? (
                    <audio controls src={assetFileUrl(selected.audio_asset_id)} />
                  ) : (
                    <p className="muted">对白声音：{selected.audio_status}</p>
                  )}
                  {videoId ? (
                    <video controls src={assetFileUrl(videoId)} />
                  ) : (
                    <p className="muted">视频还没有</p>
                  )}
                  <p>{selected.visual_description}</p>
                  <p>
                    {dialogueLine(artifacts, selected.dialogue_ref) ||
                      selected.dialogue_ref ||
                      "这镜没有对白"}
                  </p>
                  <JobNotes
                    jobs={jobsForShot(progress.generation_jobs, selected.shot_number)}
                  />
                </div>
                <aside className="card">
                  <h2>镜头 {selected.shot_number}</h2>
                  <p className="muted">
                    首帧槽 {frame?.status ?? "无"} ·{" "}
                    {frame?.selected_asset_id ? "已有图" : "没有图"}
                  </p>
                  <p className="muted">
                    正在看的视频{" "}
                    {videoId ?? "还没有视频素材"}
                  </p>
                  {selected.status === "awaiting_review" ? (
                    <>
                      <label>
                        驳回时重做
                        <select
                          value={shotRedo}
                          onChange={(event) => setShotRedo(event.target.value)}
                        >
                          <option value="">请选择</option>
                          {SHOT_REDO.map(([value, label]) => (
                            <option key={value} value={value}>
                              {label}
                            </option>
                          ))}
                        </select>
                      </label>
                      <label>
                        意见
                        <input
                          value={shotComment}
                          onChange={(event) => setShotComment(event.target.value)}
                        />
                      </label>
                      <div className="actions">
                        <button
                          type="button"
                          disabled={busy}
                          onClick={() => void reviewShot("approve")}
                        >
                          通过这一镜
                        </button>
                        <button
                          type="button"
                          disabled={busy || !canSubmitReject(shotRedo)}
                          onClick={() => void reviewShot("reject")}
                        >
                          驳回这一镜
                        </button>
                      </div>
                    </>
                  ) : (
                    <p>这一镜现在是 {selected.status}，不能审。</p>
                  )}
                  {selected.status === "failed" ? (
                    <button
                      type="button"
                      disabled={busy}
                      onClick={() => void runAction(() => postShotRetry(selected.id))}
                    >
                      重试这一镜
                    </button>
                  ) : null}
                  {selected.audio_status === "failed" ? (
                    <button
                      type="button"
                      disabled={busy}
                      onClick={() => void runAction(() => postAudioRetry(selected.id))}
                    >
                      重试对白
                    </button>
                  ) : null}
                </aside>
              </>
            ) : null}
          </section>
        ) : null}
        {progress && section === "film" ? (
          <section>
            <h2>成片</h2>
            <p>
              已通过 {shots.filter((shot) => shot.status === "approved").length} /{" "}
              {shots.length} 镜。声音{" "}
              {shots
                .map((shot) => `${shot.shot_number}:${shot.audio_status}`)
                .join("，") || "还没有镜头"}
              。
            </p>
            {progress.composition_asset_id ? (
              <>
                <video
                  controls
                  src={assetFileUrl(progress.composition_asset_id)}
                />
                <p>
                  <a href={assetFileUrl(progress.composition_asset_id, true)}>
                    下载成片
                  </a>
                </p>
              </>
            ) : (
              <p className="muted">还没有成片文件。</p>
            )}
            {shouldShowComposeButton({
              status: progress.status,
              audioStatuses: shots.map((shot) => shot.audio_status),
              compositionStatus: progress.composition_status,
            }) ? (
              <button
                type="button"
                disabled={busy}
                onClick={() =>
                  void runAction(() => postCompose(projectId ?? ""))
                }
              >
                确认合成
              </button>
            ) : null}
          </section>
        ) : null}
      </main>
    </div>
  );

  function choose(next: Section) {
    setSectionChosen(true);
    setSection(next);
  }
}

function JobNotes({ jobs }: { jobs: GenerationJobRead[] }) {
  if (jobs.length === 0) {
    return null;
  }
  return (
    <ul>
      {jobs.map((job) => (
        <li key={job.id}>
          {job.job_type} · {job.status}
          {job.provider ? ` · 记录为 ${job.provider}` : ""}
          {job.error_message ? ` · ${job.error_message}` : ""}
        </li>
      ))}
    </ul>
  );
}

function jobsForShot(jobs: GenerationJobRead[], shotNumber: number) {
  const marker = `:shot${shotNumber}:`;
  return jobs.filter((job) => job.idempotency_key.includes(marker));
}

function sectionFor(status: string): Section {
  if (status === "composed" || status === "shots_approved") {
    return "film";
  }
  if (status === "awaiting_shot_review" || status === "partial_failed") {
    return "shots";
  }
  return "content";
}

function goHome(navigate: ReturnType<typeof useNavigate>, notice: string) {
  navigate("/", { state: { notice } });
}

function isMissingProject(error: unknown): boolean {
  return isApiError(error) && error.status === 404;
}

function messageOf(error: unknown): string {
  return error instanceof Error ? error.message : "操作失败";
}
