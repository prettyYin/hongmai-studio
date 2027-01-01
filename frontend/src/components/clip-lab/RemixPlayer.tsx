import { useEffect, useLayoutEffect, useMemo, useRef, useState } from "react";
import { LoaderCircle, Pause, Play, StepBack, StepForward, Volume2, VolumeX } from "lucide-react";
import { clipApi, type ClipDetail } from "@/lib/clipLab";
import { useClipPlayback } from "./useClipPlayback";
import { remixClock, remixTrack, shotTimeline } from "@/lib/remixClock";
import type { ShotNode } from "@/lib/clipStudio";
import { remix, type Plan, type Position } from "@/lib/clipRemix";
import { shotLabel } from "./LibraryPlayer";

// Keep pinned segments distinct from solid replacement markers even at very small widths.
const pinPattern = "repeating-linear-gradient(135deg, transparent 0 3px, color-mix(in srgb, var(--text-on-accent) 55%, transparent) 3px 5px)";

export function clock(ms: number) {
  const cs = Math.floor(ms / 10);
  return Math.floor(cs / 6000) + ":" + String(Math.floor(cs / 100) % 60).padStart(2, "0") +
    "." + String(cs % 100).padStart(2, "0");
}

function frameAt(times: number[], value: number) {
  let left = 0, right = times.length;
  while (left + 1 < right) {
    const mid = (left + right) >> 1;
    if (times[mid] <= value + 0.001) left = mid;
    else right = mid;
  }
  return left;
}

type Props = {
  sourceId: number;
  onScriptEnabled: (enabled: boolean) => void;
  plan?: Plan;
  tree?: ShotNode[];
  onShot: (path: string[]) => void;
  ready?: number;
  iteration?: boolean;
  previous?: number;
  pinned?: number[];
  selection: Set<number>;
  jump?: { row: Position; play?: string };
  onPlayback: (key?: string, playing?: boolean) => void;
  choose: (row: Position) => void;
};

