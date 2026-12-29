import { useCallback, useEffect, useLayoutEffect, useRef, useState, type ReactNode } from "react";
import { Download, LoaderCircle } from "lucide-react";
import { useToast } from "@/components/Toast";
import { useAuth } from "@/lib/auth";
import { PERMS } from "@/lib/permissions";
import { clipApi, type CleanJob, type CleanTask, type ClipDetail } from "@/lib/clipLab";
import { cleanStep, cleanSteps } from "@/lib/clipProgress";
import { StageProgress, Waiting } from "./ClipProgress";
import { sectionNames } from "./RecommendationList";
import { frameTime, timecode } from "./reviewClock";
import { SourceFrame, SourceFrames } from "./SourceFrame";
import { TrialPlayer } from "./TrialPlayer";
import type { Preview } from "./usePreview";
import { Modal, ModalActions, ModalButton } from "@/components/Modal";

function isRunning(job: CleanTask) {
  return job.status === "queued" || job.status === "processing";
}

function useCleanJob(source: ClipDetail) {
  const [job, setJob] = useState<CleanJob>();
  const [error, setError] = useState("");
  const [attempt, setAttempt] = useState(0);
  const [pending, setPending] = useState(false);
  const { id, version, clean_enabled } = source;
  useEffect(() => {
    if (!clean_enabled) return;
    const controller = new AbortController();
    let timer = 0;
    setJob(state => state?.version === version ? state : undefined);
    setError("");
    async function poll() {
      try {
        const result = await clipApi.cleanStatus(id, controller.signal);
        if (controller.signal.aborted) return;
        if (result.version !== version) {
          setError("切点已更新，请刷新");
          return;
        }
        setJob(result);
        if (result.jobs.some(isRunning)) {
          timer = window.setTimeout(poll, 2500);
        }
      } catch {
        if (!controller.signal.aborted) setError("读取去字幕状态失败");
      }
    }
    void poll();
    return () => {
      controller.abort();
      clearTimeout(timer);
    };
  }, [id, version, clean_enabled, attempt]);

  const retry = () => setAttempt(n => n + 1);
  async function start(shot: number | null) {
    setPending(true);
    try {
      const next = await clipApi.startClean(id, version, shot);
      setJob(prev => prev && ({ ...prev, jobs: [next, ...prev.jobs.filter(j => j.id !== next.id)] }));
      retry();
    } catch (e) {
      setError(e instanceof Error ? e.message : "去字幕提交失败");
    } finally {
      setPending(false);
    }
  }
  return { job: job?.version === version ? job : undefined, pending, error, retry, start };
}

function CleanDownloads({ job, name }: { job: CleanTask; name: string }) {
  const [busy, setBusy] = useState(false);
  const { showToast } = useToast();
  async function download(full: boolean) {
    setBusy(true);
    try {
      const file = await clipApi.cleanDownload(job.id, full);
      const link = document.createElement("a");
      link.href = URL.createObjectURL(file);
      link.download = name.replace(/\.[^.]+$/, "") + "_ProPainter_" + (job.shot ? "第" + job.shot + "镜" : "整片") + "_" + job.id + (full ? ".mp4" : "_全部镜头.zip");
      link.click();
      window.setTimeout(() => URL.revokeObjectURL(link.href), 30000);
    } catch (e) {
      showToast(e instanceof Error ? e.message : "下载失败", "error");
    } finally {
      setBusy(false);
    }
  }
  return <div className="clip-clean-files">
    {busy ? <LoaderCircle size={13} className="animate-spin" /> : <Download size={13} />}
    <button type="button" onClick={() => void download(true)} disabled={busy} title="下载去字幕视频">MP4</button>
    {job.shot == null && <button type="button" onClick={() => void download(false)} disabled={busy}
      title="下载全部去字幕片段及镜头清单">{job.count} 镜 ZIP</button>}
  </div>;
}

