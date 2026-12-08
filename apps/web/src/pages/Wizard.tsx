import { useEffect, useMemo, useState } from "react";
import { Link, useNavigate, useParams } from "react-router-dom";
import {
  ApiError,
  assetFileUrl,
  getProgress,
  getProject,
  isAbortError,
  isApiError,
  postAudioRetry,
  postCompose,
  postReview,
  postShotRetry,
  postShotReview,
} from "../api";
import {
  canSubmitReject,
  panelFor,
  shouldKeepPolling,
  shouldShowComposeButton,
} from "../stage";
import type { ArtifactRead, ProgressRead, ProjectRead, ShotRead } from "../types";

const POLL_MS = 2000;
const MISSING_NOTICE = "项目不存在";

const CONTENT_REDO_FROM = [
  { value: "brief", label: "创意简报" },
  { value: "research", label: "调研" },
  { value: "story", label: "故事" },
  { value: "script", label: "剧本" },
  { value: "dialogue", label: "对白" },
  { value: "storyboard", label: "分镜" },
] as const;

const SHOT_REDO_FROM = [
  { value: "first_frame", label: "首帧" },
  { value: "video", label: "视频" },
] as const;

const JOB_DONE = new Set(["succeeded", "failed"]);

export function Wizard() {
  const { projectId } = useParams();
  const navigate = useNavigate();
  const [project, setProject] = useState<ProjectRead | null>(null);
  const [progress, setProgress] = useState<ProgressRead | null>(null);
  const [pollError, setPollError] = useState<string | null>(null);
  const [actionError, setActionError] = useState<string | null>(null);
  const [busy, setBusy] = useState(false);
  const [contentRedoFrom, setContentRedoFrom] = useState("");
  const [contentComment, setContentComment] = useState("");
  const [shotRedoFrom, setShotRedoFrom] = useState<Record<string, string>>({});
  const [shotComment, setShotComment] = useState<Record<string, string>>({});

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
        if (cancelled) {
          return;
        }
        if (isMissingProject(error)) {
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
      abortController = null;
      if (intervalId !== undefined) {
        clearInterval(intervalId);
        intervalId = undefined;
      }
    };

    const poll = async () => {
      if (stopped || document.visibilityState !== "visible") {
        return;
      }
      abortController?.abort();
      abortController = new AbortController();
      const signal = abortController.signal;
      try {
        const data = await getProgress(projectId, signal);
        if (cancelled || signal.aborted) {
          return;
        }
        setProgress(data);
        setPollError(null);
        if (!shouldKeepPolling(data.status)) {
          stopPolling();
        }
      } catch (error) {
        if (cancelled || signal.aborted || isAbortError(error)) {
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
  }, [projectId, navigate]);

  const panel = progress ? panelFor(progress.status) : "wait";
  const pendingArtifacts = useMemo(
    () =>
      (progress?.artifacts ?? []).filter(
        (artifact) => artifact.status === "pending_review"
      ),
    [progress]
  );
  const shots = useMemo(
    () =>
      [...(progress?.shots ?? [])].sort(
        (left, right) => left.shot_number - right.shot_number
      ),
    [progress]
  );
  const activeJobs = useMemo(
    () =>
      (progress?.generation_jobs ?? []).filter(
        (job) => !JOB_DONE.has(job.status)
      ),
    [progress]
  );

  async function handleContentReview(decision: "approve" | "reject") {
    if (!projectId || busy) {
      return;
    }
    if (decision === "reject" && !canSubmitReject(contentRedoFrom)) {
      return;
    }
    setBusy(true);
    setActionError(null);
    try {
      await postReview(projectId, {
        decision,
        comment: contentComment.trim() || null,
        redo_from: decision === "reject" ? contentRedoFrom : null,
      });
      setContentComment("");
      setContentRedoFrom("");
      const data = await getProgress(projectId);
      setProgress(data);
    } catch (error) {
      setActionError(actionMessage(error));
    } finally {
      setBusy(false);
    }
  }

  async function refreshProgress() {
    if (!projectId) {
      return;
    }
    const data = await getProgress(projectId);
    setProgress(data);
  }

  async function handleCompose() {
    if (!projectId || busy || !progress) {
      return;
    }
    if (
      !shouldShowComposeButton({
        status: progress.status,
        audioStatuses: shots.map((shot) => shot.audio_status),
        compositionStatus: progress.composition_status,
      })
    ) {
      return;
    }
    setBusy(true);
    setActionError(null);
    try {
      await postCompose(projectId);
      await refreshProgress();
    } catch (error) {
      setActionError(actionMessage(error));
    } finally {
      setBusy(false);
    }
  }

  async function handleAudioRetry(shot: ShotRead) {
    if (!projectId || busy) {
      return;
    }
    setBusy(true);
    setActionError(null);
    try {
      await postAudioRetry(shot.id);
      await refreshProgress();
    } catch (error) {
      setActionError(actionMessage(error));
    } finally {
      setBusy(false);
    }
  }

  async function handleShotRetry(shot: ShotRead) {
    if (!projectId || busy) {
      return;
    }
    setBusy(true);
    setActionError(null);
    try {
      await postShotRetry(shot.id);
      await refreshProgress();
    } catch (error) {
      setActionError(actionMessage(error));
    } finally {
      setBusy(false);
    }
  }

  async function handleShotReview(
    shot: ShotRead,
    decision: "approve" | "reject"
  ) {
    if (!projectId || busy) {
      return;
    }
    const redoFrom = shotRedoFrom[shot.id] ?? "";
    if (decision === "reject" && !canSubmitReject(redoFrom)) {
      return;
    }
    setBusy(true);
    setActionError(null);
    try {
      await postShotReview(projectId, {
        shot_id: shot.id,
        decision,
        comment: (shotComment[shot.id] ?? "").trim() || null,
        redo_from: decision === "reject" ? redoFrom : null,
      });
      const data = await getProgress(projectId);
      setProgress(data);
    } catch (error) {
      setActionError(actionMessage(error));
    } finally {
      setBusy(false);
    }
  }

  return (
    <div className="page wizard">
      <header className="topbar">
        <div>
          <h1>{project?.title ?? "加载中…"}</h1>
          <p className="meta">
            状态 {progress?.status ?? "—"} · 阶段{" "}
            {progress?.current_stage ?? "—"} · 声音{" "}
            {progress?.audio_status ?? "—"} · 成片{" "}
            {progress?.composition_status ?? "—"}
          </p>
        </div>
        <Link to="/">返回首页</Link>
      </header>

      {pollError ? <p className="banner banner-info">{pollError}</p> : null}
      {actionError ? (
        <p className="banner banner-error" role="alert">
          {actionError}
        </p>
      ) : null}

      <main className="panel">
        {!progress ? <p>正在加载项目进度…</p> : null}
        {progress && panel === "wait" ? (
          <WaitPanel jobs={activeJobs} />
        ) : null}
        {progress && panel === "content_review" ? (
          <ContentReviewPanel
            artifacts={pendingArtifacts}
            redoFrom={contentRedoFrom}
            comment={contentComment}
            busy={busy}
            onRedoFrom={setContentRedoFrom}
            onComment={setContentComment}
            onApprove={() => void handleContentReview("approve")}
            onReject={() => void handleContentReview("reject")}
          />
        ) : null}
        {progress && panel === "shot_review" ? (
          <ShotReviewPanel
            shots={shots}
            redoFrom={shotRedoFrom}
            comment={shotComment}
            busy={busy}
            onRedoFrom={(shotId, value) =>
              setShotRedoFrom((current) => ({ ...current, [shotId]: value }))
            }
            onComment={(shotId, value) =>
              setShotComment((current) => ({ ...current, [shotId]: value }))
            }
            onApprove={(shot) => void handleShotReview(shot, "approve")}
            onReject={(shot) => void handleShotReview(shot, "reject")}
          />
        ) : null}
        {progress && panel === "audio_or_compose" ? (
          <AudioOrComposePanel
            progress={progress}
            shots={shots}
            busy={busy}
            onAudioRetry={(shot) => void handleAudioRetry(shot)}
            onCompose={() => void handleCompose()}
          />
        ) : null}
        {progress && panel === "composed" ? (
          <ComposedPanel assetId={progress.composition_asset_id} />
        ) : null}
        {progress && panel === "partial_failed" ? (
          <PartialFailedPanel
            shots={shots}
            busy={busy}
            onRetry={(shot) => void handleShotRetry(shot)}
          />
        ) : null}
        {progress && panel === "failed" ? (
          <p>{progress.workflow_run?.last_error || "运行失败"}</p>
        ) : null}
      </main>

      <footer className="footer">
        {progress?.workflow_run?.last_error ? (
          <p>最近错误：{progress.workflow_run.last_error}</p>
        ) : (
          <p>最近错误：无</p>
        )}
        <FailedShotList shots={shots} />
      </footer>
    </div>
  );
}

function WaitPanel({
  jobs,
}: {
  jobs: { id: string; job_type: string; status: string }[];
}) {
  return (
    <section className="stack">
      <p>正在生成，请稍候…</p>
      {jobs.length === 0 ? (
        <p className="muted">暂无进行中的任务</p>
      ) : (
        <ul>
          {jobs.map((job) => (
            <li key={job.id}>
              {job.job_type} · {job.status}
            </li>
          ))}
        </ul>
      )}
    </section>
  );
}

function ContentReviewPanel({
  artifacts,
  redoFrom,
  comment,
  busy,
  onRedoFrom,
  onComment,
  onApprove,
  onReject,
}: {
  artifacts: ArtifactRead[];
  redoFrom: string;
  comment: string;
  busy: boolean;
  onRedoFrom: (value: string) => void;
  onComment: (value: string) => void;
  onApprove: () => void;
  onReject: () => void;
}) {
  return (
    <section className="stack">
      <h2>内容审核</h2>
      {artifacts.length === 0 ? (
        <p>没有待审内容。</p>
      ) : (
        artifacts.map((artifact) => (
          <article key={artifact.id} className="card">
            <h3>{artifact.title}</h3>
            <p className="muted">
              {artifact.artifact_type} · v{artifact.version_number}
            </p>
            <pre>{formatJson(artifact.content_json)}</pre>
          </article>
        ))
      )}
      <div className="actions">
        <button type="button" disabled={busy} onClick={onApprove}>
          批准
        </button>
        <label className="field inline">
          从哪一步重做
          <select
            value={redoFrom}
            onChange={(event) => onRedoFrom(event.target.value)}
            disabled={busy}
          >
            <option value="">请选择</option>
            {CONTENT_REDO_FROM.map((option) => (
              <option key={option.value} value={option.value}>
                {option.label}
              </option>
            ))}
          </select>
        </label>
        <label className="field inline">
          评论（可选）
          <input
            value={comment}
            onChange={(event) => onComment(event.target.value)}
            disabled={busy}
          />
        </label>
        <button
          type="button"
          disabled={busy || !canSubmitReject(redoFrom)}
          onClick={onReject}
        >
          驳回
        </button>
      </div>
    </section>
  );
}

function ShotReviewPanel({
  shots,
  redoFrom,
  comment,
  busy,
  onRedoFrom,
  onComment,
  onApprove,
  onReject,
}: {
  shots: ShotRead[];
  redoFrom: Record<string, string>;
  comment: Record<string, string>;
  busy: boolean;
  onRedoFrom: (shotId: string, value: string) => void;
  onComment: (shotId: string, value: string) => void;
  onApprove: (shot: ShotRead) => void;
  onReject: (shot: ShotRead) => void;
}) {
  return (
    <section className="stack">
      <h2>镜头审核</h2>
      {shots.length === 0 ? <p>暂无镜头。</p> : null}
      {shots.map((shot) => {
        const awaiting = shot.status === "awaiting_review";
        return (
          <article key={shot.id} className="card shot-row">
            <h3>
              镜头 {shot.shot_number} · {shot.status}
            </h3>
            {shot.visual_description ? <p>{shot.visual_description}</p> : null}
            <PreviewVideo assetId={shot.preview_video_asset_id} />
            {awaiting ? (
              <div className="actions">
                <button
                  type="button"
                  disabled={busy}
                  onClick={() => onApprove(shot)}
                >
                  批准
                </button>
                <label className="field inline">
                  从哪一步重做
                  <select
                    value={redoFrom[shot.id] ?? ""}
                    onChange={(event) => onRedoFrom(shot.id, event.target.value)}
                    disabled={busy}
                  >
                    <option value="">请选择</option>
                    {SHOT_REDO_FROM.map((option) => (
                      <option key={option.value} value={option.value}>
                        {option.label}
                      </option>
                    ))}
                  </select>
                </label>
                <label className="field inline">
                  评论（可选）
                  <input
                    value={comment[shot.id] ?? ""}
                    onChange={(event) => onComment(shot.id, event.target.value)}
                    disabled={busy}
                  />
                </label>
                <button
                  type="button"
                  disabled={busy || !canSubmitReject(redoFrom[shot.id])}
                  onClick={() => onReject(shot)}
                >
                  驳回
                </button>
              </div>
            ) : (
              <p className="muted">当前无需审核</p>
            )}
          </article>
        );
      })}
    </section>
  );
}

function AudioOrComposePanel({
  progress,
  shots,
  busy,
  onAudioRetry,
  onCompose,
}: {
  progress: ProgressRead;
  shots: ShotRead[];
  busy: boolean;
  onAudioRetry: (shot: ShotRead) => void;
  onCompose: () => void;
}) {
  const failedAudio = shots.filter((shot) => shot.audio_status === "failed");
  const showCompose = shouldShowComposeButton({
    status: progress.status,
    audioStatuses: shots.map((shot) => shot.audio_status),
    compositionStatus: progress.composition_status,
  });
  return (
    <section className="stack">
      <h2>声音与成片</h2>
      {progress.composition_status === "failed" ? (
        <p className="banner banner-error">成片合成失败，可以再次合成。</p>
      ) : null}
      {failedAudio.length > 0 ? (
        <ul>
          {failedAudio.map((shot) => (
            <li key={shot.id} className="actions">
              <span>镜头 {shot.shot_number} 声音失败</span>
              <button
                type="button"
                disabled={busy}
                onClick={() => onAudioRetry(shot)}
              >
                重试声音
              </button>
            </li>
          ))}
        </ul>
      ) : null}
      {showCompose ? (
        <div className="actions">
          <button type="button" disabled={busy} onClick={onCompose}>
            合成成片
          </button>
        </div>
      ) : (
        <p>
          正在等待声音完成。成片合成需在声音就绪后由人工触发，当前不会自动合成。
        </p>
      )}
    </section>
  );
}

function PartialFailedPanel({
  shots,
  busy,
  onRetry,
}: {
  shots: ShotRead[];
  busy: boolean;
  onRetry: (shot: ShotRead) => void;
}) {
  const failed = shots.filter((shot) => shot.status === "failed");
  return (
    <section className="stack">
      <h2>部分镜头失败</h2>
      <p>部分镜头失败，当前不能成片，也不能新开运行。</p>
      {failed.map((shot) => (
        <article key={shot.id} className="card">
          <h3>镜头 {shot.shot_number}</h3>
          <div className="actions">
            <button type="button" disabled={busy} onClick={() => onRetry(shot)}>
              重试镜头
            </button>
          </div>
        </article>
      ))}
    </section>
  );
}

function ComposedPanel({ assetId }: { assetId: string | null }) {
  return (
    <section className="stack">
      <h2>成片</h2>
      <PreviewVideo assetId={assetId} />
      {assetId ? (
        <a href={assetFileUrl(assetId, true)}>下载成片</a>
      ) : (
        <p className="muted">暂无成片文件</p>
      )}
    </section>
  );
}

function PreviewVideo({ assetId }: { assetId: string | null }) {
  const [failed, setFailed] = useState(false);
  useEffect(() => {
    setFailed(false);
  }, [assetId]);
  if (!assetId) {
    return <p className="muted">暂无预览</p>;
  }
  if (failed) {
    return <p className="muted">无法播放</p>;
  }
  return (
    <video
      key={assetId}
      src={assetFileUrl(assetId)}
      controls
      onError={() => setFailed(true)}
    />
  );
}

function FailedShotList({ shots }: { shots: ShotRead[] }) {
  const failed = shots.filter(
    (shot) => shot.status === "failed" || shot.audio_status === "failed"
  );
  if (failed.length === 0) {
    return <p className="muted">没有失败镜头</p>;
  }
  return (
    <ul>
      {failed.map((shot) => (
        <li key={shot.id}>
          镜头 {shot.shot_number}：{shot.status}
          {shot.audio_status === "failed" ? "（声音失败）" : ""}
        </li>
      ))}
    </ul>
  );
}

function goHome(
  navigate: ReturnType<typeof useNavigate>,
  notice: string
): void {
  navigate("/", { replace: true, state: { notice } });
}

function isMissingProject(error: unknown): boolean {
  return isApiError(error) && error.status === 404;
}

function actionMessage(error: unknown): string {
  if (isApiError(error) || error instanceof ApiError) {
    return error.message;
  }
  return "操作失败";
}

function formatJson(value: unknown): string {
  try {
    return JSON.stringify(value, null, 2);
  } catch {
    return String(value);
  }
}
