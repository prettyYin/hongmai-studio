"""本地多帧嘴部动态检测（复用 YuNet + ArcFace 112×112 仿射对齐，零云端费用）。

通过归一化唇部开合度波动 `mar_std` 与对齐嘴部 ROI 帧间绝对差 `lip_diff`，
并结合上半脸稳定性抑制「涂抹/撕拉面膜、手部遮挡」引发的伪动态，
输出每镜三态结果：`ACTIVE`（真实张嘴说话）/ `SILENT_FACE`（静默露脸）/ `NO_FACE`（无正脸）。
"""
from __future__ import annotations

import logging
from pathlib import Path
from typing import Any

import cv2
import numpy as np

from app.services.v1_engine import persona_registry

logger = logging.getLogger(__name__)

# Canonical mouth width in 112x112 ArcFace aligned space: corners (41.5, 92.4) to (70.7, 92.2)
_MOUTH_CANONICAL_WIDTH = 29.2
_MOUTH_ROI_W = 48
_MOUTH_ROI_H = 32
_MAR_STD_HIGH = 0.045
_MAR_STD_MID = 0.028
_LIP_DIFF_MIN = 8.0
_MOUTH_BLACK_FILL_MAX_RATIO = 0.15
_MAR_MAX_PLAUSIBLE = 0.55


def _is_mouth_cropped_out(aligned_112: np.ndarray) -> bool:
    """Detect half-cropped out-of-frame mouths via pure-black affine padding in the mouth ROI."""
    mouth_patch = aligned_112[78:110, 32:80]
    if mouth_patch.size == 0:
        return True
    if mouth_patch.ndim == 3:
        black_ratio = float(np.mean(np.all(mouth_patch <= 2, axis=2)))
    else:
        black_ratio = float(np.mean(mouth_patch <= 2))
    return black_ratio >= _MOUTH_BLACK_FILL_MAX_RATIO


def classify_lip_metrics(mar_std: float, lip_diff: float, face_frames: int) -> str:
    """Classify shot lip motion into ACTIVE / SILENT_FACE / NO_FACE."""
    if face_frames <= 0:
        return "NO_FACE"
    if face_frames < 2:
        return "SILENT_FACE"
    if mar_std >= _MAR_STD_HIGH or (mar_std >= _MAR_STD_MID and lip_diff >= _LIP_DIFF_MIN):
        return "ACTIVE"
    return "SILENT_FACE"


def _compute_mar_and_rois(aligned_112: np.ndarray) -> tuple[float, np.ndarray, np.ndarray] | None:
    """Extract normalized mouth aperture proxy and mean-centered mouth/upper-face ROIs."""
    if aligned_112 is None or aligned_112.size == 0 or aligned_112.shape[0] < 110 or aligned_112.shape[1] < 84:
        return None
    if _is_mouth_cropped_out(aligned_112):
        return None
    if aligned_112.ndim == 3:
        gray_full = cv2.cvtColor(aligned_112, cv2.COLOR_BGR2GRAY)
    else:
        gray_full = aligned_112

    mouth_crop = gray_full[78:110, 32:80]
    if mouth_crop.size == 0:
        return None
    mouth_roi = cv2.resize(mouth_crop, (_MOUTH_ROI_W, _MOUTH_ROI_H), interpolation=cv2.INTER_AREA).astype(np.float32)
    mouth_norm = mouth_roi - float(np.mean(mouth_roi))

    upper_crop = gray_full[32:66, 28:84]
    upper_roi = upper_crop.astype(np.float32)
    upper_norm = upper_roi - float(np.mean(upper_roi))

    # Central mouth band for vertical lip-opening gradient detection
    band = mouth_roi[4:28, 12:36]
    prof = np.mean(band, axis=1)
    # 3-tap smoothing to suppress sensor noise while preserving lip edges
    if prof.size >= 5:
        prof = np.convolve(np.pad(prof, 1, mode="edge"), np.array([0.25, 0.5, 0.25], dtype=np.float32), mode="valid")
    grad = np.diff(prof)
    if grad.size < 4:
        return None
    top_search_end = min(14, grad.size - 2)
    top_y = int(np.argmin(grad[:top_search_end]))
    bot_slice = grad[top_y + 1 :]
    if bot_slice.size == 0:
        return None
    bot_y = top_y + 1 + int(np.argmax(bot_slice))
    mar = float(bot_y - top_y) / _MOUTH_CANONICAL_WIDTH
    if mar > _MAR_MAX_PLAUSIBLE:
        return None
    return mar, mouth_norm, upper_norm