// Keep one audio clock and align each muted picture to that clock, even when
// the original is hidden. A frame change never starts another media request.
function useCleanPlayback(source: ClipDetail, preview: Preview, id: number | undefined,
                          onError: () => void) {
  const [file, setFile] = useState<{ id: number; url: string }>();
  const [loaded, setLoaded] = useState("");
  const video = useRef<HTMLVideoElement>(null);
  const { playing, frame, video: original } = preview;
  const url = file?.id === id ? file?.url : undefined;
  const ready = !!url && url === loaded;

  useEffect(() => {
    if (!id) return;
    const controller = new AbortController();
    let objectUrl = "";
    clipApi.cleanPreview(id, controller.signal).then(blob => {
      if (controller.signal.aborted) return;
      objectUrl = URL.createObjectURL(blob);
      setFile({ id, url: objectUrl });
    }).catch(() => {
      if (!controller.signal.aborted) onError();
    });
    return () => {
      controller.abort();
      if (objectUrl) URL.revokeObjectURL(objectUrl);
      setFile(undefined);
      setLoaded("");
    };
  }, [id, onError]);

  useLayoutEffect(() => {
    const el = video.current;
    if (!el || !ready || !original.current) return;
    if (playing) {
      const now = original.current.currentTime;
      if (el.paused || Math.abs(now - el.currentTime) > .045) el.currentTime = now;
      if (el.paused) void el.play().catch((e: Error) => {
        if (e.name !== "AbortError") onError();
      });
    } else {
      el.pause();
      el.currentTime = (frameTime(source, frame) + frameTime(source, frame + 1)) / 2000;
    }
  }, [ready, playing, frame, original, source, onError]);

  return {
    ready,
    picture: id && <>
      {url && <video key={url} ref={video} muted playsInline src={url}
        aria-label={"ProPainter预览"} onLoadedData={() => setLoaded(url)} onError={onError} />}
      {ready && !playing &&
        <SourceFrames sourceId={id} clean><SourceFrame frame={frame} mode="overlay" /></SourceFrames>}
    </>,
  };
}

interface Props {
  source: ClipDetail;
  preview: Preview;
  cut: number | null;
  unsaved: boolean;
  children: ReactNode;
}

function progressLabel(job: CleanTask) {
  if (job.status === "queued") return "准备去字幕";
  return "正在" + cleanSteps[cleanStep(job.progress)];
}

