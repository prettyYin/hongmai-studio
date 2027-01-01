"""Pure local detection & classification for opening cover frames and cut-edge black frames.

Zero database side effects; reusable from pipeline.py, clean_v1.py, catalog_v1.py,
clip_remix_media.py, tests, and scripts/backfill_frame_hygiene.py.
"""
from __future__ import annotations

import logging
import math
import subprocess
from pathlib import Path
from typing import Any

import cv2
import numpy as np

from app.services import clip_engine, clip_library_media

logger = logging.getLogger(__name__)

HYGIENE_VERSION = 1
MIN_VALID_SHOT_FRAMES = 4
DEFAULT_CROP_BOTTOM_RATIO = 0.10
DEFAULT_MEAN_THRESH = 12.0
DEFAULT_P95_THRESH = 20.0
DEFAULT_STD_THRESH = 8.0
DEFAULT_RMS_THRESH_DB = -38.0
DEFAULT_MAX_COVER_SEC = 0.35
_NO_WINDOW = getattr(subprocess, "CREATE_NO_WINDOW", 0)


def is_pure_black_frame(
    frame_bgr: np.ndarray | None,
    *,
    crop_bottom_ratio: float = DEFAULT_CROP_BOTTOM_RATIO,
    mean_thresh: float = DEFAULT_MEAN_THRESH,
    p95_thresh: float = DEFAULT_P95_THRESH,
    std_thresh: float = DEFAULT_STD_THRESH,
) -> bool:
    """Return True only for near-uniform pure black frames (ignoring bottom 10% text)."""
    if frame_bgr is None or frame_bgr.size == 0:
        return False
    h = int(frame_bgr.shape[0])
    keep_h = max(1, round(h * (1.0 - max(0.0, min(0.5, float(crop_bottom_ratio))))))
    cropped = frame_bgr[:keep_h]
    if cropped.ndim == 3 and cropped.shape[2] >= 3:
        gray = cv2.cvtColor(cropped, cv2.COLOR_BGR2GRAY)
    else:
        gray = cropped
    if gray.size == 0:
        return False
    mean_y = float(gray.mean())
    if mean_y > mean_thresh:
        return False
    p95_y = float(np.percentile(gray, 95))
    if p95_y > p95_thresh:
        return False
    std_y = float(gray.std())
    return std_y <= std_thresh


