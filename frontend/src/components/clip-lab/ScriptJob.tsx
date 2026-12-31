import { useEffect, useState } from "react";
import { clipApi, type ClipScript } from "@/lib/clipLab";
import { scriptStep, scriptSteps } from "@/lib/clipProgress";
import { StageProgress, Waiting } from "./ClipProgress";

// Both editors follow the same transcription job. Only unfinished jobs need polling.
export function useScriptJob(source: number, enabled: boolean) {
  const [data, setData] = useState<ClipScript>();
  const [loadedSource, setLoadedSource] = useState<number>();
  const [error, setError] = useState("");
  const [refresh, setRefresh] = useState(0);
  const [retrying, setRetrying] = useState(false);

  useEffect(() => {
    if (!enabled) return;
    const controller = new AbortController();
    const { signal } = controller;
    let timer: number;
    async function load() {
      try {
        const result = await clipApi.script(source, signal);
        if (signal.aborted) return;
        setLoadedSource(source);
        setData(result);
        setError("");
        if (result.status === "queued" || result.status === "processing" || result.groups_pending) {
          timer = window.setTimeout(load, 1800);
        }
      } catch (e) {
        if (!signal.aborted) setError((e as Error).message);
      }
    }
    void load();
    return () => { controller.abort(); clearTimeout(timer); };
  }, [source, enabled, refresh]);

  async function retry() {
    if (retrying) return;
    setRetrying(true);
    try {
      if (!error && data?.status === "failed") setData(await clipApi.retryScript(source));
      setError("");
      setRefresh(n => n + 1);
    } catch (e) { setError((e as Error).message); }
    finally { setRetrying(false); }
  }
  return { data: loadedSource === source ? data : undefined, setData, error, retry, retrying };
}

export function ScriptJobStatus({ job, canRetry, hint }: {
  job: ReturnType<typeof useScriptJob>; canRetry: boolean; hint: string;
}) {
  const { data, error, retry, retrying } = job;
  if (error || data?.status === "failed") return <div className="clip-group-message" role="alert">
    {error || data?.error || "口播稿生成失败"}
    {(error || canRetry) && <button type="button" className="clip-link" disabled={retrying} onClick={retry}>重试</button>}
  </div>;
  if (!data || data.status === "queued") return <div className="clip-group-message">
    <Waiting>{!data ? "正在读取口播稿" : "口播稿准备中，" + hint}</Waiting>
  </div>;
  if (data.status === "processing") return <div className="shrink-0 border-b border-[var(--border-subtle)] px-3 sm:px-[17px] py-3">
    <StageProgress steps={scriptSteps} current={scriptStep(data.progress)} hint={hint} />
  </div>;
  return null;
}
