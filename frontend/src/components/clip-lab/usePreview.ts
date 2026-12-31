import { useCallback, useEffect, useRef, useState } from "react";
import type { ClipDetail } from "@/lib/clipLab";
import { useClipPlayback } from "./useClipPlayback";
import { frameAt, frameTime } from "./reviewClock";

interface Span {
  startMs: number;
  endMs: number;
  loop: boolean;
}

export function usePreview(source: ClipDetail) {
  const video = useRef<HTMLVideoElement>(null);
  const playback = useClipPlayback();
  const url = playback.base && playback.base + "/sources/" + source.id;
  const [videoError, setError] = useState("");
  const error = playback.error || videoError;
  const [playing, setPlaying] = useState(false);
  const [frame, setFrame] = useState(() => {
    const initial = Number(new URLSearchParams(location.search).get("frame"));
    return Number.isInteger(initial) && initial >= 0 && initial < source.frame_count ? initial : 0;
  });
  const span = useRef<Span>({ startMs: 0, endMs: 0, loop: false });
  const pause = useCallback(() => {
    const el = video.current;
    if (el && !el.paused) {
      el.pause();
      // React's last animation tick can precede the actual pause by several frames.
      const { startMs, endMs } = span.current;
      setFrame(frameAt(source, Math.min(endMs - 0.001, Math.max(startMs, el.currentTime * 1000))));
    }
    setPlaying(false);
  }, [source]);

  const seek = useCallback((target: number) => {
    pause();
    setFrame(Math.max(0, Math.min(source.frame_count - 1, target)));
  }, [source.frame_count, pause]);

  useEffect(() => {
    const el = video.current;
    if (playing || !url || !el || error) return;
    // The compositor can lag behind the playback clock at pause. Request the
    // same frame from the local proxy, away from either edge of its PTS interval.
    const midpoint = (frameTime(source, frame) + frameTime(source, frame + 1)) / 2000;
    if (frame !== 0 || el.currentTime !== 0) el.currentTime = midpoint;
  }, [source, frame, playing, url, error]);

  const play = useCallback((startMs: number, endMs = source.duration_ms, loop = false) => {
    const el = video.current;
    if (!url || !el || error) return;
    span.current = { startMs, endMs, loop };
    setFrame(frameAt(source, startMs));
    setPlaying(true);
    el.currentTime = startMs / 1000;
    el.play().catch((err: Error) => {
      if (err.name !== "AbortError") {
        setPlaying(false);
        setError("预览播放失败");
      }
    });
  }, [source, url, error]);

  const toggle = (boundary?: number | null) => {
    if (playing) return pause();
    if (boundary != null) {
      const ms = frameTime(source, boundary);
      play(Math.max(0, ms - 500), Math.min(source.duration_ms, ms + 500), true);
    } else {
      play(frame >= source.frame_count - 1 ? 0 : frameTime(source, frame));
    }
  };

  useEffect(() => {
    if (!playing) return;
    let handle = 0;
    function tick() {
      const el = video.current;
      if (!el) return;
      const { startMs, endMs, loop } = span.current;
      const currentMs = el.currentTime * 1000;
      if (!el.seeking && (currentMs >= endMs || el.ended)) {
        if (!loop) {
          seek(frameAt(source, endMs - 0.001));
          return;
        }
        el.currentTime = startMs / 1000;
        if (el.ended || el.paused) void el.play().catch(pause);
      } else if (!el.seeking && el.paused) {
        pause();
        return;
      }
      // Browsers round the seek target to media ticks. Don't let this select
      // the previous source frame at an exact segment start.
      setFrame(frameAt(source, Math.min(endMs - 0.001, Math.max(startMs, el.currentTime * 1000))));
      handle = requestAnimationFrame(tick);
    }
    handle = requestAnimationFrame(tick);
    return () => cancelAnimationFrame(handle);
  }, [playing, pause, seek, source]);

  return {
    video,
    url, error, playing, frame, seek, play, toggle, pause,
    ready: !!url && !error,
    retry: () => { setError(""); playback.retry(); },
    onError: () => { pause(); setError("视频预览失败，请重新加载"); },
  };
}

export type Preview = ReturnType<typeof usePreview>;