export function RemixPlayer({ sourceId, onScriptEnabled, plan, tree, onShot, ready, iteration, previous, pinned = [], selection, jump, choose, onPlayback }: Props) {
  const playback = useClipPlayback();
  const left = useRef<HTMLVideoElement>(null);
  const right = useRef<HTMLVideoElement>(null);
  const segment = useRef<{ key: string; end: number } | undefined>(undefined);
  const [ms, setMs] = useState(0);
  const [detail, setDetail] = useState<ClipDetail>();
  const times = detail?.frame_times_ms ?? [];
  const [playing, setPlaying] = useState(false);
  const [muted, setMuted] = useState(false);
  const [volume, setVolume] = useState(1);
  const [error, setError] = useState("");
  const [retry, setRetry] = useState(0);
  const [reference, setReference] = useState<Plan>();
  const [rendered, setRendered] = useState<Plan>();
  const compare = useMemo(() => remixClock(reference), [reference]);
  const master = useMemo(() => remixClock(rendered), [rendered]);
  const hasAudio = rendered?.has_audio ?? detail?.has_audio ?? plan?.has_audio;
  const movieLabel = iteration ? "上版成片" : "成片";
  const end = plan?.positions.at(-1)?.end_ms ?? detail?.duration_ms ?? 0;
  const total = master.duration || end;
  const strip = useRef<HTMLDivElement>(null);
  const [width, setWidth] = useState(0);
  const track = useMemo(() => remixTrack(plan?.positions ?? [], master, total, width), [plan?.positions, master, total, width]);
  const cursor = track.position(ms);
  const changed = detail && plan && detail.version !== plan.version;
  const failure = error || playback.error || (changed ? "原片已变化，请重新匹配" : "");
  const urls = useMemo(() => {
    if (!playback.base || (ready && !rendered) || (previous && !reference)) return [];
    const original = previous ? "/remixes/" + previous : "/sources/" + sourceId;
    return [playback.base + original, ...(ready ? [playback.base + "/remixes/" + ready] : [])];
  }, [playback.base, sourceId, previous, ready, reference, rendered]);
  const index = frameAt(times, ms);
  const shotAt = useMemo(() => shotTimeline(tree ?? []), [tree]);
  const path = shotAt(ms);

  useLayoutEffect(() => {
    const el = strip.current!;
    const measure = () => setWidth(el.clientWidth);
    measure();
    const observer = new ResizeObserver(measure);
    observer.observe(el);
    return () => observer.disconnect();
  }, []);

  useEffect(() => { onShot(path); }, [onShot, path]);

  useEffect(() => {
    const ctrl = new AbortController();
    setError("");
    setPlaying(false);
    segment.current = undefined;
    onPlayback();
    setReference(undefined);
    setRendered(undefined);
    Promise.all([clipApi.detail(sourceId, ctrl.signal), previous ? remix.status(previous, ctrl.signal) : null,
      ready ? remix.status(ready, ctrl.signal) : null]).then(([source, refJob, outputJob]) => {
      if (ctrl.signal.aborted) return;
      setDetail(source);
      onScriptEnabled(source.script_enabled);
      setReference(refJob?.plan);
      setRendered(outputJob?.plan);
    }).catch(e => { if (!ctrl.signal.aborted) setError(e.message || "预览加载失败"); });
    return () => ctrl.abort();
  }, [sourceId, ready, previous, retry]);

  useEffect(() => {
    const video = right.current ?? left.current;
    if (video) video.volume = volume;
  }, [urls, volume]);

  function pause() {
    left.current?.pause();
    right.current?.pause();
    if (right.current) setMs(master.original(right.current.currentTime * 1000));
    else if (left.current) setMs(left.current.currentTime * 1000);
    setPlaying(false);
    onPlayback();
  }
  function play() {
    if (!left.current) return;
    // Don't restart a pending seek when play follows a shot click.
    if (right.current && !right.current.seeking && !left.current.seeking) {
      const target = compare.output(master.original(right.current.currentTime * 1000)) / 1000;
      if (Math.abs(left.current.currentTime - target) > .001) left.current.currentTime = target;
    }
    Promise.all([left.current.play(), right.current?.play()]).catch(e => {
      if (e.name !== "AbortError") { pause(); setError("视频无法播放，请重新加载"); }
    });
  }
  function seek(value: number, frameStart = false) {
    pause();
    segment.current = undefined;
    const at = Math.max(0, Math.min(value, end));
    // Guard against rounding into the preceding frame in each video's own clock.
    // The displayed time stays exactly on the requested cut.
    const inset = frameStart && at > 0 ? 0.1 : 0;
    if (left.current) left.current.currentTime = (compare.output(at) + inset) / 1000;
    if (right.current) right.current.currentTime = (master.output(at) + inset) / 1000;
    setMs(at);
  }

  useEffect(() => {
    if (!urls.length || !jump || !plan || failure) return;
    const video = right.current ?? left.current;
    if (jump.play && segment.current?.key === jump.play && video && !video.ended) {
      if (video.paused) play();
      else pause();
      return;
    }
    seek(jump.row.start_ms, true);
    if (jump.play) {
      segment.current = { key: jump.play, end: jump.row.end_ms };
      play();
    }
  }, [jump, urls, failure]);

  useEffect(() => {
    if (!playing || failure) return;
    let raf = 0;
    function sync() {
      const video = right.current ?? left.current;
      if (!video) return;
      if (video.paused || video.seeking) {
        raf = requestAnimationFrame(sync);
        return;
      }
      const t = master.original(video.currentTime * 1000);
      setMs(t);
      if (segment.current && t >= segment.current.end) {
        // End is exclusive. Hold the frame before the next shot's cut.
        seek(segment.current.end - 1);
        return;
      }
      const other = left.current;
      if (right.current && other && !other.seeking) {
        const target = compare.output(t)/1000;
        const ratio = (compare.output(t+10)-compare.output(t))/(master.output(t+10)-master.output(t));
        other.playbackRate = Math.max(.25, Math.min(4, ratio));
        if (Math.abs(other.currentTime - target) > .08) other.currentTime = target;
      }
      raf = requestAnimationFrame(sync);
    }
    raf = requestAnimationFrame(sync);
    return () => cancelAnimationFrame(raf);
  }, [playing, end, failure, master, compare]);

  const button = "rounded-lg h-8 w-8 grid place-items-center hover:bg-[var(--surface-hover)] disabled:opacity-40";
  return <section data-tour="clip-remix-player" className="glass-panel rounded-2xl overflow-hidden min-w-0 flex flex-col">
    <header className="flex justify-between flex-wrap items-center px-3.5 py-2 gap-2 text-sm">
      <h2 className="font-medium">{ready ? "同步对照" : "原片预览"}</h2>
      <span className="theme-text-muted text-xs">{ready ? movieLabel + "声音 " : ""}原片第 {index} 帧</span>
    </header>
    <div className="flex bg-black/95 relative h-[clamp(210px,calc(100dvh-410px),540px)] max-lg:h-[42vh]">
      {failure ? <button className="text-sm m-auto text-white/90" onClick={() => { playback.retry(); setRetry(n => n+1); }}>{failure} 重试</button> :
        !urls.length ? <span className="m-auto text-white/75 inline-flex items-center gap-2 text-sm">
          <LoaderCircle className="animate-spin" size={18} />正在载入预览…</span> :
          urls.map((url, i) => <div className="flex-1 min-w-0 relative" key={url}>
            <video className="w-full h-full object-contain" ref={i ? right : left} src={url} playsInline
              muted={Boolean(ready && !i) || muted || volume === 0} preload="metadata"
              onPlaying={Boolean(i) === !!ready ? e => {
                if (e.currentTarget.paused) return;
                setPlaying(true);
                onPlayback(segment.current?.key, true);
              } : undefined}
              onPause={Boolean(i) === !!ready ? e => {
                if (playing && e.currentTarget.paused && !e.currentTarget.seeking) pause();
              } : undefined}
              onEnded={Boolean(i) === !!ready ? () => { segment.current = undefined; pause(); } : undefined}
              onError={() => { pause(); setError("预览加载失败"); }} />
            <button className="absolute inset-0" aria-label={(playing ? "暂停" : "播放") + (i ? movieLabel : previous ? "上版" : "原片")}
              onClick={() => playing ? pause() : play()}>
              {ready && <span className="absolute left-2 top-2 text-xs rounded-md py-1 px-2 bg-black/65 text-white">
                {i ? movieLabel : previous ? "上版" : "原片"}
              </span>}
            </button>
          </div>)}
    </div>
    <div className="px-3.5 pt-2.5 pb-2">
      {/* Match the range thumb's travel. Draw dividers inside the blocks so cuts never drift. */}
      <div ref={strip} className="relative mx-2 h-4 rounded overflow-hidden">
        {track.blocks.map(({ row, start, end }) => {
          const locked = pinned.includes(row.start_frame);
          const label = shotLabel(row) + (locked ? " 已固定" : "");
          return <button key={row.start_frame} title={label + " " + row.name} aria-label={"定位" + label}
            style={{ left: start, width: end - start, backgroundImage: locked ? pinPattern : undefined,
              boxShadow: end - start >= 2 ? "inset -1px 0 var(--bg-secondary)" : undefined }}
            className={"absolute inset-y-0 hover:opacity-70 " + (locked || selection.has(row.start_frame) ?
              "bg-[var(--accent-1)]" : "bg-[var(--border-strong)]")} onClick={() => choose(row)} />;
        })}
        <span className="absolute inset-y-0 w-0.5 bg-white ring-1 ring-black/70 pointer-events-none"
          style={{ left: Math.max(0, Math.min(width - 2, cursor)) }} />
      </div>
      <input aria-label="播放位置" aria-valuetext={clock(master.output(ms))} type="range" min={0} max={width}
        step="any" className="w-full block mt-1 accent-[var(--accent-1)]" disabled={!urls.length || !total || !!failure}
        value={cursor} onChange={e => seek(track.timeAt(e.target.valueAsNumber))} />
      <div className="flex items-center gap-1 mt-1 flex-wrap">
        <button className={button} title="上一帧" disabled={!index} onClick={() => seek(times[index-1], true)}><StepBack size={16} /></button>
        <button className={button + " theme-btn-primary"} title={playing ? "暂停" : "播放"} disabled={!urls.length}
          onClick={() => playing ? pause() : play()}>{playing ? <Pause size={16} /> : <Play size={16} />}</button>
        <button className={button} title="下一帧" disabled={index >= times.length-1} onClick={() => seek(times[index+1], true)}><StepForward size={16} /></button>
        <span className="tabular-nums text-xs ml-1">{clock(master.output(ms))} <span className="theme-text-muted">/ {clock(total)}</span></span>
        {hasAudio && <div className="ml-auto flex items-center gap-1">
          <button title={muted || !volume ? "取消静音" : "静音"} aria-label={muted || !volume ? "取消静音" : "静音"}
            className={button} onClick={() => {
              if (!volume) setVolume(1);
              setMuted(volume > 0 && !muted);
            }}>{muted || !volume ? <VolumeX size={16} /> : <Volume2 size={16} />}</button>
          <input type="range" aria-label="音量" min={0} max={100} value={muted ? 0 : Math.round(volume*100)}
            className="w-20 cursor-pointer accent-[var(--accent-1)]" onChange={e => {
              setVolume(Number(e.target.value)/100);
              setMuted(false);
            }} />
          <span className="text-xs tabular-nums theme-text-muted w-9 text-right">{muted ? 0 : Math.round(volume*100)}%</span>
        </div>}
      </div>
    </div>
  </section>;
}