def _local_peak_to_med(scores: list[float], frame: int, radius: int = 6) -> float:
    n = len(scores)
    if not (0 <= frame < n):
        return 0.0
    peak = float(scores[frame])
    lo = max(0, frame - radius)
    hi = min(n, frame + radius + 1)
    nz = sorted(float(scores[i]) for i in range(lo, hi) if i != frame and float(scores[i]) >= 1.0)
    med_nb = nz[len(nz) // 2] if nz else 1.0
    return peak / max(1.0, med_nb)


def _compute_early_frame_scores(video_path: Path, max_frames: int) -> list[float]:
    """Compute clip_engine._detect-compatible scores for the first max_frames frames."""
    cap = cv2.VideoCapture(str(video_path))
    if not cap.isOpened():
        return []
    scores: list[float] = [0.0]
    prev = None
    prev_hist = None
    try:
        for i in range(max(2, max_frames)):
            ok, raw = cap.read()
            if not ok or raw is None:
                break
            h, w = raw.shape[:2]
            tw, th = (96, 144) if h > w else (144, 96)
            small = cv2.resize(raw, (tw, th), interpolation=cv2.INTER_AREA)
            hist = cv2.calcHist([small], [0, 1, 2], None, [8] * 3, [0, 256] * 3)
            if prev is not None and prev_hist is not None:
                delta = cv2.absdiff(small, prev).max(axis=2)
                cells = cv2.resize(delta, (8, 8), interpolation=cv2.INTER_AREA)
                motion = 0.65 * float(np.median(cells)) + 0.35 * float(cells.mean())
                color = float(cv2.compareHist(hist, prev_hist, cv2.HISTCMP_BHATTACHARYYA))
                scores.append(float(motion + 32.0 * color))
            prev, prev_hist = small, hist
    finally:
        cap.release()
    return scores


def _read_single_frame(video_path: Path, frame_index: int) -> np.ndarray | None:
    cap = cv2.VideoCapture(str(video_path))
    if not cap.isOpened():
        return None
    try:
        if frame_index > 0:
            cap.set(cv2.CAP_PROP_POS_FRAMES, int(frame_index))
        ok, img = cap.read()
        return img if ok and img is not None else None
    finally:
        cap.release()


def detect_opening_cover(
    video_path: Path,
    frame_scores: list[float] | None,
    fps: float,
    *,
    fast_max_sec: float = 0.5,
    vlm_max_sec: float = 1.5,
) -> dict[str, Any]:
    """Detect static opening cover frames: L1 fast visual (<=0.5s) and L2 VLM candidate (0.5..1.5s)."""
    safe_fps = max(1.0, float(fps or 25.0))
    fast_max_f = max(1, round(safe_fps * fast_max_sec))
    vlm_max_f = max(fast_max_f, round(safe_fps * vlm_max_sec))

    frame0 = _read_single_frame(video_path, 0)
    if frame0 is None:
        return {"fast_cover_end_frame": 0, "vlm_candidate_frame": None, "stats": {"reason": "unreadable_frame0"}}
    if is_pure_black_frame(frame0):
        return {"fast_cover_end_frame": 0, "vlm_candidate_frame": None, "stats": {"reason": "frame0_pure_black"}}

    scores = list(frame_scores or [])
    if len(scores) < vlm_max_f + 10:
        scores = _compute_early_frame_scores(video_path, vlm_max_f + 12)
    if len(scores) < 2:
        return {"fast_cover_end_frame": 0, "vlm_candidate_frame": None, "stats": {"reason": "too_short"}}

    # L1: Deterministic fast-path (1..fast_max_f, e.g. 1..15 frames @ 30fps)
    l1_limit = min(fast_max_f, len(scores) - 1)
    for k in range(1, l1_limit + 1):
        sc = float(scores[k])
        if sc < 35.0:
            continue
        p2m = _local_peak_to_med(scores, k)
        if p2m < 2.5:
            continue
        if k == 1:
            is_static = True
            pre_mean, pre_max = 0.0, 0.0
        else:
            pre = [float(scores[i]) for i in range(1, k)]
            pre_mean = float(np.mean(pre))
            pre_max = float(np.max(pre))
            is_static = pre_mean <= 6.0 and pre_max <= 12.0
        if is_static:
            return {
                "fast_cover_end_frame": k,
                "vlm_candidate_frame": None,
                "stats": {
                    "score": round(sc, 2),
                    "peak_to_med": round(p2m, 2),
                    "pre_mean": round(pre_mean, 2),
                    "pre_max": round(pre_max, 2),
                },
            }

    # L2: Candidate for Stage A VLM confirmation ((fast_max_f, vlm_max_f], ~0.5..1.5s)
    l2_limit = min(vlm_max_f, len(scores) - 1)
    for k in range(fast_max_f + 1, l2_limit + 1):
        sc = float(scores[k])
        if sc < 35.0:
            continue
        p2m = _local_peak_to_med(scores, k)
        if p2m < 2.5:
            continue
        pre = [float(scores[i]) for i in range(1, k)]
        pre_mean = float(np.mean(pre))
        pre_max = float(np.max(pre))
        if pre_mean <= 4.5 and pre_max <= 10.0:
            return {
                "fast_cover_end_frame": 0,
                "vlm_candidate_frame": k,
                "stats": {
                    "score": round(sc, 2),
                    "peak_to_med": round(p2m, 2),
                    "pre_mean": round(pre_mean, 2),
                    "pre_max": round(pre_max, 2),
                },
            }

    return {"fast_cover_end_frame": 0, "vlm_candidate_frame": None, "stats": {"reason": "no_match"}}


def detect_edge_black_spans(
    video_path: Path,
    cuts: list[int],
    frame_count: int,
    *,
    crop_bottom_ratio: float = DEFAULT_CROP_BOTTOM_RATIO,
    mean_thresh: float = DEFAULT_MEAN_THRESH,
    p95_thresh: float = DEFAULT_P95_THRESH,
    std_thresh: float = DEFAULT_STD_THRESH,
) -> list[dict[str, Any]]:
    """Scan ONLY shot heads, shot tails, and full-black shots (never shot middles)."""
    total = int(frame_count)
    if total <= 0:
        return []
    valid_cuts = sorted({int(c) for c in (cuts or []) if 0 < int(c) < total})
    bounds = [0, *valid_cuts, total]

    cap = cv2.VideoCapture(str(video_path))
    if not cap.isOpened():
        logger.warning("Failed to open video for edge black-frame scan: %s", video_path.name)
        return []

    def _is_black_at(idx: int) -> bool:
        cap.set(cv2.CAP_PROP_POS_FRAMES, int(idx))
        ok, img = cap.read()
        if not ok or img is None:
            return False
        return is_pure_black_frame(
            img,
            crop_bottom_ratio=crop_bottom_ratio,
            mean_thresh=mean_thresh,
            p95_thresh=p95_thresh,
            std_thresh=std_thresh,
        )

    raw_spans: list[dict[str, Any]] = []
    try:
        for a, b in zip(bounds, bounds[1:]):
            if b <= a:
                continue
            # Scan shot head sequentially from a -> b
            cap.set(cv2.CAP_PROP_POS_FRAMES, int(a))
            head_end = a
            while head_end < b:
                ok, img = cap.read()
                if not ok or img is None:
                    break
                if is_pure_black_frame(
                    img,
                    crop_bottom_ratio=crop_bottom_ratio,
                    mean_thresh=mean_thresh,
                    p95_thresh=p95_thresh,
                    std_thresh=std_thresh,
                ):
                    head_end += 1
                else:
                    break
            if head_end == b:
                raw_spans.append({"start_frame": a, "end_frame": b, "kind": "full_shot_black"})
                continue
            if head_end > a:
                raw_spans.append({"start_frame": a, "end_frame": head_end, "kind": "head_black"})

            # Scan shot tail backwards only if b - 1 is black
            if _is_black_at(b - 1):
                tail_start = b - 1
                while tail_start > head_end and _is_black_at(tail_start - 1):
                    tail_start -= 1
                raw_spans.append({"start_frame": tail_start, "end_frame": b, "kind": "tail_black"})
    finally:
        cap.release()

    if not raw_spans:
        return []
    raw_spans.sort(key=lambda s: (s["start_frame"], s["end_frame"]))
    merged: list[dict[str, Any]] = [dict(raw_spans[0])]
    for cur in raw_spans[1:]:
        prev = merged[-1]
        if cur["start_frame"] <= prev["end_frame"]:
            prev["end_frame"] = max(prev["end_frame"], cur["end_frame"])
            if cur["kind"] == "full_shot_black" or prev["kind"] == "full_shot_black":
                prev["kind"] = "full_shot_black"
        else:
            merged.append(dict(cur))
    return merged


def _frame_clock_ms(info: dict[str, Any], frame_count: int) -> list[float]:
    if info.get("frame_pts") and info.get("time_base"):
        times = clip_library_media.clock(info)
        if len(times) >= frame_count + 1:
            return times
    fps = max(1.0, float(info.get("fps") or 25.0))
    return [i * 1000.0 / fps for i in range(frame_count + 1)]


def _normalize_cue_ranges_ms(speech_cues: list[dict[str, Any]] | None) -> list[tuple[float, float]]:
    if not speech_cues:
        return []
    out: list[tuple[float, float]] = []
    for c in speech_cues:
        if not isinstance(c, dict):
            continue
        if "start_ms" in c and "end_ms" in c:
            a, b = float(c["start_ms"]), float(c["end_ms"])
        elif "start_sec" in c and "end_sec" in c:
            a, b = float(c["start_sec"]) * 1000.0, float(c["end_sec"]) * 1000.0
        else:
            continue
        if b > a:
            out.append((a, b))
    return out


def _audio_window_rms_db(source_path: Path, start_sec: float, duration_sec: float) -> float:
    if duration_sec <= 0:
        return -120.0
    try:
        ffmpeg = clip_engine._tool("ffmpeg")
        proc = subprocess.run(
            [
                ffmpeg, "-v", "error", "-nostdin",
                "-ss", f"{max(0.0, start_sec):.6f}",
                "-t", f"{max(0.01, duration_sec):.6f}",
                "-i", str(source_path),
                "-vn", "-ac", "1", "-ar", "16000", "-f", "s16le", "pipe:1",
            ],
            stdin=subprocess.DEVNULL,
            capture_output=True,
            creationflags=_NO_WINDOW,
            timeout=30,
            check=False,
        )
        if proc.returncode != 0 or not proc.stdout:
            return -120.0
        pcm = np.frombuffer(proc.stdout, dtype="<i2").astype(np.float64) / 32768.0
        if pcm.size == 0:
            return -120.0
        rms = float(np.sqrt(np.mean(pcm * pcm)))
        if rms <= 1e-6:
            return -120.0
        return 20.0 * math.log10(rms)
    except Exception as exc:
        logger.debug("Audio RMS probe failed on %s: %s", source_path.name, exc)
        return -120.0


def classify_black_spans_audio(
    source_path: Path,
    info: dict[str, Any],
    black_spans: list[dict[str, Any]],
    speech_cues: list[dict[str, Any]] | None = None,
    *,
    rms_thresh_db: float = DEFAULT_RMS_THRESH_DB,
    max_cover_sec: float = DEFAULT_MAX_COVER_SEC,
) -> list[dict[str, Any]]:
    """Classify each black span as silent 'cut' vs short audible 'cover'."""
    if not black_spans:
        return []
    frame_count = int(info.get("frame_count") or max(int(s["end_frame"]) for s in black_spans))
    times = _frame_clock_ms(info, frame_count)
    has_source_audio = bool(info.get("has_audio"))
    cues_ms = _normalize_cue_ranges_ms(speech_cues)

    classified: list[dict[str, Any]] = []
    for sp in black_spans:
        ba = max(0, min(frame_count, int(sp["start_frame"])))
        bb = max(ba, min(frame_count, int(sp["end_frame"])))
        if bb <= ba:
            continue
        start_ms = float(times[ba])
        end_ms = float(times[bb])
        duration_ms = max(1, round(end_ms - start_ms))
        duration_sec = duration_ms / 1000.0
        if not has_source_audio:
            rms_db = -120.0
            has_audio = False
            action = "cut"
        else:
            rms_db = _audio_window_rms_db(source_path, start_ms / 1000.0, duration_sec)
            overlaps_speech = any(cs < end_ms and ce > start_ms for cs, ce in cues_ms)
            if duration_sec <= max_cover_sec and (rms_db >= rms_thresh_db or overlaps_speech):
                has_audio = True
                action = "cover"
            else:
                has_audio = False
                action = "cut"
        classified.append({
            "start_frame": ba,
            "end_frame": bb,
            "kind": str(sp.get("kind") or "head_black"),
            "has_audio": has_audio,
            "rms_db": round(float(rms_db), 1),
            "duration_ms": duration_ms,
            "action": action,
        })
    return classified


def clean_shot_bounds(
    start_frame: int,
    end_frame: int,
    hygiene: dict[str, Any] | None,
    *,
    apply_opening_cover: bool = True,
    min_frames: int = MIN_VALID_SHOT_FRAMES,
) -> tuple[int, int] | None:
    """Shrink [start_frame, end_frame) by removing opening cover & edge black frames."""
    a, b = int(start_frame), int(end_frame)
    if hygiene:
        if apply_opening_cover:
            cover_end = int(hygiene.get("opening_cover_end_frame") or 0)
            if cover_end > 0:
                if b <= cover_end:
                    return None
                if a < cover_end < b:
                    a = cover_end
        for sp in hygiene.get("black_spans") or []:
            sa, sb = int(sp["start_frame"]), int(sp["end_frame"])
            if sa <= a and sb >= b:
                return None
            if sa <= a < sb < b:
                a = sb
            elif a < sa < b <= sb:
                b = sa
    if b - a < min_frames:
        return None
    return (a, b)


def build_hygiene_meta(
    *,
    opening_cover_end_frame: int = 0,
    opening_cover_method: str | None = None,
    vlm_candidate_frame: int | None = None,
    black_spans: list[dict[str, Any]] | None = None,
) -> dict[str, Any]:
    return {
        "version": HYGIENE_VERSION,
        "opening_cover_end_frame": int(opening_cover_end_frame or 0),
        "opening_cover_method": opening_cover_method,
        "vlm_candidate_frame": int(vlm_candidate_frame) if vlm_candidate_frame else None,
        "black_spans": list(black_spans or []),
    }