export function CleanMonitor({ source, preview, cut, unsaved, children }: Props) {
  const { can } = useAuth();
  const { showToast } = useToast();
  const editable = can(PERMS.CLIP_LAB_EXPORT);
  const { job, pending, error, retry, start } = useCleanJob(source);
  const [cleanOpen, setCleanOpen] = useState(false);
  const [shot, setShot] = useState(1);
  const [whole, setWhole] = useState(false);
  const scope = whole ? null : shot;
  const [showFull, setShowFull] = useState(false);
  const [clip, setClip] = useState<number | "trial" | undefined>(() => {
    const view = new URLSearchParams(location.search).get("view");
    if (view === "propainter" || view === "trial") return "trial";
  });
  const jobs = job?.jobs ?? [];
  const running = jobs.find(isRunning);
  const full = jobs.find(j => j.shot == null && j.status === "ready");
  const single = jobs.find(j => j.id === clip && j.status === "ready");
  const trial = clip === "trial" ? job?.trial : null;
  const current = jobs.find(j => j.shot === scope);
  const hasReady = jobs.some(j => j.status === "ready");
  const startMs = scope ? frameTime(source, source.cuts[scope-2] ?? 0) : 0;
  const endMs = scope ? frameTime(source, source.cuts[scope-1] ?? source.frame_count) : source.duration_ms;
  const originals = job?.originals ?? [];
  const retained = originals.find(s => scope != null && s.first_shot <= scope && scope <= s.last_shot);
  const keptMs = scope ? 0 : originals.reduce((ms, s) =>
    ms + frameTime(source, s.end_frame) - frameTime(source, s.start_frame), 0);
  const cleanSeconds = Math.max(0, (endMs - startMs - keptMs) / 1000);
  const failed = useCallback(() => {
    setShowFull(false);
    showToast("ProPainter预览加载失败，请重试", "error");
  }, [showToast]);
  const output = useCleanPlayback(source, preview, showFull ? full?.id : undefined, failed);
  const active = showFull && output.ready && cut == null;
  function openClean() {
    preview.pause();
    setShot(source.cuts.filter(n => n <= preview.frame).length + 1);
    setWhole(false);
    setCleanOpen(true);
    retry();
  }
  function watch(item: CleanTask) {
    setCleanOpen(false);
    if (item.shot) setClip(item.id);
    else setShowFull(true);
  }
  return <>
    {trial ? <TrialPlayer source={source} trial={trial} shot={trial.shot}
      initialFrame={preview.frame} onDismiss={() => setClip(undefined)} /> :
    single?.shot && <TrialPlayer source={source} shot={single.shot} jobId={single.id}
      initialFrame={preview.frame} onDismiss={() => setClip(undefined)} />}
    {cleanOpen && job && <Modal open onClose={() => setCleanOpen(false)}
      title="本地去字幕" subtitle="ProPainter">
      <div className="space-y-4 text-sm">
        <p className="truncate font-medium" title={source.original_name}>{source.original_name}</p>
        {editable && <>
          <div className="flex gap-2" role="group" aria-label="处理范围">
            {[shot, null].map(n => <button key={n ?? "full"} type="button" aria-pressed={scope === n}
              className={"flex-1 rounded-xl p-3 " + (scope === n ? "theme-btn-primary" : "theme-btn-secondary")}
              disabled={pending} onClick={() => setWhole(n == null)}>
              {n ? "当前第 " + n + " 镜" : originals.length ? "整片 · 仅普通镜头" : "整片"}</button>)}
          </div>
          {unsaved ? <p>请先保存切点，再提交去字幕任务。</p>
            : retained || cleanSeconds < 0.0001 ? <p className="text-sm theme-text-muted">
              {retained ? sectionNames[retained.kind] : "全部镜头"}保留原字幕和原声，无需去字幕。
            </p> : <>
          <p className="text-xs theme-text-muted leading-5">
            {timecode(startMs)} – {timecode(endMs)}　{keptMs > 0 && "跳过已保留原声原字的整段素材，"}
            本机处理 {cleanSeconds.toFixed(2)} 秒画面，完成后合回原声。
          </p>
          {(!current || current.status === "failed") && <ModalActions>
              <ModalButton variant="primary" disabled={pending || !!error}
                onClick={() => void start(scope)}>{pending ? <Waiting>提交中</Waiting> : current ? "重试去字幕" : "开始去字幕"}</ModalButton>
            </ModalActions>}
          </>}
        </>}
        {error && <button className="text-rose-500" type="button" onClick={retry}>{error} · 重试</button>}
        {!!jobs.length && <div className="border-t border-[var(--border-subtle)] pt-2 space-y-1">
          {jobs.map(item => <div key={item.id} className="flex items-center gap-3 py-1 flex-wrap">
            <span className="mr-auto">{item.shot ? "第 " + item.shot + " 镜" : "整片"}</span>
            {item.status === "ready" ? <>
              <button type="button" className="theme-text-accent" onClick={() => watch(item)}>预览</button>
              {editable && <CleanDownloads job={item} name={source.original_name} />}
            </> : item.status === "failed"
              ? <span className="text-rose-500 text-xs">{item.error || "处理失败"}</span>
              : item.status === "queued" ? <span className="text-xs"><Waiting>{progressLabel(item)}</Waiting></span>
              : <StageProgress steps={cleanSteps} current={cleanStep(item.progress)} hint="可关闭此窗口" />}
          </div>)}
        </div>}
      </div>
    </Modal>}
    {source.clean_enabled && cut == null && <div className="clip-clean-bar">
      <div className="clip-view-switch" role="group" aria-label="预览画面">
        <button type="button" aria-pressed={!showFull} onClick={() => setShowFull(false)}>原片</button>
        {job?.trial && <button type="button" aria-haspopup="dialog"
          onClick={() => { preview.pause(); setClip("trial"); }}>试片 · 第 {job.trial.shot} 镜</button>}
        <button type="button" aria-pressed={showFull} aria-haspopup="dialog" onClick={openClean}
          disabled={!job || (!editable && !jobs.length)}>
          {((showFull && !output.ready) || running) && <LoaderCircle size={12} className="animate-spin" />}
          本地去字幕{running ? " · " + progressLabel(running) : hasReady ? " · 可预览" : ""}</button>
      </div>
      {error && <button type="button" className="clip-link" onClick={retry}>{error} · 重试</button>}
    </div>}
    <button type="button" className="clip-screen" data-view={active ? "clean" : "original"} onClick={() => preview.toggle(cut)}
      aria-label={preview.playing ? "暂停预览" : "播放预览"} disabled={!preview.ready}>
      <span className="clip-input-video">{children}</span>
      <span className="clip-output-video">{output.picture}</span>
    </button>
  </>;
}
