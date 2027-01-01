"""高清视觉采样拼图器（OpenCV），服务 Stage A 全量分批审核与 Stage B1/B2 两步拆解。

- Stage A:
  1) 候选切点前后对比图：每批按传入切点全量制图，单格 220px 宽，红线左侧切前 2 帧、右侧切后 2 帧。
  2) 全片时间轴概览图：自适应密度（约每 3.5 秒 1 帧，最多 60 帧），单格 180px 宽，用于补漏与长镜转折。
- Stage B1 (全局 L3 定界):
  紧凑清晰概览故事板（全镜头 100% 覆盖，绝不抽样丢图），单格 180px 宽。
- Stage B2 (逐框架 L2/L1 精标):
  高清镜头故事板，单格 240px 宽、每张 8 镜，角标/字幕/动作微距清晰可辨。
"""
from __future__ import annotations

import logging
from pathlib import Path

import cv2
import numpy as np

logger = logging.getLogger(__name__)


def resolve_sampling_video(source_path: Path, work_dir: Path | None, frame_count: int) -> Path:
    """Prefer frame-aligned preview.mp4 proxy for fast storyboard sampling; fall back to source_path."""
    if work_dir is not None:
        preview = work_dir / "preview.mp4"
        if preview.is_file():
            cap = cv2.VideoCapture(str(preview))
            try:
                if cap.isOpened():
                    cap_fc = int(cap.get(cv2.CAP_PROP_FRAME_COUNT) or 0)
                    tol = max(2, int(round(max(0, int(frame_count)) * 0.01)))
                    if cap_fc > 0 and abs(cap_fc - int(frame_count)) <= tol:
                        return preview
            finally:
                cap.release()
    return source_path


def _read_frames_map(video_path: Path, frame_indices: list[int], target_w: int = 220) -> dict[int, np.ndarray]:
    """Read selected zero-based frames sequentially when dense, or targeted seeks when sparse."""
    if not frame_indices:
        return {}
    wanted = sorted(set(int(i) for i in frame_indices if int(i) >= 0))
    cap = cv2.VideoCapture(str(video_path))
    if not cap.isOpened():
        raise RuntimeError(f"无法打开视频文件进行帧采样：{video_path.name}")
    frames: dict[int, np.ndarray] = {}
    try:
        max_idx = wanted[-1]
        if len(wanted) <= 45:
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
    bar_h = 28
    h, w = tile.shape[:2]
    canvas = np.zeros((h + bar_h, w, 3), dtype=np.uint8)
    canvas[:bar_h, :] = accent
    canvas[bar_h:, :] = tile
    scale = 0.48 if w >= 180 else 0.42
    cv2.putText(
        canvas, text, (6, 19),
        cv2.FONT_HERSHEY_SIMPLEX, scale, (255, 255, 255), 1, cv2.LINE_AA,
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
    max_candidates: int | None = None,
    rows_per_sheet: int = 8,
    target_w: int = 220,
    quality: int = 78,
    wide_mode: bool | None = None,
) -> list[tuple[str, bytes]]:
    """Build crisp before/after comparison sheets for ALL provided cut candidates.

    Normal candidates use a tight 4-frame strip [f-2, f-1 | f, f+1].
    Motion-plateau candidates (`is_motion_plateau=True`) use a wide ±0.4s 6-frame strip
    so VLM can distinguish continuous camera pan/tilt from genuine scene changes.
    """
    if not candidates:
        return []
    frame_count = int(info["frame_count"])
    fps = float(info["fps"])
    if max_candidates is not None and len(candidates) > max_candidates:
        by_score = sorted(candidates, key=lambda c: float(c.get("score", 0.0)), reverse=True)[:max_candidates]
        selected = sorted(by_score, key=lambda c: int(c["frame"]))
    else:
        selected = sorted(candidates, key=lambda c: int(c["frame"]))

    step_far = max(6, round(fps * 0.4))
    step_mid = max(3, round(fps * 0.2))
    step_near = 2

    def _pts_for(c: dict, is_wide: bool) -> list[int]:
        f = int(c["frame"])
        if is_wide:
            return [
                max(0, f - step_far),
                max(0, f - step_mid),
                max(0, f - step_near),
                min(frame_count - 1, f),
                min(frame_count - 1, f + step_mid),
                min(frame_count - 1, f + step_far),
            ]
        return [max(0, f - 2), max(0, f - 1), min(frame_count - 1, f), min(frame_count - 1, f + 1)]

    if wide_mode is None:
        normal_group = [c for c in selected if not c.get("is_motion_plateau")]
        wide_group = [c for c in selected if c.get("is_motion_plateau")]
        groups = [(False, normal_group, target_w), (True, wide_group, min(target_w, 180))]
    else:
        groups = [(bool(wide_mode), selected, min(target_w, 180) if wide_mode else target_w)]

    sheets: list[tuple[str, bytes]] = []
    for is_wide, grp, tile_w in groups:
        if not grp:
            continue
        indices: list[int] = []
        for c in grp:
            indices.extend(_pts_for(c, is_wide))
        frame_map = _read_frames_map(source_path, indices, target_w=tile_w)
        if not frame_map:
            continue
        sample_tile = next(iter(frame_map.values()))
        th, _tw = sample_tile.shape[:2]
        split_at = 3 if is_wide else 2

        for start in range(0, len(grp), rows_per_sheet):
            chunk = grp[start : start + rows_per_sheet]
            row_imgs: list[np.ndarray] = []
            for c in chunk:
                f = int(c["frame"])
                t = f / fps
                score = float(c.get("score", 0.0))
                ratio = c.get("peak_to_med")
                pts = _pts_for(c, is_wide)
                tiles = []
                for j, idx in enumerate(pts):
                    raw = frame_map.get(idx)
                    if raw is None:
                        raw = np.zeros((th, tile_w, 3), dtype=np.uint8)
                    if j < split_at:
                        label = f"f{idx} ({idx - f:+d})" if is_wide else f"f{idx} (before)"
                        accent = (45, 55, 72)
                    elif j == split_at and is_wide:
                        r_txt = f" r={float(ratio):.1f}x" if isinstance(ratio, (int, float)) else ""
                        label = f"f{idx} PAN?{r_txt}"
                        accent = (24, 98, 180)
                    elif is_wide:
                        label = f"f{idx} (+{idx - f})"
                        accent = (30, 64, 175)
                    else:
                        label = f"f{idx} ({t:.2f}s s={score:.0f})"
                        accent = (30, 64, 175)
                    tiles.append(_label_tile(raw, label, accent=accent))
                left = np.hstack(tiles[:split_at])
                divider = np.full((left.shape[0], 6, 3), (72, 29, 225), dtype=np.uint8)
                right = np.hstack(tiles[split_at:])
                row = np.hstack([left, divider, right])
                row_imgs.append(row)
                row_imgs.append(np.full((4, row.shape[1], 3), (24, 24, 27), dtype=np.uint8))
            sheets.append(("image/jpeg", _encode_jpeg(np.vstack(row_imgs[:-1]), quality=quality)))
    return sheets