def _count_mar_oscillations(mars: list[float], min_step: float = 0.025) -> int:
    """Count significant open/close direction reversals in MAR using anchor hysteresis."""
    if len(mars) < 3:
        return 0
    anchor = float(mars[0])
    last_dir = 0
    reversals = 0
    for m in mars[1:]:
        val = float(m)
        diff = val - anchor
        if last_dir == 1 and val > anchor:
            anchor = val
            continue
        if last_dir == -1 and val < anchor:
            anchor = val
            continue
        if abs(diff) < min_step:
            continue
        cur_dir = 1 if diff > 0 else -1
        if last_dir != 0 and cur_dir != last_dir:
            reversals += 1
        last_dir = cur_dir
        anchor = val
    return reversals


def analyze_aligned_mouth_sequence(aligned_faces_112: list[np.ndarray]) -> dict[str, Any]:
    """Compute lip motion metrics directly from a sequence of 112x112 aligned face crops."""
    mars: list[float] = []
    mouth_rois: list[np.ndarray] = []
    upper_rois: list[np.ndarray] = []

    for face_img in aligned_faces_112:
        res = _compute_mar_and_rois(face_img)
        if res is None:
            continue
        mar, mouth_norm, upper_norm = res
        mars.append(mar)
        mouth_rois.append(mouth_norm)
        upper_rois.append(upper_norm)

    n = len(mouth_rois)
    if not aligned_faces_112:
        return {"status": "NO_FACE", "mar_std": 0.0, "lip_diff": 0.0, "face_frames": 0, "oscillations": 0}
    if n < 2:
        return {
            "status": "SILENT_FACE",
            "mar_std": 0.0,
            "lip_diff": 0.0,
            "face_frames": len(aligned_faces_112),
            "oscillations": 0,
        }

    raw_lip_diffs: list[float] = []
    upper_diffs: list[float] = []
    eff_lip_diffs: list[float] = []
    for i in range(n - 1):
        ld = float(np.mean(np.abs(mouth_rois[i + 1] - mouth_rois[i])))
        ud = float(np.mean(np.abs(upper_rois[i + 1] - upper_rois[i])))
        raw_lip_diffs.append(ld)
        upper_diffs.append(ud)
        if ud >= 10.0:
            eff_lip_diffs.append(max(0.0, ld - 0.75 * ud))
        else:
            eff_lip_diffs.append(ld)

    med_raw_lip = float(np.median(raw_lip_diffs))
    med_upper = float(np.median(upper_diffs))
    med_eff_lip = float(np.median(eff_lip_diffs))

    # Reject global face/hand/mask occlusion frames (e.g. applying/peeling a face mask)
    global_occluded = med_upper >= 12.0 and med_raw_lip < 1.15 * med_upper
    if global_occluded:
        mar_std = 0.0
        lip_diff = round(med_eff_lip, 2)
        oscillations = 0
    else:
        # Exclude individual outlier frames where upper face suddenly changed (hand passing over face)
        upper_stack = np.stack(upper_rois, axis=0)
        upper_med = np.median(upper_stack, axis=0)
        clean_mars = [
            m
            for m, ur in zip(mars, upper_rois)
            if float(np.mean(np.abs(ur - upper_med))) <= 18.0
        ]
        if len(clean_mars) >= 2:
            mar_std = float(np.std(clean_mars))
            oscillations = _count_mar_oscillations(clean_mars)
        else:
            mar_std = float(np.std(mars))
            oscillations = _count_mar_oscillations(mars)
        lip_diff = round(med_eff_lip, 2)

        # If upper face itself is unstable and effective localized mouth diff is tiny, damp mask-induced MAR jumps
        if med_upper >= 7.5 and med_eff_lip < 6.0 and med_raw_lip < 1.45 * med_upper:
            mar_std = min(mar_std, 0.025)
        # Ensure strong localized speech motion on long shots isn't drowned out by inter-sample head sway
        if med_raw_lip >= 18.0 and med_raw_lip >= 1.15 * med_upper and lip_diff < _LIP_DIFF_MIN:
            lip_diff = round(max(lip_diff, med_raw_lip - 0.5 * med_upper), 2)

    status = classify_lip_metrics(mar_std, lip_diff, n)
    return {
        "status": status,
        "mar_std": round(mar_std, 4),
        "lip_diff": round(float(lip_diff), 2),
        "face_frames": n,
        "oscillations": oscillations,
    }


