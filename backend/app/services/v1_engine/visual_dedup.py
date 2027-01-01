"""Local 0-token multi-frame visual fingerprinting & cross-video deduplication (v2).

Uses center-ROI 16x16 per-channel zero-mean unit-norm BGR vectors (ZNCC, 768 dims)
extracted from `preview.mp4` when frame-aligned (falling back to the original file).

Matches the same underlying mother footage across different edits, including:
- Different burned subtitles / corner watermarks / disclaimers (center ROI crop)
- Different trimmed durations & sub-clip overlaps (monotonic LIS frame alignment)
- Additive brightness shifts / mild per-channel color grading (per-channel ZNCC)
- Horizontal mirror flips (normal & mirrored ZNCC)

Uses anchor-verified clustering (no transitive Union-Find chaining) and tighter
same-source thresholds so different women or fixed-tripod dialogue beats never
collapse into mega-groups.
"""
from __future__ import annotations

import base64
import difflib
import hashlib
import json
import logging
import os
import re
from collections import defaultdict
from pathlib import Path
from typing import Any

import cv2
import numpy as np
from sqlalchemy import select

from app.models import (
    ClipAsset,
    ClipFrameworkRevision,
    ClipRevision,
    ClipSource,
)
from app.services.clip_lab_storage import media_path

logger = logging.getLogger(__name__)

VISUAL_FP_VERSION = 2
FP_FILENAME = "visual_fp_v2.json"

# Center ROI excludes top watermarks and bottom burned subtitles / disclaimers
ROI_Y_START = 0.14
ROI_Y_END = 0.72
ROI_X_START = 0.08
ROI_X_END = 0.92

PATCH_SIZE = 16
PATCH_DIMS = PATCH_SIZE * PATCH_SIZE * 3
MIN_GRAY_STD = 8.0
MIN_VEC_NORM = 6.0 * float(np.sqrt(PATCH_DIMS))

SAMPLE_INTERVAL_SEC = 0.35
MIN_SAMPLES_PER_SHOT = 3
MAX_SAMPLES_PER_SHOT = 24
NEAR_DURATION_RATIO = 0.15
FW_PURE_COPY_DURATION_RATIO = 0.05
FW_PURE_COPY_TEXT_SIM = 0.95
_TEXT_STRIP_RE = re.compile(r"[\s,，。！？、;；:：·•\-_/()（）\[\]【】\"'“”‘’]+")

# ZNCC similarity thresholds
CROSS_FRAME_NORM = 0.90
CROSS_CHAIN_NORM = 0.92
CROSS_FRAME_MIR = 0.91
CROSS_CHAIN_MIR = 0.93
SAME_SRC_FRAME = 0.965
SAME_SRC_CHAIN = 0.975
SLIDING_CHAIN_MIN = 0.935


def _cuts_sha(cuts: list[int]) -> str:
    raw = json.dumps([int(c) for c in cuts], separators=(",", ":")).encode("utf-8")
    return hashlib.sha1(raw).hexdigest()


def _short_hash(text: str) -> str:
    return hashlib.sha1(text.encode("utf-8")).hexdigest()[:12]


def _frame_features(bgr_frame: np.ndarray) -> dict[str, Any] | None:
    if bgr_frame is None or bgr_frame.size == 0:
        return None
    h, w = bgr_frame.shape[:2]
    if h < 16 or w < 16:
        return None
    y0, y1 = int(round(h * ROI_Y_START)), int(round(h * ROI_Y_END))
    x0, x1 = int(round(w * ROI_X_START)), int(round(w * ROI_X_END))
    roi = bgr_frame[y0:max(y0 + 8, y1), x0:max(x0 + 8, x1)]
    if roi.size == 0:
        return None
    gray = cv2.cvtColor(roi, cv2.COLOR_BGR2GRAY)
    if float(np.std(gray)) < MIN_GRAY_STD:
        return None
    blurred = cv2.GaussianBlur(roi, (3, 3), 0)
    small = cv2.resize(blurred, (PATCH_SIZE, PATCH_SIZE), interpolation=cv2.INTER_AREA)
    # Check pre-norm variance across per-channel zero-meaned patch
    f32 = small.astype(np.float32)
    centered = f32 - f32.mean(axis=(0, 1), keepdims=True)
    if float(np.linalg.norm(centered)) < MIN_VEC_NORM:
        return None
    return {
        "p": base64.b64encode(small.tobytes()).decode("ascii"),
    }


def _plan_sample_frames(start_frame: int, end_frame: int, fps: float) -> list[int]:
    length = max(0, end_frame - start_frame)
    if length <= 0:
        return []
    safe_fps = max(1.0, float(fps or 30.0))
    dur_sec = length / safe_fps
    n = int(round(dur_sec / SAMPLE_INTERVAL_SEC)) + 1
    n = max(MIN_SAMPLES_PER_SHOT, min(MAX_SAMPLES_PER_SHOT, n))
    inner_start = start_frame + int(round(length * 0.10))
    inner_end = end_frame - 1 - int(round(length * 0.10))
    if inner_end < inner_start:
        inner_start = start_frame
        inner_end = end_frame - 1
    span = inner_end - inner_start
    if span <= 0:
        return [inner_start]
    if n >= span + 1:
        return list(range(inner_start, inner_end + 1))
    pts = np.linspace(inner_start, inner_end, num=n)
    return sorted({int(round(p)) for p in pts})


