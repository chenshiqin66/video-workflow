import { useState, type FormEvent } from "react";
import { useLocation, useNavigate } from "react-router-dom";
import { ApiError, createProject, isApiError, startRun } from "../api";

type LocationNotice = {
  notice?: string;
};

export function Home() {
  const navigate = useNavigate();
  const location = useLocation();
  const notice = noticeFromState(location.state);
  const [title, setTitle] = useState("");
  const [sourcePrompt, setSourcePrompt] = useState("");
  const [submitting, setSubmitting] = useState(false);
  const [error, setError] = useState<string | null>(null);

  async function onSubmit(event: FormEvent<HTMLFormElement>) {
    event.preventDefault();
    setError(null);
    setSubmitting(true);
    try {
      const project = await createProject({
        title: title.trim(),
        source_prompt: sourcePrompt.trim(),
      });
      try {
        await startRun(project.id);
      } catch (runError) {
        setError(
          `项目已创建（${project.id}），启动运行失败：${errorMessage(runError)}`
        );
        return;
      }
      navigate(`/p/${project.id}`);
    } catch (createError) {
      setError(errorMessage(createError));
    } finally {
      setSubmitting(false);
    }
  }

  return (
    <main className="page">
      <h1>新建项目</h1>
      {notice ? <p className="banner banner-info">{notice}</p> : null}
      {error ? (
        <p className="banner banner-error" role="alert">
          {error}
        </p>
      ) : null}
      <form className="stack" onSubmit={onSubmit}>
        <label className="field">
          标题
          <input
            value={title}
            onChange={(event) => setTitle(event.target.value)}
            autoComplete="off"
            required
          />
        </label>
        <label className="field">
          需求
          <textarea
            value={sourcePrompt}
            onChange={(event) => setSourcePrompt(event.target.value)}
            rows={8}
            required
          />
        </label>
        <button type="submit" disabled={submitting}>
          {submitting ? "提交中…" : "创建并开始"}
        </button>
      </form>
    </main>
  );
}

function noticeFromState(state: unknown): string | null {
  if (!state || typeof state !== "object") {
    return null;
  }
  const notice = (state as LocationNotice).notice;
  return typeof notice === "string" && notice.trim() ? notice : null;
}

function errorMessage(error: unknown): string {
  if (isApiError(error) || error instanceof ApiError) {
    return error.message;
  }
  return "创建或启动失败";
}