def is_static_avatar_sticker(
    aligned_faces_112: list[np.ndarray],
    boxes_norm: list[tuple[float, float, float, float]],
) -> bool:
    """Detect small pixel-frozen avatar overlay stickers regardless of screen position."""
    n = len(aligned_faces_112)
    if n < 2 or len(boxes_norm) != n:
        return False
    xs = [float(b[0]) for b in boxes_norm]
    ys = [float(b[1]) for b in boxes_norm]
    ws = [float(b[2]) for b in boxes_norm]
    hs = [float(b[3]) for b in boxes_norm]
    if float(np.median(ws)) >= 0.16:
        return False
    max_drift = max(max(xs) - min(xs), max(ys) - min(ys), max(ws) - min(ws), max(hs) - min(hs))
    if max_drift >= 0.01:
        return False
    diffs: list[float] = []
    for i in range(n - 1):
        a = cv2.cvtColor(aligned_faces_112[i], cv2.COLOR_BGR2GRAY) if aligned_faces_112[i].ndim == 3 else aligned_faces_112[i]
        b = cv2.cvtColor(aligned_faces_112[i + 1], cv2.COLOR_BGR2GRAY) if aligned_faces_112[i + 1].ndim == 3 else aligned_faces_112[i + 1]
        if a.shape != b.shape:
            return False
        diffs.append(float(np.mean(np.abs(b.astype(np.float32) - a.astype(np.float32)))))
    return bool(diffs) and float(np.median(diffs)) < 1.5


def _detect_and_align_face_112_with_box(
    detector: Any,
    image: np.ndarray,
    *,
    min_width_ratio: float = 0.10,
) -> tuple[np.ndarray, tuple[float, float, float, float]] | None:
    h, w = image.shape[:2]
    if h < 40 or w < 40:
        return None
    scale = min(1.0, 640.0 / max(h, w))
    resized = (
        cv2.resize(image, (max(1, round(w * scale)), max(1, round(h * scale))), interpolation=cv2.INTER_AREA)
        if scale < 1.0
        else image
    )
    rh, rw = resized.shape[:2]
    detector.setInputSize((rw, rh))
    _, faces = detector.detect(resized)
    if faces is None or len(faces) == 0:
        return None
    face = max(faces, key=lambda f: float(f[2]) * float(f[3]))
    min_dim = min(rh, rw)
    if float(face[2]) < min_width_ratio * min_dim:
        return None
    aligned = persona_registry._align_arcface_112(resized, face)
    if aligned is None:
        return None
    box_norm = (
        float(face[0]) / max(1.0, float(rw)),
        float(face[1]) / max(1.0, float(rh)),
        float(face[2]) / max(1.0, float(rw)),
        float(face[3]) / max(1.0, float(rh)),
    )
    return aligned, box_norm


def _detect_and_align_face_112(detector: Any, image: np.ndarray, *, min_width_ratio: float = 0.10) -> np.ndarray | None:
    res = _detect_and_align_face_112_with_box(detector, image, min_width_ratio=min_width_ratio)
    return res[0] if res is not None else None