def build_timeline_sheets(
    source_path: Path,
    info: dict,
    *,
    max_frames: int | None = None,
    cols: int = 5,
    target_w: int = 180,
    quality: int = 75,
) -> tuple[list[tuple[str, bytes]], list[int]]:
    """Build denser whole-video overview contact sheets (~1 frame / 3.5s, capped at 60)."""
    frame_count = int(info["frame_count"])
    fps = float(info["fps"])
    duration_sec = info["duration_ms"] / 1000.0
    if max_frames is None:
        max_frames = min(60, max(24, int(round(duration_sec / 3.5))))
    step = max(fps * 0.5, duration_sec / max_frames * fps)
    indices = sorted(
        set(min(frame_count - 1, int(round(i * step))) for i in range(max_frames) if round(i * step) < frame_count)
    )
    if 0 not in indices:
        indices.insert(0, 0)
    if frame_count - 1 not in indices:
        indices.append(frame_count - 1)
    indices = indices[:max_frames]

    frame_map = _read_frames_map(source_path, indices, target_w=target_w)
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
        sheets.append(("image/jpeg", _encode_jpeg(np.vstack(rows), quality=quality)))
    return sheets, indices


def build_overview_storyboards(
    source_path: Path,
    info: dict,
    shots: list[dict],
    *,
    target_w: int = 180,
    max_shots_per_sheet: int = 16,
    quality: int = 75,
) -> list[tuple[str, bytes]]:
    """Build compact whole-video storyboards for Stage B1 covering 100% of shots (no dropping)."""
    if not shots:
        return []
    fps = float(info["fps"])
    per_shot = 2 if len(shots) <= 48 else 1
    plan: list[tuple[dict, list[int]]] = []
    all_indices: list[int] = []
    for shot in shots:
        a, b = int(shot["start_frame"]), int(shot["end_frame"])
        span = max(1, b - a)
        if per_shot == 2 and span >= 15:
            picks = [a + min(2, span // 4), max(a, b - 2)]
        else:
            picks = [a + span // 2]
        picks = sorted(set(min(max(0, b - 1), max(a, p)) for p in picks))
        plan.append((shot, picks))
        all_indices.extend(picks)

    frame_map = _read_frames_map(source_path, all_indices, target_w=target_w)
    if not frame_map:
        return []
    sample_tile = next(iter(frame_map.values()))
    th, tw = sample_tile.shape[:2]

    # Grid layout: pack shots tightly (4 shots/row if 1 frame each, 2 shots/row if 2 frames each)
    cols = 4 if per_shot == 1 else 2
    sheets: list[tuple[str, bytes]] = []
    for s in range(0, len(plan), max_shots_per_sheet):
        chunk = plan[s : s + max_shots_per_sheet]
        cells: list[np.ndarray] = []
        for shot, picks in chunk:
            a, b = int(shot["start_frame"]), int(shot["end_frame"])
            dur = (b - a) / fps
            tiles = []
            for j, idx in enumerate(picks):
                raw = frame_map.get(idx)
                if raw is None:
                    raw = np.zeros((th, tw, 3), dtype=np.uint8)
                lbl = f"S{shot['index']:02d} {a / fps:.1f}-{b / fps:.1f}s ({dur:.1f}s)" if j == 0 else f"end {idx / fps:.1f}s"
                accent = (124, 58, 237) if j == 0 else (39, 39, 42)
                tiles.append(_label_tile(raw, lbl, accent=accent))
            while len(tiles) < per_shot:
                tiles.append(np.full_like(tiles[0], 18))
            cell = np.hstack(tiles)
            # Subtle separator on right edge of each shot cell
            border = np.full((cell.shape[0], 3, 3), (63, 63, 70), dtype=np.uint8)
            cells.append(np.hstack([cell, border]))
        rows: list[np.ndarray] = []
        for r in range(0, len(cells), cols):
            row_cells = cells[r : r + cols]
            while len(row_cells) < cols:
                row_cells.append(np.full_like(cells[0], 14))
            rows.append(np.hstack(row_cells))
            rows.append(np.full((4, rows[-1].shape[1], 3), 12, dtype=np.uint8))
        sheets.append(("image/jpeg", _encode_jpeg(np.vstack(rows[:-1]), quality=quality)))
    return sheets


def build_shot_storyboards(
    source_path: Path,
    info: dict,
    shots: list[dict],
    *,
    max_shots_per_sheet: int = 8,
    target_w: int = 240,
    quality: int = 80,
    compact_frames: bool = False,
) -> list[tuple[str, bytes]]:
    """Build crisp L1 physical shot storyboard contact sheets (240px wide) for Stage B2."""
    if not shots:
        return []
    fps = float(info["fps"])
    plan: list[tuple[dict, list[int]]] = []
    all_indices: list[int] = []
    for shot in shots:
        a, b = int(shot["start_frame"]), int(shot["end_frame"])
        span = max(1, b - a)
        dur = span / fps
        if compact_frames:
            picks = [a + min(2, span // 4), max(a, b - 2)] if span >= 12 else [a + span // 2]
        elif dur >= 8.0:
            picks = [a + min(10, max(1, span // 12)), a + span // 3, a + (2 * span) // 3, max(a, b - 2)]
        elif dur >= 2.0 or span >= 24:
            picks = [a + min(2, span // 4), a + span // 2, max(a, b - 2)]
        else:
            picks = [a + min(2, span // 3), max(a, b - 2)] if span >= 8 else [a + span // 2]
        picks = sorted(set(min(max(0, b - 1), max(a, p)) for p in picks))
        plan.append((shot, picks))
        all_indices.extend(picks)

    frame_map = _read_frames_map(source_path, all_indices, target_w=target_w)
    if not frame_map:
        return []
    sample_tile = next(iter(frame_map.values()))
    th, tw = sample_tile.shape[:2]

    sheets: list[tuple[str, bytes]] = []
    for s in range(0, len(plan), max_shots_per_sheet):
        chunk = plan[s : s + max_shots_per_sheet]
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
            rows.append(np.full((4, rows[-1].shape[1], 3), 12, dtype=np.uint8))
        sheets.append(("image/jpeg", _encode_jpeg(np.vstack(rows[:-1]), quality=quality)))
    return sheets
