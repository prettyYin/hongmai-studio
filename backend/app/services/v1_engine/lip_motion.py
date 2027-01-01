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
    return mar, mouth_norm, upper_norm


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
    if n == 0:
        return {"status": "NO_FACE", "mar_std": 0.0, "lip_diff": 0.0, "face_frames": 0}
    if n < 2:
        return {"status": "SILENT_FACE", "mar_std": 0.0, "lip_diff": 0.0, "face_frames": n}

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
        else:
            mar_std = float(np.std(mars))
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
    }


def _detect_and_align_face_112(detector: Any, image: np.ndarray, *, min_width_ratio: float = 0.10) -> np.ndarray | None:
    h, w = image.shape[:2]
    if h < 40 or w < 40:
        return None
    scale = min(1.0, 640.0 / max(h, w))
    resized = (
        cv2.resize(image, (max(1, round(w * scale)), max(1, round(h * scale))), interpolation=cv2.INTER_AREA)
        if scale < 1.0
        else image
    )
    detector.setInputSize((resized.shape[1], resized.shape[0]))
    _, faces = detector.detect(resized)
    if faces is None or len(faces) == 0:
        return None
    face = max(faces, key=lambda f: float(f[2]) * float(f[3]))
    min_dim = min(resized.shape[0], resized.shape[1])
    if float(face[2]) < min_width_ratio * min_dim:
        return None
    return persona_registry._align_arcface_112(resized, face)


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
    results: dict[int, dict[str, Any]] = {}
    try:
        with persona_registry._cv_lock:
            for shot in shots:
                ix = int(shot["index"])
                a = int(shot["start_frame"])
                b = max(a + 1, int(shot["end_frame"]))
                dur = max(0.0, float(shot.get("end_sec", 0.0) or 0.0) - float(shot.get("start_sec", 0.0) or 0.0))
                indices = _sample_frame_indices(a, b, dur)

                # Fast-path: check middle probe first; if no face at all, skip remaining frames only when short
                mid_pos = len(indices) // 2
                mid_fr = indices[mid_pos]
                cap.set(cv2.CAP_PROP_POS_FRAMES, mid_fr)
                ok_mid, img_mid = cap.read()
                aligned_map: dict[int, np.ndarray] = {}
                if ok_mid and img_mid is not None:
                    al_mid = _detect_and_align_face_112(detector, img_mid, min_width_ratio=min_width_ratio)
                    if al_mid is not None:
                        aligned_map[mid_fr] = al_mid
                if not aligned_map and len(indices) >= 3:
                    # Probe one extra quarter frame before concluding NO_FACE
                    q_fr = indices[len(indices) // 4]
                    cap.set(cv2.CAP_PROP_POS_FRAMES, q_fr)
                    ok_q, img_q = cap.read()
                    if ok_q and img_q is not None:
                        al_q = _detect_and_align_face_112(detector, img_q, min_width_ratio=min_width_ratio)
                        if al_q is not None:
                            aligned_map[q_fr] = al_q
                    if not aligned_map:
                        results[ix] = {"status": "NO_FACE", "mar_std": 0.0, "lip_diff": 0.0, "face_frames": 0}
                        continue

                for fr in indices:
                    if fr in aligned_map:
                        continue
                    cap.set(cv2.CAP_PROP_POS_FRAMES, fr)
                    ok, img = cap.read()
                    if not ok or img is None:
                        continue
                    al = _detect_and_align_face_112(detector, img, min_width_ratio=min_width_ratio)
                    if al is not None:
                        aligned_map[fr] = al

                ordered = [aligned_map[fr] for fr in indices if fr in aligned_map]
                results[ix] = analyze_aligned_mouth_sequence(ordered)
    except Exception:
        logger.warning("本地唇动检测异常，已降级跳过", exc_info=True)
    finally:
        cap.release()
    return results