def _sample_frame_indices(start_frame: int, end_frame: int, dur_sec: float) -> list[int]:
    span = max(1, int(end_frame) - int(start_frame))
    if dur_sec < 0.8:
        n_pts = 4
    elif dur_sec > 4.0:
        n_pts = 8
    else:
        n_pts = 6
    n_pts = min(n_pts, span)
    if n_pts <= 1:
        return [int(start_frame) + span // 2]
    return sorted({
        max(int(start_frame), min(int(end_frame) - 1, int(start_frame) + int(round((i + 0.5) * span / n_pts))))
        for i in range(n_pts)
    })


def _sample_burst_windows(
    start_frame: int,
    end_frame: int,
    dur_sec: float,
    fps: float = 30.0,
) -> list[list[int]]:
    """Use 3 short ~0.15s burst windows (5 frames each) on shots >3s so head sway never zeroes out speech motion."""
    if dur_sec <= 3.0:
        return [_sample_frame_indices(start_frame, end_frame, dur_sec)]
    sf = int(start_frame)
    ef = max(sf + 1, int(end_frame))
    span = ef - sf
    safe_fps = float(fps) if fps and fps > 1.0 else 30.0
    max_step = max(1, (span // 3) // 4)
    step = min(max(2, int(round(safe_fps * 0.15))), max_step)
    windows: list[list[int]] = []
    for ratio in (0.20, 0.50, 0.80):
        center = sf + int(round(span * ratio))
        half = (4 * step) // 2
        w_start = max(sf, min(ef - 1 - 4 * step, center - half))
        pts = sorted({max(sf, min(ef - 1, w_start + k * step)) for k in range(5)})
        if pts:
            windows.append(pts)
    return windows or [_sample_frame_indices(sf, ef, dur_sec)]


def aggregate_burst_window_results(
    win_results: list[dict[str, Any]],
    total_windows: int | None = None,
) -> dict[str, Any]:
    """Aggregate per-window lip motion results, rejecting isolated monotonic smiles/head-turns on long shots."""
    empty = {"status": "NO_FACE", "mar_std": 0.0, "lip_diff": 0.0, "face_frames": 0, "oscillations": 0}
    if not win_results:
        return empty
    n_win = total_windows if total_windows is not None else len(win_results)
    active_results = [r for r in win_results if r["status"] == "ACTIVE"]
    silent_results = [r for r in win_results if r["status"] == "SILENT_FACE"]
    if n_win <= 1:
        if active_results:
            return max(active_results, key=lambda r: (float(r["mar_std"]), float(r["lip_diff"])))
        if silent_results:
            return max(silent_results, key=lambda r: (float(r["mar_std"]), float(r["lip_diff"])))
        return empty

    if len(active_results) >= 2:
        return max(active_results, key=lambda r: (float(r["mar_std"]), float(r["lip_diff"])))
    osc_active = [
        r for r in active_results
        if int(r.get("oscillations", 0)) >= 2 and float(r.get("mar_std", 0.0)) >= 0.05
    ]
    if osc_active:
        return max(osc_active, key=lambda r: (float(r["mar_std"]), float(r["lip_diff"])))
    if silent_results:
        return max(silent_results, key=lambda r: (float(r["mar_std"]), float(r["lip_diff"])))
    if active_results:
        demoted = dict(max(active_results, key=lambda r: (float(r["mar_std"]), float(r["lip_diff"]))))
        demoted["status"] = "SILENT_FACE"
        return demoted
    return empty


def analyze_shots_lip_motion(
    video_path: Path | None,
    shots: list[dict[str, Any]],
    *,
    min_width_ratio: float = 0.10,
) -> dict[int, dict[str, Any]]:
    """Detect per-shot lip motion status in a single VideoCapture pass using local YuNet."""
    if video_path is None or not video_path.is_file() or not shots:
        return {}
    with persona_registry._cv_lock:
        detector = persona_registry._load_face_detector(str(persona_registry._model_root()))
    if detector is None:
        logger.debug("YuNet 人脸检测模型不可用，跳过本地唇动检测")
        return {}

    cap = cv2.VideoCapture(str(video_path))
    if not cap.isOpened():
        return {}
    fps = float(cap.get(cv2.CAP_PROP_FPS) or 0.0)
    if fps <= 1.0:
        fps = 30.0
    results: dict[int, dict[str, Any]] = {}
    try:
        with persona_registry._cv_lock:
            for shot in shots:
                ix = int(shot["index"])
                a = int(shot["start_frame"])
                b = max(a + 1, int(shot["end_frame"]))
                dur = max(0.0, float(shot.get("end_sec", 0.0) or 0.0) - float(shot.get("start_sec", 0.0) or 0.0))
                windows = _sample_burst_windows(a, b, dur, fps)
                frame_cache: dict[int, tuple[np.ndarray, tuple[float, float, float, float]] | None] = {}

                def _probe(fr: int) -> tuple[np.ndarray, tuple[float, float, float, float]] | None:
                    if fr in frame_cache:
                        return frame_cache[fr]
                    cap.set(cv2.CAP_PROP_POS_FRAMES, fr)
                    ok, img = cap.read()
                    res = _detect_and_align_face_112_with_box(detector, img, min_width_ratio=min_width_ratio) if (ok and img is not None) else None
                    frame_cache[fr] = res
                    return res

                # Fast-path probe before reading all frames in the shot
                mid_win = windows[len(windows) // 2]
                found_any = _probe(mid_win[len(mid_win) // 2]) is not None
                if not found_any and len(windows) >= 2:
                    first_win = windows[0]
                    found_any = _probe(first_win[len(first_win) // 2]) is not None
                elif not found_any and len(mid_win) >= 3:
                    found_any = _probe(mid_win[len(mid_win) // 4]) is not None
                if not found_any:
                    results[ix] = {"status": "NO_FACE", "mar_std": 0.0, "lip_diff": 0.0, "face_frames": 0, "oscillations": 0}
                    continue

                all_aligned: list[np.ndarray] = []
                all_boxes: list[tuple[float, float, float, float]] = []
                window_aligned_lists: list[list[np.ndarray]] = []
                seen_frames: set[int] = set()
                for win in windows:
                    w_aligned: list[np.ndarray] = []
                    for fr in win:
                        res = _probe(fr)
                        if res is not None:
                            al, box = res
                            w_aligned.append(al)
                            if fr not in seen_frames:
                                seen_frames.add(fr)
                                all_aligned.append(al)
                                all_boxes.append(box)
                    if w_aligned:
                        window_aligned_lists.append(w_aligned)

                if not all_aligned or is_static_avatar_sticker(all_aligned, all_boxes):
                    results[ix] = {"status": "NO_FACE", "mar_std": 0.0, "lip_diff": 0.0, "face_frames": 0, "oscillations": 0}
                    continue

                win_results = [analyze_aligned_mouth_sequence(wa) for wa in window_aligned_lists]
                results[ix] = aggregate_burst_window_results(win_results, total_windows=len(windows))
    except Exception:
        logger.warning("本地唇动检测异常，已降级跳过", exc_info=True)
    finally:
        cap.release()
    return results