def _open_aligned_capture(source_path: Path, work_dir: Path, frame_count: int) -> tuple[cv2.VideoCapture | None, str]:
    """Prefer frame-aligned preview.mp4 proxy (~10x faster); fall back to source_path."""
    preview_path = work_dir / "preview.mp4"
    if preview_path.is_file():
        cap = cv2.VideoCapture(str(preview_path))
        if cap.isOpened():
            cap_fc = int(cap.get(cv2.CAP_PROP_FRAME_COUNT) or 0)
            tol = max(10, int(round(frame_count * 0.05)))
            if cap_fc > 0 and abs(cap_fc - frame_count) <= tol:
                return cap, "preview"
        cap.release()
    if source_path.is_file():
        cap = cv2.VideoCapture(str(source_path))
        if cap.isOpened():
            return cap, "source"
        cap.release()
    return None, ""


def load_cached_visual_fp(work_dir: Path, cuts: list[int] | None = None) -> dict[str, Any] | None:
    fp_path = work_dir / FP_FILENAME
    if not fp_path.is_file():
        return None
    try:
        data = json.loads(fp_path.read_text(encoding="utf-8"))
        if not isinstance(data, dict) or data.get("version") != VISUAL_FP_VERSION:
            return None
        if cuts is not None and data.get("cuts_sha") != _cuts_sha(cuts):
            return None
        return data
    except Exception:
        return None


def extract_source_visual_fp(
    source_path: Path,
    work_dir: Path,
    cuts: list[int],
    frame_count: int,
    fps: float,
    *,
    force: bool = False,
) -> dict[str, Any]:
    """Extract and atomically cache center-ROI 16x16 BGR ZNCC fingerprints per shot."""
    if not force:
        cached = load_cached_visual_fp(work_dir, cuts)
        if cached is not None:
            return cached

    safe_fps = max(1.0, float(fps or 30.0))
    clean_cuts = sorted({int(c) for c in cuts if 0 < int(c) < frame_count})
    bounds = [0, *clean_cuts, int(frame_count)]
    shot_plans: list[tuple[int, int, int, list[int]]] = []
    all_targets: list[int] = []
    for idx, (a, b) in enumerate(zip(bounds, bounds[1:]), 1):
        if b <= a:
            continue
        targets = _plan_sample_frames(a, b, safe_fps)
        shot_plans.append((idx, a, b, targets))
        all_targets.extend(targets)

    unique_targets = sorted(set(all_targets))
    frame_feats: dict[int, dict[str, Any]] = {}

    cap, decoded_from = _open_aligned_capture(source_path, work_dir, int(frame_count))
    if unique_targets and cap is not None:
        try:
            cur_pos = 0
            for target in unique_targets:
                if target < cur_pos or target - cur_pos > 15:
                    cap.set(cv2.CAP_PROP_POS_FRAMES, target)
                    cur_pos = target
                while cur_pos < target:
                    if not cap.grab():
                        break
                    cur_pos += 1
                ret, frame = cap.read()
                cur_pos += 1
                if not ret or frame is None:
                    continue
                feat = _frame_features(frame)
                if feat is not None:
                    frame_feats[target] = feat
        finally:
            cap.release()

    shots_out: list[dict[str, Any]] = []
    for idx, a, b, targets in shot_plans:
        frames_list: list[dict[str, Any]] = []
        for t in targets:
            feat = frame_feats.get(t)
            if feat is not None:
                frames_list.append({
                    "f": int(t),
                    "t_ms": int(round(t * 1000.0 / safe_fps)),
                    "p": feat["p"],
                })
        shots_out.append({
            "index": idx,
            "start": a,
            "end": b,
            "duration_ms": int(round((b - a) * 1000.0 / safe_fps)),
            "frames": frames_list,
        })

    payload = {
        "version": VISUAL_FP_VERSION,
        "decoded_from": decoded_from,
        "cuts_sha": _cuts_sha(clean_cuts),
        "fps": round(safe_fps, 4),
        "frame_count": int(frame_count),
        "shots": shots_out,
    }
    work_dir.mkdir(parents=True, exist_ok=True)
    tmp_path = work_dir / f"{FP_FILENAME}.{os.getpid()}.tmp"
    tmp_path.write_text(json.dumps(payload, separators=(",", ":")), encoding="utf-8")
    os.replace(tmp_path, work_dir / FP_FILENAME)
    return payload


def _normalize_patch_batch(patches: np.ndarray) -> tuple[np.ndarray, np.ndarray]:
    """Per-channel zero-mean L2-normalize (K, 16, 16, 3) patches; return (norm_vecs, valid_mask)."""
    centered = patches - patches.mean(axis=(1, 2), keepdims=True)
    flat = centered.reshape(patches.shape[0], -1)
    norms = np.linalg.norm(flat, axis=1)
    valid = norms >= MIN_VEC_NORM
    safe_norms = np.where(valid, norms, 1.0)[:, None]
    return flat / safe_norms, valid


def _parse_frames(shot: dict[str, Any]) -> tuple[np.ndarray, np.ndarray, np.ndarray] | None:
    """Return cached (t_ms_int64, norm_vecs_f32, mir_vecs_f32) or None if < 2 valid frames."""
    cached = shot.get("_parsed")
    if cached is not None:
        return cached
    raw_frames = shot.get("frames") or []
    t_list: list[int] = []
    patches: list[np.ndarray] = []
    for fr in raw_frames:
        b64 = fr.get("p")
        if not b64:
            continue
        try:
            buf = base64.b64decode(b64)
            if len(buf) != PATCH_DIMS:
                continue
            arr = np.frombuffer(buf, dtype=np.uint8).reshape(PATCH_SIZE, PATCH_SIZE, 3).astype(np.float32)
            t_list.append(int(fr.get("t_ms", 0)))
            patches.append(arr)
        except Exception:
            continue
    if len(patches) < 2:
        shot["_parsed"] = False
        return None
    batch = np.stack(patches, axis=0)
    norm_vecs, valid = _normalize_patch_batch(batch)
    if int(valid.sum()) < 2:
        shot["_parsed"] = False
        return None
    mir_vecs, _ = _normalize_patch_batch(batch[:, :, ::-1, :])
    t_arr = np.asarray(t_list, dtype=np.int64)
    result = (t_arr[valid], norm_vecs[valid].astype(np.float32), mir_vecs[valid].astype(np.float32))
    shot["_parsed"] = result
    return result


