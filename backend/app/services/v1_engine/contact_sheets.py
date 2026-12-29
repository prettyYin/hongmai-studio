"""高性价比视觉采样拼图器（OpenCV + Pillow/cv2），服务 Stage A 与 Stage B。

- Stage A:
  1) 候选切点前后对比图：每个候选切点取 [f-2, f-1 | f, f+1] 4 帧并标明帧号/时间码/分数。
  2) 全片均匀时间轴图：按自适应步长采样（最多 48 帧）用于发现漏检缓变硬切与长镜转折。
- Stage B:
  L1 物理镜头故事板拼图：每镜按时长采样 1–3 帧，标明 `S01 [0.00-2.40s | f0-72]`。
"""
from __future__ import annotations

import logging
from pathlib import Path

import cv2
import numpy as np

logger = logging.getLogger(__name__)


def _read_frames_map(video_path: Path, frame_indices: list[int], target_w: int = 180) -> dict[int, np.ndarray]:
    """Read selected zero-based frames in a single sequential pass (or targeted seeks when sparse)."""
    if not frame_indices:
        return {}
    wanted = sorted(set(i for i in frame_indices if i >= 0))
    cap = cv2.VideoCapture(str(video_path))
    if not cap.isOpened():
        raise RuntimeError(f"无法打开视频文件进行帧采样：{video_path.name}")
    frames: dict[int, np.ndarray] = {}
    try:
        max_idx = wanted[-1]
        if len(wanted) <= 60:
            for idx in wanted:
                cap.set(cv2.CAP_PROP_POS_FRAMES, idx)
                ok, img = cap.read()
                if ok and img is not None:
                    h, w = img.shape[:2]
                    th = max(60, round(h * target_w / max(1, w)))
                    frames[idx] = cv2.resize(img, (target_w, th), interpolation=cv2.INTER_AREA)
        else:
            want_set = set(wanted)
            cur = 0
            while cur <= max_idx:
                ok = cap.grab()
                if not ok:
                    break
                if cur in want_set:
                    ok2, img = cap.retrieve()
                    if ok2 and img is not None:
                        h, w = img.shape[:2]
                        th = max(60, round(h * target_w / max(1, w)))
                        frames[cur] = cv2.resize(img, (target_w, th), interpolation=cv2.INTER_AREA)
                cur += 1
    finally:
        cap.release()
    return frames


def _label_tile(tile: np.ndarray, text: str, *, accent: tuple[int, int, int] = (20, 20, 20)) -> np.ndarray:
    bar_h = 26
    h, w = tile.shape[:2]
    canvas = np.zeros((h + bar_h, w, 3), dtype=np.uint8)
    canvas[:bar_h, :] = accent
    canvas[bar_h:, :] = tile
    cv2.putText(
        canvas, text, (6, 18),
        cv2.FONT_HERSHEY_SIMPLEX, 0.44, (255, 255, 255), 1, cv2.LINE_AA,
    )
    return canvas


def _encode_jpeg(image: np.ndarray, quality: int = 80) -> bytes:
    ok, buf = cv2.imencode(".jpg", image, [int(cv2.IMWRITE_JPEG_QUALITY), quality])
    if not ok:
        raise RuntimeError("拼图 JPEG 编码失败")
    return bytes(buf)


def build_candidate_sheets(
    source_path: Path,
    info: dict,
    candidates: list[dict],
    *,
    max_candidates: int = 30,
    rows_per_sheet: int = 10,
) -> list[tuple[str, bytes]]:
    """Build before/after comparison sheets for cut candidates.

    Each candidate dict has: {"frame": int, "score": float}.
    """
    if not candidates:
        return []
    frame_count = info["frame_count"]
    fps = float(info["fps"])
    selected = candidates[:max_candidates]
    if len(candidates) > max_candidates:
        # Prioritize highest scores while keeping temporal spread
        by_score = sorted(candidates, key=lambda c: c["score"], reverse=True)[:max_candidates]
        selected = sorted(by_score, key=lambda c: c["frame"])

    indices: list[int] = []
    for c in selected:
        f = int(c["frame"])
        indices.extend([max(0, f - 2), max(0, f - 1), min(frame_count - 1, f), min(frame_count - 1, f + 1)])
    frame_map = _read_frames_map(source_path, indices, target_w=120)
    if not frame_map:
        return []

    sample_tile = next(iter(frame_map.values()))
    th, tw = sample_tile.shape[:2]
    sheets: list[tuple[str, bytes]] = []

    for start in range(0, len(selected), rows_per_sheet):
        chunk = selected[start : start + rows_per_sheet]
        row_imgs: list[np.ndarray] = []
        for c in chunk:
            f = int(c["frame"])
            t = f / fps
            score = float(c.get("score", 0.0))
            pts = [max(0, f - 2), max(0, f - 1), min(frame_count - 1, f), min(frame_count - 1, f + 1)]
            tiles = []
            for j, idx in enumerate(pts):
                raw = frame_map.get(idx)
                if raw is None:
                    raw = np.zeros((th, tw, 3), dtype=np.uint8)
                if j < 2:
                    label = f"f{idx} (before)"
                    accent = (45, 55, 72)
                else:
                    label = f"f{idx} ({t:.2f}s s={score:.0f})"
                    accent = (30, 64, 175)
                tiles.append(_label_tile(raw, label, accent=accent))
            # Draw vertical red divider between before (0,1) and after (2,3)
            left = np.hstack(tiles[:2])
            divider = np.full((left.shape[0], 6, 3), (72, 29, 225), dtype=np.uint8)
            right = np.hstack(tiles[2:])
            row = np.hstack([left, divider, right])
            row_imgs.append(row)
            spacer = np.full((4, row.shape[1], 3), (24, 24, 27), dtype=np.uint8)
            row_imgs.append(spacer)
        sheet = np.vstack(row_imgs[:-1])
        sheets.append(("image/jpeg", _encode_jpeg(sheet, quality=70)))
    return sheets