def _match_matrix(
    sim_matrix: np.ndarray,
    t_a: np.ndarray,
    t_b: np.ndarray,
    *,
    frame_thresh: float,
    chain_thresh: float,
    mirrored: bool,
) -> dict[str, Any] | None:
    """Find best monotonic LIS frame alignment over similarity matrix (rows=A, cols=B)."""
    n_a, n_b = sim_matrix.shape
    if n_a < 2 or n_b < 2:
        return None

    # Always iterate along the shorter shot so coverage is symmetric
    swapped = n_a > n_b
    mat = sim_matrix.T if swapped else sim_matrix
    t_short = t_b if swapped else t_a
    t_long = t_a if swapped else t_b
    short_n = mat.shape[0]

    best_j = np.argmax(mat, axis=1)
    best_s = mat[np.arange(short_n), best_j]
    matched_idx = np.nonzero(best_s >= frame_thresh)[0]
    m = int(matched_idx.size)
    if m < 2:
        return None

    # Monotonic subsequence (allow -1 jitter for frame rounding)
    dp_len = [1] * m
    dp_prev = [-1] * m
    for u in range(m):
        ju = int(best_j[matched_idx[u]])
        for v in range(u):
            jv = int(best_j[matched_idx[v]])
            if ju >= jv - 1 and dp_len[v] + 1 > dp_len[u]:
                dp_len[u] = dp_len[v] + 1
                dp_prev[u] = v

    best_end = max(range(m), key=lambda k: dp_len[k])
    lis_len = dp_len[best_end]
    if lis_len < 2:
        return None

    chain: list[int] = []
    cur = best_end
    while cur >= 0:
        chain.append(int(matched_idx[cur]))
        cur = dp_prev[cur]
    chain.reverse()

    coverage = lis_len / short_n
    avg_sim = float(best_s[chain].mean())
    if avg_sim < chain_thresh:
        return None

    ok = False
    if short_n <= 3 and lis_len >= 2 and coverage >= 0.65:
        ok = True
    elif short_n >= 4 and lis_len >= 3 and coverage >= 0.55:
        ok = True
    elif lis_len >= 3 and avg_sim >= max(chain_thresh, SLIDING_CHAIN_MIN):
        span_short = int(t_short[chain[-1]] - t_short[chain[0]])
        span_long = int(t_long[int(best_j[chain[-1]])] - t_long[int(best_j[chain[0]])])
        if span_short >= 1000 and span_long >= 1000:
            ok = True

    if not ok:
        return None
    return {
        "matched": True,
        "mirrored": mirrored,
        "lis_len": lis_len,
        "coverage": round(coverage, 4),
        "avg_sim": round(avg_sim, 4),
    }


def shots_visual_match(
    shot_a: dict[str, Any],
    shot_b: dict[str, Any],
    *,
    same_source: bool = False,
) -> dict[str, Any] | None:
    """Compare two shot fingerprint dicts across normal and horizontally mirrored orientations."""
    parsed_a = _parse_frames(shot_a)
    parsed_b = _parse_frames(shot_b)
    if not parsed_a or not parsed_b:
        return None
    t_a, a_norm, _a_mir = parsed_a
    t_b, b_norm, b_mir = parsed_b

    if same_source:
        f_norm, c_norm = SAME_SRC_FRAME, SAME_SRC_CHAIN
        f_mir, c_mir = SAME_SRC_FRAME, SAME_SRC_CHAIN
    else:
        f_norm, c_norm = CROSS_FRAME_NORM, CROSS_CHAIN_NORM
        f_mir, c_mir = CROSS_FRAME_MIR, CROSS_CHAIN_MIR

    normal = _match_matrix(a_norm @ b_norm.T, t_a, t_b, frame_thresh=f_norm, chain_thresh=c_norm, mirrored=False)
    mirrored = _match_matrix(a_norm @ b_mir.T, t_a, t_b, frame_thresh=f_mir, chain_thresh=c_mir, mirrored=True)
    if normal and mirrored:
        key = lambda r: (r["avg_sim"], r["lis_len"], r["coverage"])
        return normal if key(normal) >= key(mirrored) else mirrored
    return normal or mirrored


def _prep_fp_for_matching(fp: dict[str, Any]) -> dict[str, Any]:
    for s in fp.get("shots") or []:
        if s.get("_parsed") is None:
            _parse_frames(s)
    return fp


def _canonical_shot_vg(source_id: int, version: int, start_frame: int, end_frame: int) -> str:
    return f"vg_{_short_hash(f'{source_id}:{version}:{start_frame}:{end_frame}')}"


def _canonical_group_vg(child_vgs: list[str]) -> str:
    uniq = sorted({v for v in child_vgs if v})
    if not uniq:
        return ""
    if len(uniq) == 1:
        return uniq[0]
    return f"vgg_{_short_hash('|'.join(uniq))}"


def _canonical_fw_vg(child_vgs: list[str]) -> str:
    uniq = sorted({v for v in child_vgs if v})
    if not uniq:
        return ""
    return f"vgf_{_short_hash('|'.join(uniq))}"


def _stamp_payload_hierarchy(payload: dict[str, Any], shot_vg_by_start: dict[int, str]) -> dict[str, Any]:
    """Stamp visual_group_id & copies across shots, groups, and frameworks in a fresh dict copy."""
    out = dict(payload)
    new_shots: list[dict[str, Any]] = []
    shot_info_by_ix: dict[int, dict[str, Any]] = {}
    for raw_s in out.get("shots") or []:
        if not isinstance(raw_s, dict):
            new_shots.append(raw_s)
            continue
        s = dict(raw_s)
        sf = int(s.get("start_frame") or 0)
        ef = int(s.get("end_frame") or sf)
        vg_id = shot_vg_by_start.get(sf) or str(s.get("visual_group_id") or "")
        if vg_id:
            s["visual_group_id"] = vg_id
            s["copies"] = [{"token": vg_id, "start": sf, "end": ef, "offset": 0}]
        new_shots.append(s)
        if s.get("index") is not None:
            shot_info_by_ix[int(s["index"])] = s
    out["shots"] = new_shots

    new_fws: list[dict[str, Any]] = []
    for raw_fw in out.get("frameworks") or []:
        if not isinstance(raw_fw, dict):
            new_fws.append(raw_fw)
            continue
        fw = dict(raw_fw)
        fw_copies: list[dict[str, Any]] = []
        fw_vgs: list[str] = []
        new_groups: list[dict[str, Any]] = []
        for raw_g in fw.get("groups") or []:
            if not isinstance(raw_g, dict):
                new_groups.append(raw_g)
                continue
            g = dict(raw_g)
            g_copies: list[dict[str, Any]] = []
            g_vgs: list[str] = []
            for ix in g.get("shot_indices") or []:
                try:
                    si = shot_info_by_ix.get(int(ix))
                except (TypeError, ValueError):
                    si = None
                if not si:
                    continue
                vg_id = str(si.get("visual_group_id") or "")
                if vg_id:
                    g_vgs.append(vg_id)
                    fw_vgs.append(vg_id)
                    c_entry = {
                        "token": vg_id,
                        "start": int(si.get("start_frame") or 0),
                        "end": int(si.get("end_frame") or 0),
                        "offset": 0,
                    }
                    g_copies.append(c_entry)
                    fw_copies.append(c_entry)
            g["visual_group_id"] = _canonical_group_vg(g_vgs)
            g["copies"] = g_copies
            new_groups.append(g)
        fw["groups"] = new_groups
        fw["visual_group_id"] = _canonical_fw_vg(fw_vgs)
        fw["shot_vg_sequence"] = list(fw_vgs)
        fw["copies"] = fw_copies
        if not str(fw.get("vo_text") or "").strip():
            fw_vo_parts = [
                str(shot_info_by_ix[int(ix)].get("vo_text") or "").strip()
                for g in new_groups if isinstance(g, dict)
                for ix in (g.get("shot_indices") or [])
                if _safe_int(ix) in shot_info_by_ix
                and str(shot_info_by_ix[int(ix)].get("vo_text") or "").strip()
            ]
            if fw_vo_parts:
                fw["vo_text"] = "".join(fw_vo_parts)
        new_fws.append(fw)
    out["frameworks"] = new_fws
    return out


def _safe_int(val: Any) -> int | None:
    try:
        return int(val)
    except (TypeError, ValueError):
        return None


def _latest_source_payload_row(db, source_id: int, revision_id: int) -> ClipFrameworkRevision | None:
    rows = db.scalars(
        select(ClipFrameworkRevision)
        .where(
            ClipFrameworkRevision.source_id == source_id,
            ClipFrameworkRevision.revision_id == revision_id,
        )
        .order_by(ClipFrameworkRevision.version.desc())
    ).all()
    for wanted in ("confirmed", "draft", "analysis"):
        for r in rows:
            if r.kind == wanted and isinstance(r.payload, dict) and str(r.payload.get("schema_version") or "").startswith("1."):
                return r
    return None