def build_timeline_sheets(
    source_path: Path,
    info: dict,
    *,
    max_frames: int = 24,
    cols: int = 6,
) -> tuple[list[tuple[str, bytes]], list[int]]:
    """Build uniform whole-video overview contact sheets to catch missed cuts and long takes."""
    frame_count = int(info["frame_count"])
    fps = float(info["fps"])
    duration_sec = info["duration_ms"] / 1000.0
    step = max(fps, duration_sec / max_frames * fps)
    indices = sorted(set(min(frame_count - 1, int(round(i * step))) for i in range(max_frames) if round(i * step) < frame_count))
    if 0 not in indices:
        indices.insert(0, 0)
    if frame_count - 1 not in indices:
        indices.append(frame_count - 1)
    indices = indices[:max_frames]

    frame_map = _read_frames_map(source_path, indices, target_w=128)
    if not frame_map:
        return [], indices
    sample_tile = next(iter(frame_map.values()))
    th, tw = sample_tile.shape[:2]

    tiles: list[np.ndarray] = []
    for idx in indices:
        raw = frame_map.get(idx)
        if raw is None:
            raw = np.zeros((th, tw, 3), dtype=np.uint8)
        tiles.append(_label_tile(raw, f"f{idx} {idx / fps:.1f}s", accent=(15, 23, 42)))

    per_sheet = cols * 4
    sheets: list[tuple[str, bytes]] = []
    for s in range(0, len(tiles), per_sheet):
        chunk = tiles[s : s + per_sheet]
        rows: list[np.ndarray] = []
        for r in range(0, len(chunk), cols):
            row_tiles = chunk[r : r + cols]
            while len(row_tiles) < cols:
                row_tiles.append(np.zeros_like(chunk[0]))
            rows.append(np.hstack(row_tiles))
        sheets.append(("image/jpeg", _encode_jpeg(np.vstack(rows), quality=70)))
    return sheets, indices


def build_shot_storyboards(
    source_path: Path,
    info: dict,
    shots: list[dict],
    *,
    max_shots_per_sheet: int = 16,
) -> list[tuple[str, bytes]]:
    """Build L1 physical shot storyboard contact sheets (1-3 frames per shot) for Stage B."""
    fps = float(info["fps"])
    plan: list[tuple[dict, list[int]]] = []
    all_indices: list[int] = []
    for shot in shots:
        a, b = int(shot["start_frame"]), int(shot["end_frame"])
        span = b - a
        dur = span / fps
        if dur >= 8.0:
            picks = [a + 1, a + span // 3, a + (2 * span) // 3, max(a, b - 2)]
        elif dur >= 2.5 or span >= 30:
            picks = [a + min(2, span // 4), a + span // 2, max(a, b - 2)]
        else:
            picks = [a + span // 2]
        picks = sorted(set(min(b - 1, max(a, p)) for p in picks))
        plan.append((shot, picks))
        all_indices.extend(picks)

    frame_map = _read_frames_map(source_path, all_indices, target_w=128)
    if not frame_map:
        return []
    sample_tile = next(iter(frame_map.values()))
    th, tw = sample_tile.shape[:2]

    # Flatten shot rows: each shot is 1 row labeled Sxx [start-end]
    sheets: list[tuple[str, bytes]] = []
    for s in range(0, len(plan), max_shots_per_sheet):
        chunk = plan[s : s + max_shots_per_sheet]
        # Keep uniform width (4 columns max)
        max_cols = max(len(picks) for _, picks in chunk)
        rows: list[np.ndarray] = []
        for shot, picks in chunk:
            a, b = int(shot["start_frame"]), int(shot["end_frame"])
            dur = (b - a) / fps
            tiles = []
            for j, idx in enumerate(picks):
                raw = frame_map.get(idx)
                if raw is None:
                    raw = np.zeros((th, tw, 3), dtype=np.uint8)
                lbl = f"S{shot['index']:02d} {a / fps:.1f}-{b / fps:.1f}s ({dur:.1f}s)" if j == 0 else f"f{idx} ({idx / fps:.1f}s)"
                accent = (124, 58, 237) if j == 0 else (39, 39, 42)
                tiles.append(_label_tile(raw, lbl, accent=accent))
            while len(tiles) < max_cols:
                tiles.append(np.full_like(tiles[0], 18))
            rows.append(np.hstack(tiles))
            rows.append(np.full((3, rows[-1].shape[1], 3), 12, dtype=np.uint8))
        sheets.append(("image/jpeg", _encode_jpeg(np.vstack(rows[:-1]), quality=72)))
    return sheets