def annotate_payload_visual_groups(
    db,
    source: ClipSource,
    revision: ClipRevision,
    payload: dict[str, Any],
) -> dict[str, Any]:
    """Assign anchor-verified cross-video visual_group_id & copies before save/catalog."""
    if not source.work_key or not source.stream_info or not isinstance(payload, dict):
        return payload

    work_dir = media_path(source.work_key)
    source_path = media_path(source.storage_key)
    cuts = list(revision.cuts or [])
    frame_count = int(source.stream_info.get("frame_count") or payload.get("frame_count") or 0)
    fps = float(source.stream_info.get("fps") or payload.get("fps") or 30.0)
    if frame_count <= 0:
        return payload

    try:
        my_fp = extract_source_visual_fp(source_path, work_dir, cuts, frame_count, fps)
    except Exception as exc:
        logger.warning("提取视觉指纹失败 source=%s: %s", source.id, exc)
        return payload

    _prep_fp_for_matching(my_fp)

    # One anchor shot (longest duration) per existing visual_group_id in same brand
    other_sources = db.scalars(
        select(ClipSource).where(
            ClipSource.brand_id == source.brand_id,
            ClipSource.id != source.id,
            ClipSource.deleted_at.is_(None),
            ClipSource.removed_at.is_(None),
            ClipSource.work_key.is_not(None),
        )
    ).all()
    anchors_by_vg: dict[str, tuple[int, int, dict[str, Any]]] = {}  # vg -> (dur_ms, source_id, fp_shot)
    for other in other_sources:
        other_rev = db.scalar(
            select(ClipRevision).where(
                ClipRevision.source_id == other.id,
                ClipRevision.version == other.version,
            )
        )
        if not other_rev:
            continue
        other_fw = _latest_source_payload_row(db, other.id, other_rev.id)
        if not other_fw or not isinstance(other_fw.payload, dict):
            continue
        other_fp = load_cached_visual_fp(media_path(other.work_key), list(other_rev.cuts or []))
        if not other_fp:
            continue
        _prep_fp_for_matching(other_fp)
        vg_by_start: dict[int, str] = {}
        for os_shot in other_fw.payload.get("shots") or []:
            if isinstance(os_shot, dict) and os_shot.get("visual_group_id"):
                vg_by_start[int(os_shot.get("start_frame") or 0)] = str(os_shot["visual_group_id"])
        for fp_shot in other_fp.get("shots") or []:
            vg = vg_by_start.get(int(fp_shot.get("start") or 0))
            if not vg:
                continue
            dur_ms = int(fp_shot.get("duration_ms") or 0)
            prev = anchors_by_vg.get(vg)
            if prev is None or dur_ms > prev[0]:
                anchors_by_vg[vg] = (dur_ms, other.id, fp_shot)

    shot_vg_by_start: dict[int, str] = {}
    my_anchors: list[tuple[str, dict[str, Any]]] = []

    for fp_shot in my_fp.get("shots") or []:
        s_start = int(fp_shot.get("start") or 0)
        s_end = int(fp_shot.get("end") or s_start)
        best_vg: str | None = None
        best_sim = -1.0

        # Match against existing brand anchors (no transitive chaining)
        for vg, (_dur, anchor_sid, anchor_shot) in anchors_by_vg.items():
            res = shots_visual_match(fp_shot, anchor_shot, same_source=(source.id == anchor_sid))
            if res and res["avg_sim"] > best_sim:
                best_sim = res["avg_sim"]
                best_vg = vg

        # Also match against earlier shots inside the same video using strict same_source threshold
        for vg, prev_shot in my_anchors:
            res = shots_visual_match(fp_shot, prev_shot, same_source=True)
            if res and res["avg_sim"] > best_sim:
                best_sim = res["avg_sim"]
                best_vg = vg

        if best_vg:
            canonical = best_vg
        else:
            canonical = _canonical_shot_vg(source.id, revision.version, s_start, s_end)
            my_anchors.append((canonical, fp_shot))
        shot_vg_by_start[s_start] = canonical

    return _stamp_payload_hierarchy(payload, shot_vg_by_start)


def _asset_quality_key(asset: ClipAsset) -> tuple[bool, int, int]:
    prof = asset.profile if isinstance(asset.profile, dict) else {}
    return (bool(prof.get("clean_edition")), int(asset.duration_ms or 0), -int(asset.id or 0))


def _dedup_bucket(assets: list[ClipAsset]) -> list[tuple[ClipAsset, ClipAsset]]:
    """Return list of (loser, winner) pairs for near-duration duplicates (<= ±15%)."""
    if len(assets) < 2:
        return []
    ranked = sorted(assets, key=_asset_quality_key, reverse=True)
    kept: list[ClipAsset] = []
    losers: list[tuple[ClipAsset, ClipAsset]] = []
    for cand in ranked:
        c_dur = max(1, int(cand.duration_ms or 0))
        winner = None
        for k in kept:
            k_dur = max(1, int(k.duration_ms or 0))
            if abs(c_dur - k_dur) / max(c_dur, k_dur) <= NEAR_DURATION_RATIO:
                winner = k
                break
        if winner is not None:
            losers.append((cand, winner))
        else:
            kept.append(cand)
    return losers


def framework_shot_vg_sequence(asset: ClipAsset) -> list[str]:
    """Return ordered constituent shot visual_group_id sequence for a framework asset."""
    prof = asset.profile if isinstance(asset.profile, dict) else {}
    seq = prof.get("shot_vg_sequence")
    if isinstance(seq, list):
        cleaned = [str(v) for v in seq if v]
        if cleaned:
            return cleaned
    copies = [c for c in (prof.get("copies") or []) if isinstance(c, dict) and c.get("token")]
    copies.sort(key=lambda c: (int(c.get("start") or 0), int(c.get("end") or 0)))
    return [str(c["token"]) for c in copies]


def framework_text_similarity(text_a: str, text_b: str) -> float:
    """Punctuation-insensitive sequence similarity between two framework transcripts."""
    a = _TEXT_STRIP_RE.sub("", (text_a or "").lower())
    b = _TEXT_STRIP_RE.sub("", (text_b or "").lower())
    if not a and not b:
        return 1.0
    if not a or not b:
        return 0.0
    return float(difflib.SequenceMatcher(None, a, b).ratio())


def is_pure_framework_copy(
    a: ClipAsset,
    b: ClipAsset,
    *,
    text_a: str | None = None,
    text_b: str | None = None,
) -> bool:
    """True only for zero-change pure copies: 100% identical shot sequence, ±5% duration, >=95% VO text."""
    seq_a = framework_shot_vg_sequence(a)
    seq_b = framework_shot_vg_sequence(b)
    if not seq_a or not seq_b or seq_a != seq_b:
        return False
    dur_a = max(1, int(a.duration_ms or 0))
    dur_b = max(1, int(b.duration_ms or 0))
    if abs(dur_a - dur_b) / max(dur_a, dur_b) > FW_PURE_COPY_DURATION_RATIO:
        return False
    ta = text_a if text_a is not None else str((a.profile or {}).get("vo_text") or "")
    tb = text_b if text_b is not None else str((b.profile or {}).get("vo_text") or "")
    return framework_text_similarity(ta, tb) >= FW_PURE_COPY_TEXT_SIM


def _dedup_framework_bucket(
    assets: list[ClipAsset],
    text_by_id: dict[int, str] | None = None,
) -> list[tuple[ClipAsset, ClipAsset]]:
    """Return (loser, winner) pairs ONLY for zero-change pure framework copies."""
    if len(assets) < 2:
        return []
    ranked = sorted(assets, key=_asset_quality_key, reverse=True)
    kept: list[ClipAsset] = []
    losers: list[tuple[ClipAsset, ClipAsset]] = []
    for cand in ranked:
        c_text = text_by_id.get(cand.id) if text_by_id is not None else None
        winner = None
        for k in kept:
            k_text = text_by_id.get(k.id) if text_by_id is not None else None
            if is_pure_framework_copy(cand, k, text_a=c_text, text_b=k_text):
                winner = k
                break
        if winner is not None:
            losers.append((cand, winner))
        else:
            kept.append(cand)
    return losers


def _resolve_framework_vo_texts(db, fw_assets: list[ClipAsset]) -> dict[int, str]:
    """Resolve VO transcript for framework assets, falling back to child shot assets for legacy rows."""
    texts: dict[int, str] = {}
    missing: list[ClipAsset] = []
    for asset in fw_assets:
        prof = asset.profile if isinstance(asset.profile, dict) else {}
        vo = str(prof.get("vo_text") or "").strip()
        if vo:
            texts[asset.id] = vo
        else:
            missing.append(asset)
    if not missing or db is None:
        return texts
    src_rev_pairs = {(a.source_id, a.revision_id) for a in missing}
    shots_by_sr: dict[tuple[int, int], list[ClipAsset]] = defaultdict(list)
    for sid, rid in src_rev_pairs:
        rows = db.scalars(
            select(ClipAsset)
            .where(
                ClipAsset.source_id == sid,
                ClipAsset.revision_id == rid,
                ClipAsset.kind == "shot",
                ClipAsset.deleted_at.is_(None),
            )
            .order_by(ClipAsset.start_frame)
        ).all()
        shots_by_sr[(sid, rid)] = list(rows)
    for asset in missing:
        parts = []
        for s in shots_by_sr.get((asset.source_id, asset.revision_id), ()):
            if s.start_frame >= asset.start_frame and s.end_frame <= asset.end_frame:
                s_vo = str((s.profile or {}).get("vo_text") or "").strip()
                if s_vo:
                    parts.append(s_vo)
        texts[asset.id] = "".join(parts)
    return texts


def apply_near_duration_dedup(db, source: ClipSource, created_assets: list[ClipAsset]) -> int:
    """Keep 1 best active shot/group within ±15% duration, and fold only zero-change pure framework copies."""
    if source.destination != "material" or not created_assets:
        return 0

    targets: set[tuple[str, str, bool]] = set()
    fw_targets: set[tuple[str, str]] = set()
    for asset in created_assets:
        if not asset.active or asset.deleted_at is not None:
            continue
        prof = asset.profile if isinstance(asset.profile, dict) else {}
        vg_id = str(prof.get("visual_group_id") or "")
        if not vg_id:
            continue
        if asset.kind in ("shot", "group"):
            is_hook = prof.get("sg_function") == "SG_HOOK"
            targets.add((asset.kind, vg_id, is_hook))
        elif asset.kind == "framework":
            fw_class = str(prof.get("fw_class") or "")
            fw_targets.add((fw_class, vg_id))

    if not targets and not fw_targets:
        return 0

    deactivated = 0
    for kind, vg_id, is_hook in targets:
        stmt = (
            select(ClipAsset)
            .join(ClipSource, ClipSource.id == ClipAsset.source_id)
            .where(
                ClipAsset.kind == kind,
                ClipAsset.active.is_(True),
                ClipAsset.deleted_at.is_(None),
                ClipSource.deleted_at.is_(None),
                ClipSource.removed_at.is_(None),
                ClipSource.destination == "material",
                ClipSource.brand_id == source.brand_id,
            )
        )
        if not is_hook:
            stmt = stmt.where(ClipAsset.spu_id == source.spu_id)
        peers = [
            a for a in db.scalars(stmt).all()
            if isinstance(a.profile, dict) and str(a.profile.get("visual_group_id") or "") == vg_id
        ]
        for loser, winner in _dedup_bucket(peers):
            loser.active = False
            new_prof = dict(loser.profile)
            new_prof["visual_dedup_hidden"] = True
            new_prof["visual_canonical_asset_id"] = winner.id
            loser.profile = new_prof
            deactivated += 1

    if fw_targets:
        fw_stmt = (
            select(ClipAsset)
            .join(ClipSource, ClipSource.id == ClipAsset.source_id)
            .where(
                ClipAsset.kind == "framework",
                ClipAsset.active.is_(True),
                ClipAsset.deleted_at.is_(None),
                ClipSource.deleted_at.is_(None),
                ClipSource.removed_at.is_(None),
                ClipSource.destination == "material",
                ClipSource.brand_id == source.brand_id,
                ClipAsset.spu_id == source.spu_id,
            )
        )
        all_fws = list(db.scalars(fw_stmt).all())
        for fw_class, vg_id in fw_targets:
            peers = [
                a for a in all_fws
                if a.active
                and isinstance(a.profile, dict)
                and str(a.profile.get("fw_class") or "") == fw_class
                and str(a.profile.get("visual_group_id") or "") == vg_id
            ]
            if len(peers) < 2:
                continue
            vo_texts = _resolve_framework_vo_texts(db, peers)
            for loser, winner in _dedup_framework_bucket(peers, vo_texts):
                loser.active = False
                new_prof = dict(loser.profile)
                new_prof["visual_dedup_hidden"] = True
                new_prof["visual_canonical_asset_id"] = winner.id
                loser.profile = new_prof
                deactivated += 1

    if deactivated:
        db.flush()
    return deactivated


def backfill_all_visual_groups(db) -> dict[str, Any]:
    """Compute v2 ZNCC fingerprints, anchor-verified clusters, and ±15% dedup across all analyzed sources."""
    sources = db.scalars(
        select(ClipSource)
        .where(
            ClipSource.deleted_at.is_(None),
            ClipSource.removed_at.is_(None),
            ClipSource.work_key.is_not(None),
        )
        .order_by(ClipSource.brand_id, ClipSource.id)
    ).all()

    by_brand: dict[int, list[tuple[ClipSource, ClipRevision, ClipFrameworkRevision, dict[str, Any]]]] = defaultdict(list)
    sources_processed = 0
    for src in sources:
        rev = db.scalar(
            select(ClipRevision).where(
                ClipRevision.source_id == src.id,
                ClipRevision.version == src.version,
            )
        )
        if not rev or not src.stream_info:
            continue
        fw_rev = _latest_source_payload_row(db, src.id, rev.id)
        if not fw_rev:
            continue
        src_path = media_path(src.storage_key)
        work_dir = media_path(src.work_key)
        if not src_path.is_file() and not (work_dir / "preview.mp4").is_file():
            continue
        cuts = list(rev.cuts or [])
        frame_count = int(src.stream_info.get("frame_count") or fw_rev.payload.get("frame_count") or 0)
        fps = float(src.stream_info.get("fps") or fw_rev.payload.get("fps") or 30.0)
        if frame_count <= 0:
            continue
        fp = extract_source_visual_fp(src_path, work_dir, cuts, frame_count, fps)
        _prep_fp_for_matching(fp)
        by_brand[src.brand_id].append((src, rev, fw_rev, fp))
        sources_processed += 1

    total_shots = 0
    unique_vgs: set[str] = set()
    vg_to_sources: dict[str, set[int]] = defaultdict(set)
    near_dup_deactivated = 0
    fw_pure_copy_deactivated = 0
    rev_updated = 0
    assets_updated = 0
    mirrored_matches = 0

    for brand_id, entries in by_brand.items():
        # Deterministic ordering by (source_id, start_frame)
        nodes: list[tuple[ClipSource, ClipRevision, dict[str, Any]]] = []
        for src, rev, _fw_rev, fp in entries:
            for fp_shot in fp.get("shots") or []:
                nodes.append((src, rev, fp_shot))
        nodes.sort(key=lambda item: (item[0].id, int(item[2].get("start") or 0)))
        total_shots += len(nodes)

        # Anchor-verified clustering: each shot matches a cluster's anchor directly (no transitive chaining)
        clusters: list[dict[str, Any]] = []
        for src, rev, fp_shot in nodes:
            best_cluster = None
            best_res = None
            for cluster in clusters:
                anchor_sid = cluster["anchor_source_id"]
                res = shots_visual_match(
                    fp_shot,
                    cluster["anchor_shot"],
                    same_source=(src.id == anchor_sid),
                )
                if res and (best_res is None or res["avg_sim"] > best_res["avg_sim"]):
                    best_res = res
                    best_cluster = cluster

            if best_cluster is not None:
                best_cluster["members"].append((src, rev, fp_shot))
                if best_res and best_res.get("mirrored"):
                    mirrored_matches += 1
                # Promote longest shot as anchor for best sub-clip overlap coverage
                if int(fp_shot.get("duration_ms") or 0) > int(best_cluster["anchor_shot"].get("duration_ms") or 0):
                    best_cluster["anchor_shot"] = fp_shot
                    best_cluster["anchor_source_id"] = src.id
            else:
                clusters.append({
                    "anchor_source_id": src.id,
                    "anchor_shot": fp_shot,
                    "members": [(src, rev, fp_shot)],
                })

        key_to_vg: dict[tuple[int, int], str] = {}
        for cluster in clusters:
            members = sorted(
                cluster["members"],
                key=lambda item: (item[0].id, int(item[2].get("start") or 0)),
            )
            c_src, c_rev, c_shot = members[0]
            vg_id = _canonical_shot_vg(
                c_src.id,
                c_rev.version,
                int(c_shot.get("start") or 0),
                int(c_shot.get("end") or 0),
            )
            unique_vgs.add(vg_id)
            for m_src, _m_rev, m_shot in members:
                sf = int(m_shot.get("start") or 0)
                key_to_vg[(m_src.id, sf)] = vg_id
                vg_to_sources[vg_id].add(m_src.id)

        # Stamp every latest ClipFrameworkRevision.payload and every ClipAsset for these sources
        for src, rev, fw_rev, _fp in entries:
            shot_vg_by_start = {
                sf: vg for (sid, sf), vg in key_to_vg.items() if sid == src.id
            }
            new_payload = _stamp_payload_hierarchy(fw_rev.payload, shot_vg_by_start)
            fw_rev.payload = new_payload
            rev_updated += 1

            shot_meta: dict[tuple[int, int], tuple[str, list[dict[str, Any]]]] = {}
            group_meta: dict[tuple[int, int], tuple[str, list[dict[str, Any]]]] = {}
            fw_meta: dict[tuple[int, int], tuple[str, list[dict[str, Any]], list[str], str]] = {}
            for s in new_payload.get("shots") or []:
                if isinstance(s, dict):
                    shot_meta[(int(s.get("start_frame") or 0), int(s.get("end_frame") or 0))] = (
                        str(s.get("visual_group_id") or ""),
                        list(s.get("copies") or []),
                    )
            for fw in new_payload.get("frameworks") or []:
                if not isinstance(fw, dict):
                    continue
                fw_meta[(int(fw.get("start_frame") or 0), int(fw.get("end_frame") or 0))] = (
                    str(fw.get("visual_group_id") or ""),
                    list(fw.get("copies") or []),
                    list(fw.get("shot_vg_sequence") or []),
                    str(fw.get("vo_text") or ""),
                )
                for g in fw.get("groups") or []:
                    if isinstance(g, dict):
                        group_meta[(int(g.get("start_frame") or 0), int(g.get("end_frame") or 0))] = (
                            str(g.get("visual_group_id") or ""),
                            list(g.get("copies") or []),
                        )

            src_assets = db.scalars(
                select(ClipAsset).where(
                    ClipAsset.source_id == src.id,
                    ClipAsset.revision_id == rev.id,
                    ClipAsset.deleted_at.is_(None),
                )
            ).all()
            for asset in src_assets:
                prof = dict(asset.profile) if isinstance(asset.profile, dict) else {}
                span = (int(asset.start_frame), int(asset.end_frame))
                if asset.kind == "framework":
                    fmeta = fw_meta.get(span)
                    if fmeta:
                        prof["visual_group_id"] = fmeta[0]
                        prof["copies"] = fmeta[1]
                        if fmeta[2]:
                            prof["shot_vg_sequence"] = fmeta[2]
                        if fmeta[3]:
                            prof["vo_text"] = fmeta[3]
                else:
                    meta = (
                        shot_meta.get(span) if asset.kind == "shot"
                        else group_meta.get(span) if asset.kind == "group"
                        else None
                    )
                    if meta:
                        prof["visual_group_id"] = meta[0]
                        prof["copies"] = meta[1]
                if prof.pop("visual_dedup_hidden", None):
                    prof.pop("visual_canonical_asset_id", None)
                    asset.active = True
                asset.profile = prof
                assets_updated += 1

        db.flush()

        # Run ±15% duration dedup across active material assets of this brand
        mat_assets = db.scalars(
            select(ClipAsset)
            .join(ClipSource, ClipSource.id == ClipAsset.source_id)
            .where(
                ClipSource.brand_id == brand_id,
                ClipSource.deleted_at.is_(None),
                ClipSource.removed_at.is_(None),
                ClipSource.destination == "material",
                ClipAsset.active.is_(True),
                ClipAsset.deleted_at.is_(None),
                ClipAsset.kind.in_(("shot", "group")),
            )
        ).all()
        buckets: dict[tuple[str, str, int], list[ClipAsset]] = defaultdict(list)
        for asset in mat_assets:
            prof = asset.profile if isinstance(asset.profile, dict) else {}
            vg_id = str(prof.get("visual_group_id") or "")
            if not vg_id:
                continue
            scope_spu = 0 if prof.get("sg_function") == "SG_HOOK" else int(asset.spu_id)
            buckets[(asset.kind, vg_id, scope_spu)].append(asset)
        for peers in buckets.values():
            for loser, winner in _dedup_bucket(peers):
                loser.active = False
                new_prof = dict(loser.profile)
                new_prof["visual_dedup_hidden"] = True
                new_prof["visual_canonical_asset_id"] = winner.id
                loser.profile = new_prof
                near_dup_deactivated += 1

        # Zero-change pure-copy dedup for active material framework assets of this brand
        fw_mat_assets = db.scalars(
            select(ClipAsset)
            .join(ClipSource, ClipSource.id == ClipAsset.source_id)
            .where(
                ClipSource.brand_id == brand_id,
                ClipSource.deleted_at.is_(None),
                ClipSource.removed_at.is_(None),
                ClipSource.destination == "material",
                ClipAsset.active.is_(True),
                ClipAsset.deleted_at.is_(None),
                ClipAsset.kind == "framework",
            )
        ).all()
        fw_buckets: dict[tuple[int, str, str], list[ClipAsset]] = defaultdict(list)
        for asset in fw_mat_assets:
            prof = asset.profile if isinstance(asset.profile, dict) else {}
            vg_id = str(prof.get("visual_group_id") or "")
            if not vg_id:
                continue
            fw_buckets[(int(asset.spu_id), str(prof.get("fw_class") or ""), vg_id)].append(asset)
        for peers in fw_buckets.values():
            if len(peers) < 2:
                continue
            vo_texts = _resolve_framework_vo_texts(db, peers)
            for loser, winner in _dedup_framework_bucket(peers, vo_texts):
                loser.active = False
                new_prof = dict(loser.profile)
                new_prof["visual_dedup_hidden"] = True
                new_prof["visual_canonical_asset_id"] = winner.id
                loser.profile = new_prof
                near_dup_deactivated += 1
                fw_pure_copy_deactivated += 1

    active_mat = db.scalars(
        select(ClipAsset)
        .join(ClipSource, ClipSource.id == ClipAsset.source_id)
        .where(
            ClipSource.deleted_at.is_(None),
            ClipSource.removed_at.is_(None),
            ClipSource.destination == "material",
            ClipAsset.active.is_(True),
            ClipAsset.deleted_at.is_(None),
            ClipAsset.kind.in_(("shot", "group")),
        )
    ).all()
    active_vg_counts: dict[tuple[str, str], int] = defaultdict(int)
    for a in active_mat:
        vg_id = str((a.profile or {}).get("visual_group_id") or "")
        if vg_id:
            active_vg_counts[(a.kind, vg_id)] += 1

    cross_video_shared = sum(1 for sids in vg_to_sources.values() if len(sids) > 1)
    multi_duration_kept = sum(1 for cnt in active_vg_counts.values() if cnt > 1)
    db.commit()

    return {
        "version": VISUAL_FP_VERSION,
        "sources_processed": sources_processed,
        "total_shots": total_shots,
        "unique_visual_groups": len(unique_vgs),
        "cross_video_shared_groups": cross_video_shared,
        "mirrored_pair_matches": mirrored_matches,
        "revisions_updated": rev_updated,
        "assets_updated": assets_updated,
        "near_dup_deactivated": near_dup_deactivated,
        "fw_pure_copy_deactivated": fw_pure_copy_deactivated,
        "multi_duration_kept_groups": multi_duration_kept,
    }
