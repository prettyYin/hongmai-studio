"""红脉工坊 v1.0 两阶段多模态自动拆片流水线。

Stage A: 高召回候选切点提案 -> 对比拼图 + 全片时间轴 -> 多模态审核（4条 FP 抑制 + JUMP_CUT 保留 + LONG_TAKE semantic_markers + MISSED_RECOVERED 补漏）
Stage B: L1 物理镜头故事板 + 口播句段 + 品牌/SPU 上下文 + 人工确认 few-shot -> 7大 L3 × 21 子形态 + 8大 L2 + 动态 action_tags + 置信度门控
"""
from __future__ import annotations

import json
import logging
import math
import re
from collections.abc import Callable
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from typing import Any

from app.services.v1_engine import frame_hygiene, lip_motion, persona_registry
from app.services.v1_engine.contact_sheets import (
    build_candidate_sheets,
    build_overview_storyboards,
    build_shot_storyboards,
    build_timeline_sheets,
    resolve_sampling_video,
)
from app.services.v1_engine.model_adapter import BaseMultimodalAdapter, build_adapter
from app.services.v1_engine.speech_cues import (
    ALIGN_VERSION,
    _cuts_sha_for_shots,
    _save_cache as _save_speech_cache,
    align_cues_to_shots,
    apply_missing_phrases_to_cues,
    apply_visual_fixes_to_cache,
    assign_speech_to_shots,
    extract_speech_cues,
    is_aligned_for_shots,
    load_base_speech_cues,
    load_speech_cues,
    suppress_bgm_and_isolated_lyrics,
)
from app.services.v1_engine.taxonomy import (
    CONFIDENCE_AUTO_PASS_THRESHOLD,
    ENGINE_VERSION,
    FW_CLASSES_V11,
    FW_LABELS,
    PERSONA_ROLE_LABELS,
    REPLACE_POLICY_LABELS,
    SG_LABELS,
    SUBJECT_ZONE_LABELS,
    FilteredCut,
    SemanticMarker,
    V1AnalysisResult,
    V1Framework,
    V1Shot,
    V1ShotGroup,
    build_slot_key,
    clean_action_tags,
    load_spec,
    normalize_canonical_intent,
    normalize_fw_code,
    normalize_persona_role,
    normalize_replace_policy,
    normalize_subform,
    normalize_subject_zone,
)

logger = logging.getLogger(__name__)


def _clamp_frame(value: Any, frame_count: int) -> int:
    try:
        n = int(round(float(value)))
    except (TypeError, ValueError):
        return 0
    return max(0, min(frame_count, n))


def _dedupe_cuts(
    raw_cuts: list[int],
    frame_count: int,
    min_gap: int = 4,
    *,
    protected_early_cuts: set[int] | None = None,
) -> list[int]:
    protected = {int(c) for c in (protected_early_cuts or ()) if 0 < int(c) < frame_count}
    valid = sorted(set(int(c) for c in raw_cuts if 0 < int(c) < frame_count) | protected)
    kept: list[int] = []
    for c in valid:
        if c in protected:
            if kept and c - kept[-1] < min_gap and kept[-1] not in protected:
                kept[-1] = c
            elif not kept or c != kept[-1]:
                kept.append(c)
        elif not kept or c - kept[-1] >= min_gap:
            kept.append(c)
    return kept


def _shots_from_cuts(cuts: list[int], frame_count: int, fps: float, score_map: dict[int, float] | None = None) -> list[dict]:
    bounds = [0, *cuts, frame_count]
    shots: list[dict] = []
    smap = score_map or {}
    for i, (a, b) in enumerate(zip(bounds, bounds[1:]), 1):
        shots.append({
            "index": i,
            "start_frame": a,
            "end_frame": b,
            "start_sec": round(a / fps, 3),
            "end_sec": round(b / fps, 3),
            "shot_type": "LONG_TAKE" if (b - a) / fps >= 8.0 else "HARD_CUT",
            "scene_score": round(float(smap.get(a, 0.0)), 2),
            "semantic_markers": [],
            "confidence": 0.85,
        })
    return shots


def _frame_cut_metrics(scores: list[float], frame: int, radius: int = 6) -> dict[str, float | bool]:
    """Measure local peak-to-neighbor contrast while ignoring 24->30fps duplicate zero frames."""
    n = len(scores)
    peak = float(scores[frame]) if 0 <= frame < n else 0.0
    if not scores:
        return {
            "peak": peak,
            "med_nb": 1.0,
            "max_nb": 1.0,
            "peak_to_med": 99.0,
            "peak_to_max": 99.0,
            "is_motion_plateau": False,
            "is_hard_plateau": False,
        }
    lo = max(0, frame - radius)
    hi = min(n, frame + radius + 1)
    all_nb = [float(scores[i]) for i in range(lo, hi) if i != frame]
    nz_nb = sorted(x for x in all_nb if x >= 1.0)
    med_nb = nz_nb[len(nz_nb) // 2] if nz_nb else 1.0
    max_nb = max(all_nb) if all_nb else 1.0
    peak_to_med = peak / max(1.0, med_nb)
    peak_to_max = peak / max(1.0, max_nb)
    return {
        "peak": round(peak, 2),
        "med_nb": round(med_nb, 2),
        "max_nb": round(max_nb, 2),
        "peak_to_med": round(peak_to_med, 2),
        "peak_to_max": round(peak_to_max, 2),
        "is_motion_plateau": peak_to_med < 2.5,
        "is_hard_plateau": (peak_to_med < 2.0 and peak_to_max < 1.8),
    }


def _verify_and_snap_missed_cut(
    raw_frame: int,
    scores: list[float],
    frame_count: int,
    *,
    radius: int = 24,
) -> int | None:
    """Reject hallucinated static-frame missed_cuts and snap real ones to the physical peak."""
    if not (0 < raw_frame < frame_count):
        return None
    if not scores:
        return raw_frame
    lo = max(1, raw_frame - radius)
    hi = min(frame_count - 1, len(scores) - 1, raw_frame + radius)
    if lo > hi:
        return None
    best_frame = max(range(lo, hi + 1), key=lambda i: float(scores[i]))
    best_score = float(scores[best_frame])
    metrics = _frame_cut_metrics(scores, best_frame)
    if best_score >= 12.0 and float(metrics["peak_to_med"]) >= 2.5:
        return best_frame
    return None


def _build_stage_a_prompt(spec: dict[str, Any]) -> str:
    base_prompt = spec["llm_prompts"]["stage_a_l1_audit"]
    return (
        f"{base_prompt}\n\n"
        "【连续运镜与转场通用判定红线】\n"
        "- 同场景/同主体的连续推拉摇移、从手部产品平滑上摇至人物面部、缓慢转头、推进、彩纸/花瓣飘落，**一律严禁切开**，必须过滤为 FP_CAMERA_PAN 或 FP_BURST_CLUSTER。\n"
        "- 仅当首尾明确换人/换场景（含甩镜/叠化转场）或存在单帧高对比硬切/同机位跳切（peak/med 显著高于邻帧）时才保留切点。\n\n"
        "请严格返回如下 JSON 格式（不要输出任何解释或 markdown 标记）：\n"
        "{\n"
        '  "kept_cuts": [{"frame": 120, "cut_type": "HARD_CUT", "confidence": 0.92, "reason": "切换为手部特写"}],\n'
        '  "filtered_cuts": [{"frame": 45, "rule_id": "FP_BURST_CLUSTER", "reason": "挥笔动作簇"}],\n'
        '  "missed_cuts": [{"frame": 310, "time_sec": 10.33, "confidence": 0.85, "reason": "深色膏体硬切至眼部微距"}],\n'
        '  "long_take_markers": [{"time_sec": 15.4, "from_func": "SG_DEMO", "to_func": "SG_COMPARE", "desc": "放下刷子睁眼对比"}],\n'
        '  "opening_cover": {"frame": 30, "is_opening_cover": false, "reason": "仅当提示中附带片头静态封面候选时填写"}\n'
        "}\n"
        "约束：\n"
        "- cut_type 仅允许 HARD_CUT / JUMP_CUT / LONG_TAKE / MISSED_RECOVERED。\n"
        "- rule_id 仅允许 FP_BURST_CLUSTER / FP_VFX_FLASH_FADE / FP_OVERLAY_PROP_PIP / FP_CAMERA_PAN。\n"
        "- from_func / to_func 仅允许 SG_HOOK / SG_PAIN / SG_PRODUCT / SG_DEMO / SG_COMPARE / SG_PROOF / SG_TRUST / SG_CTA。"
    )


def run_stage_a_cuts(
    source_path: Path,
    info: dict[str, Any],
    candidates: list[dict[str, Any]],
    *,
    work_dir: Path | None = None,
    adapter: BaseMultimodalAdapter | None = None,
    progress: Callable[[int], None] | None = None,
    batch_size: int = 22,
    max_workers: int = 6,
) -> dict[str, Any]:
    """Audit candidate cuts concurrently with high-score pass-through and parallel timeline check."""
    spec = load_spec()
    client = adapter or build_adapter()
    fps = float(info["fps"])
    frame_count = int(info["frame_count"])
    sample_video = resolve_sampling_video(source_path, work_dir, frame_count)
    duration_sec = info["duration_ms"] / 1000.0
    scores = (info.get("detection") or {}).get("scores") or []
    score_map = {int(c["frame"]): float(c.get("score", 0.0)) for c in candidates}
    ordered = sorted(candidates, key=lambda c: int(c["frame"]))
    sys_prompt = _build_stage_a_prompt(spec)
    kept_meta: dict[int, dict[str, Any]] = {}
    fp_log: list[dict[str, Any]] = []
    markers_raw: list[dict[str, Any]] = []
    valid_rules = {"FP_BURST_CLUSTER", "FP_VFX_FLASH_FADE", "FP_OVERLAY_PROP_PIP", "FP_CAMERA_PAN"}

    if progress:
        progress(56)

    # Opening cover L1 fast visual detection (<=0.5s) and L2 VLM candidate (0.5..1.5s)
    opening_probe = frame_hygiene.detect_opening_cover(sample_video, scores, fps)
    opening_cover_end_frame = int(opening_probe.get("fast_cover_end_frame") or 0)
    opening_cover_method: str | None = "fast_visual" if opening_cover_end_frame > 0 else None
    vlm_cand = opening_probe.get("vlm_candidate_frame")
    protected_early: set[int] = set()
    if 0 < opening_cover_end_frame < frame_count:
        kept_meta[opening_cover_end_frame] = {
            "cut_type": "HARD_CUT",
            "confidence": 0.96,
            "reason": "片头静态封面硬切（L1确定性检测）",
        }
        protected_early.add(opening_cover_end_frame)
    if vlm_cand is not None and 0 < int(vlm_cand) < frame_count:
        vlm_cand = int(vlm_cand)
        if all(abs(int(c["frame"]) - vlm_cand) > 2 for c in ordered):
            ordered.append({
                "frame": vlm_cand,
                "score": float((opening_probe.get("stats") or {}).get("score", 40.0)),
                "source": "opening_cover_l2",
                "is_opening_cover_candidate": True,
            })
            ordered.sort(key=lambda c: int(c["frame"]))
            score_map.setdefault(vlm_cand, float((opening_probe.get("stats") or {}).get("score", 40.0)))
        else:
            for c in ordered:
                if abs(int(c["frame"]) - vlm_cand) <= 2:
                    c["is_opening_cover_candidate"] = True
                    vlm_cand = int(c["frame"])
                    break
    else:
        vlm_cand = None

    # Fast-path isolated, unmistakably sharp hard cuts (skip redundant VLM roundtrip).
    # Never fast-path a motion plateau even if raw score is high.
    normal_audit: list[dict[str, Any]] = []
    plateau_audit: list[dict[str, Any]] = []
    frames_sorted = [int(c["frame"]) for c in ordered]
    for idx, c in enumerate(ordered):
        f = int(c["frame"])
        sc = float(c.get("score", 0.0))
        metrics = _frame_cut_metrics(scores, f)
        enriched = dict(c)
        enriched["peak_to_med"] = metrics["peak_to_med"]
        enriched["peak_to_max"] = metrics["peak_to_max"]
        enriched["med_nb"] = metrics["med_nb"]
        enriched["is_motion_plateau"] = metrics["is_motion_plateau"]
        enriched["is_hard_plateau"] = metrics["is_hard_plateau"]
        prev_gap = (f - frames_sorted[idx - 1]) if idx > 0 else 999
        next_gap = (frames_sorted[idx + 1] - f) if idx + 1 < len(frames_sorted) else 999
        if c.get("is_opening_cover_candidate"):
            normal_audit.append(enriched)
            continue
        if scores and metrics["is_hard_plateau"]:
            fp_log.append(FilteredCut(
                frame=f,
                time_sec=round(f / fps, 3),
                score=round(sc, 2),
                rule_id="FP_CAMERA_PAN",
                reason=f"物理连续运镜/动作平台自动过滤（score={sc:.1f}, med_nb={float(metrics['med_nb']):.1f}, peak/med={float(metrics['peak_to_med']):.2f}x）",
            ).model_dump())
            continue
        if (
            sc >= 78.0
            and prev_gap >= 8
            and next_gap >= 8
            and 0 < f < frame_count
            and (not scores or float(metrics["peak_to_med"]) >= 4.0)
        ):
            kept_meta[f] = {
                "cut_type": "HARD_CUT",
                "confidence": 0.95,
                "reason": "高置信清晰硬切直通",
            }
        elif enriched["is_motion_plateau"]:
            plateau_audit.append(enriched)
        else:
            normal_audit.append(enriched)

    if normal_audit or plateau_audit:
        logger.info(
            "Stage A 切点初筛直通 %d 个高置信硬切，送审常规灰区 %d 个 + 连续运镜平台 %d 个",
            len(kept_meta), len(normal_audit), len(plateau_audit),
        )

    batch_specs: list[tuple[bool, list[dict[str, Any]]]] = []
    for i in range(0, len(normal_audit), batch_size):
        batch_specs.append((False, normal_audit[i : i + batch_size]))
    for i in range(0, len(plateau_audit), max(1, min(batch_size, 14))):
        batch_specs.append((True, plateau_audit[i : i + max(1, min(batch_size, 14))]))

    def _audit_batch(pair: tuple[int, tuple[bool, list[dict[str, Any]]]]) -> tuple[list[dict[str, Any]], dict[str, Any]]:
        bi, (is_wide, batch) = pair
        sheets = build_candidate_sheets(
            sample_video, info, batch,
            rows_per_sheet=8, target_w=180 if is_wide else 220, quality=78, wide_mode=is_wide,
        )
        cand_lines = []
        for c in batch:
            r_val = float(c.get("peak_to_med", 0.0))
            line = (
                f"- f={int(c['frame'])} (t={int(c['frame']) / fps:.2f}s, "
                f"score={float(c.get('score', 0.0)):.1f}, peak/med={r_val:.2f}x)"
            )
            if c.get("is_opening_cover_candidate"):
                line += (
                    " 【片头静态封面候选：请重点核对红线左侧 [0, f) 是否为纯静态图文封面卡片"
                    "（非真实人物动态开场），并在顶层 JSON 返回 "
                    '"opening_cover": {"frame": ' + str(int(c["frame"])) + ', "is_opening_cover": true/false, "reason": "..."}】'
                )
            elif is_wide or c.get("is_motion_plateau"):
                line += (
                    " 【连续运镜/动作平台嫌疑：已拉宽为前后±0.4s共6帧，"
                    "若首尾仍为同场景/同主体连续运镜（如手部上摇至正脸、推进、缓慢转头、彩纸飘落）"
                    "必须过滤为 FP_CAMERA_PAN / FP_BURST_CLUSTER；仅当首尾彻底换人或换场景的甩镜/叠化转场才保留】"
                )
            cand_lines.append(line)
        window_desc = "红线左侧为切前±0.4s的3帧，右侧为切后±0.4s的3帧" if is_wide else "红线左侧为切前2帧，右侧为切后2帧"
        kind_desc = "连续运镜/动作平台复核" if is_wide else "灰区切点"
        user_text = (
            f"视频参数：时长 {duration_sec:.2f}s，帧数 {frame_count}，FPS={fps:.3f}。\n"
            f"这是第 {bi + 1}/{len(batch_specs)} 批待复核{kind_desc}（本批 {len(batch)} 个，已直通高分硬切 {len(kept_meta)} 个）。\n"
            f"{window_desc}，请逐一判定保留或过滤（换人/换场景/真实硬切跳切才保留；连续运镜/挥笔抖动/闪白特效/浮层贴纸/彩纸飘落必须过滤）：\n"
            + "\n".join(cand_lines)
        )
        data = client.complete_json(
            system_prompt=sys_prompt,
            user_text=user_text,
            images=sheets,
            max_tokens=4096,
            temperature=0.05,
            reasoning_effort="minimal",
        )
        return batch, data

    def _timeline_audit() -> dict[str, Any]:
        timeline_sheets, _ = build_timeline_sheets(sample_video, info, max_frames=48, cols=8, target_w=180, quality=75)
        if not timeline_sheets:
            return {}
        hint_frames = sorted(kept_meta)[:80]
        kept_list = ", ".join(f"{f / fps:.1f}s" for f in hint_frames)
        tl_text = (
            f"视频时长 {duration_sec:.2f}s，已确定高分切点：{kept_list or '（暂无）'}。\n"
            "请查看全片时间轴概览图，仅补充确实遗漏的重要硬切（missed_cuts，无则 []）与 >=8s 长镜头内部语义转折（long_take_markers）。"
        )
        return client.complete_json(
            system_prompt=sys_prompt,
            user_text=tl_text,
            images=timeline_sheets,
            max_tokens=2048,
            temperature=0.05,
            reasoning_effort="minimal",
        )

    # Run candidate batches AND timeline overview pass concurrently
    batch_outputs: list[tuple[list[dict[str, Any]], dict[str, Any]]] = []
    tl_data: dict[str, Any] = {}
    total_tasks = len(batch_specs) + 1
    if max_workers <= 1 or total_tasks <= 1:
        for pair in enumerate(batch_specs):
            try:
                batch_outputs.append(_audit_batch(pair))
            except Exception as exc:
                logger.warning("Stage A 批次 %d 失败，高分兜底：%s", pair[0] + 1, exc)
                batch_outputs.append((pair[1][1], {"__fallback__": True}))
        try:
            tl_data = _timeline_audit()
        except Exception as exc:
            logger.warning("Stage A 时间轴补漏跳过：%s", exc)
    else:
        with ThreadPoolExecutor(max_workers=min(max_workers, total_tasks)) as pool:
            batch_futs = [pool.submit(_audit_batch, pair) for pair in enumerate(batch_specs)]
            tl_fut = pool.submit(_timeline_audit)
            for pair, fut in zip(enumerate(batch_specs), batch_futs):
                try:
                    batch_outputs.append(fut.result())
                except Exception as exc:
                    logger.warning("Stage A 批次 %d 失败，高分兜底：%s", pair[0] + 1, exc)
                    batch_outputs.append((pair[1][1], {"__fallback__": True}))
            try:
                tl_data = tl_fut.result()
            except Exception as exc:
                logger.warning("Stage A 时间轴补漏跳过：%s", exc)

    if batch_specs:
        for batch, data in batch_outputs:
            if data.get("__fallback__"):
                for c in batch:
                    if float(c.get("score", 0.0)) >= 45 and not c.get("is_motion_plateau"):
                        f = int(c["frame"])
                        kept_meta[f] = {"cut_type": "HARD_CUT", "confidence": 0.65, "reason": "批次调用异常，高分兜底保留"}
                continue
            valid_cand_frames = {int(c["frame"]) for c in batch}
            for item in data.get("kept_cuts") or []:
                if not isinstance(item, dict):
                    continue
                f = _clamp_frame(item.get("frame"), frame_count)
                if 0 < f < frame_count:
                    nearest = min(valid_cand_frames, key=lambda x: abs(x - f))
                    if abs(nearest - f) <= 3:
                        f = nearest
                    ct = str(item.get("cut_type") or "HARD_CUT")
                    if ct not in ("HARD_CUT", "JUMP_CUT", "LONG_TAKE", "MISSED_RECOVERED"):
                        ct = "HARD_CUT"
                    kept_meta[f] = {
                        "cut_type": ct,
                        "confidence": _safe_float(item.get("confidence"), 0.85, lo=0.0, hi=1.0),
                        "reason": str(item.get("reason") or "")[:200],
                    }
            for item in data.get("missed_cuts") or []:
                if not isinstance(item, dict):
                    continue
                raw_f = item.get("frame")
                if raw_f is None and item.get("time_sec") is not None:
                    t_sec = _safe_float(item["time_sec"], -1.0)
                    if t_sec < 0:
                        continue
                    raw_f = round(t_sec * fps)
                f = _verify_and_snap_missed_cut(_clamp_frame(raw_f, frame_count), scores, frame_count, radius=24)
                if f is not None and all(abs(f - k) > 8 for k in kept_meta):
                    kept_meta[f] = {
                        "cut_type": "MISSED_RECOVERED",
                        "confidence": _safe_float(item.get("confidence"), 0.8, lo=0.0, hi=1.0),
                        "reason": str(item.get("reason") or "补漏硬切")[:200],
                    }
            for fc in data.get("filtered_cuts") or []:
                if not isinstance(fc, dict):
                    continue
                f = _clamp_frame(fc.get("frame"), frame_count)
                rule_id = str(fc.get("rule_id") or "FP_BURST_CLUSTER")
                if rule_id not in valid_rules:
                    rule_id = "FP_BURST_CLUSTER"
                fp_log.append(FilteredCut(
                    frame=f,
                    time_sec=round(f / fps, 3),
                    score=round(float(score_map.get(f, 0.0)), 2),
                    rule_id=rule_id,
                    reason=str(fc.get("reason") or "")[:200],
                ).model_dump())
            for mk in data.get("long_take_markers") or []:
                if isinstance(mk, dict):
                    markers_raw.append(mk)
            oc = data.get("opening_cover")
            if vlm_cand is not None and isinstance(oc, dict) and oc.get("is_opening_cover") is True:
                opening_cover_end_frame = vlm_cand
                opening_cover_method = "vlm_confirmed"
                kept_meta[vlm_cand] = {
                    "cut_type": "HARD_CUT",
                    "confidence": 0.92,
                    "reason": str(oc.get("reason") or "片头静态封面硬切（L2 VLM确认）")[:200],
                }
                protected_early.add(vlm_cand)

    if progress:
        progress(66)

    for item in (tl_data or {}).get("missed_cuts") or []:
        if not isinstance(item, dict):
            continue
        raw_f = item.get("frame")
        if raw_f is None and item.get("time_sec") is not None:
            t_sec = _safe_float(item["time_sec"], -1.0)
            if t_sec < 0:
                continue
            raw_f = round(t_sec * fps)
        f = _verify_and_snap_missed_cut(_clamp_frame(raw_f, frame_count), scores, frame_count, radius=24)
        if f is not None and all(abs(f - k) > 8 for k in kept_meta):
            kept_meta[f] = {
                "cut_type": "MISSED_RECOVERED",
                "confidence": _safe_float(item.get("confidence"), 0.8, lo=0.0, hi=1.0),
                "reason": str(item.get("reason") or "时间轴补漏")[:200],
            }
    for mk in (tl_data or {}).get("long_take_markers") or []:
        if isinstance(mk, dict):
            markers_raw.append(mk)

    if progress:
        progress(71)

    if not kept_meta and len(ordered) > 8:
        logger.warning("Stage A returned no cuts despite %d candidates; keeping high-score peaks", len(ordered))
        for c in ordered:
            if float(c.get("score", 0.0)) >= 45:
                kept_meta[int(c["frame"])] = {"cut_type": "HARD_CUT", "confidence": 0.65, "reason": "模型未确认切点，高分兜底保留"}

    cuts = _dedupe_cuts(list(kept_meta.keys()), frame_count, min_gap=4, protected_early_cuts=protected_early)
    shots = _shots_from_cuts(cuts, frame_count, fps, score_map)
    for shot in shots:
        meta = kept_meta.get(shot["start_frame"])
        if meta:
            shot["cut_type"] = meta["cut_type"]
            shot["confidence"] = meta["confidence"]
        if (shot["end_frame"] - shot["start_frame"]) / fps >= 8.0:
            shot["shot_type"] = "LONG_TAKE"
        elif meta:
            shot["shot_type"] = meta["cut_type"]

    for mk in markers_raw:
        try:
            t_sec = _safe_float(mk.get("time_sec"), -1.0)
            if t_sec < 0:
                continue
            fr = _clamp_frame(round(t_sec * fps), max(0, frame_count - 1))
            ff = str(mk.get("from_func") or "SG_DEMO")
            tf = str(mk.get("to_func") or "SG_COMPARE")
            if ff not in SG_LABELS or tf not in SG_LABELS:
                continue
            desc = str(mk.get("desc") or "").strip()
            if not desc:
                continue
            marker = SemanticMarker(time_sec=round(t_sec, 2), frame=fr, from_func=ff, to_func=tf, desc=desc[:180])
            for shot in shots:
                if shot["start_frame"] <= fr < shot["end_frame"]:
                    shot["semantic_markers"].append(marker.model_dump())
                    break
        except Exception:
            continue

    raw_black = frame_hygiene.detect_edge_black_spans(sample_video, cuts, frame_count)
    classified_black = frame_hygiene.classify_black_spans_audio(source_path, info, raw_black, speech_cues=None)
    hygiene_meta = frame_hygiene.build_hygiene_meta(
        opening_cover_end_frame=opening_cover_end_frame,
        opening_cover_method=opening_cover_method,
        vlm_candidate_frame=vlm_cand,
        black_spans=classified_black,
    )

    return {
        "cuts": cuts,
        "shots": shots,
        "raw_candidate_count": len(candidates),
        "fp_filtered_log": fp_log,
        "hygiene": hygiene_meta,
    }


def _build_stage_b_prompt(spec: dict[str, Any]) -> str:
    fw_lines = []
    for cls in FW_CLASSES_V11:
        sfs = " / ".join(f"{sf['code']}({sf['name_zh']})" for sf in cls["sub_forms"])
        fw_lines.append(f"- {cls['code']} ({cls['name_zh']}): {sfs} —— {cls['role']}")
    sg_lines = [f"- {f['code']} ({f['name_zh']}): {f['desc']}" for f in spec["l2_shot_groups"]["functions"]]
    role_lines = " / ".join(f"{k}({v})" for k, v in PERSONA_ROLE_LABELS.items())
    zone_lines = " / ".join(f"{k}({v})" for k, v in SUBJECT_ZONE_LABELS.items())

    return (
        "你是三资堂/造物者全品类剪辑结构与标准替换标签编排引擎（红脉工坊 v1.1）。\n"
        "输入：Stage A 已清洗的 L1 物理镜头故事板 + 辅助口播时间戳 + 【当前 SPU 已沉淀的标准意图词典】。\n\n"
        "【L3 框架切分红线——严禁违背】\n"
        "1. L3 代表可独立跨片抽换、默认【片头/片中/片尾全位置自由拼装】的完整母模块，【严禁】按“引入-痛点-演示-收口”切碎同一个主讲人的连续内容！\n"
        "2. 触发 L3 切分的硬判据（满足其一才切）：① 主讲人/主体身份切换；② 音轨模式切换（BGM_ONLY ↔ VOICEOVER ↔ LIVE_SPEECH）；③ 独立拍摄形式切换（如一镜到底 ↔ N段式口播 ↔ 福利促销）；④ 字幕角标包装体系切换。\n"
        "3. fw_class 必须且只能选以下 6 大运营直观主形式之一（注意：明星/达人/素人不拆主框架，统一放入 persona_role）：\n"
        + "\n".join(fw_lines) + "\n"
        f"4. persona_role 必填：{role_lines}（具体人名如 徐艺洋/包文婧/吴昕/素人空姐 填 persona）。\n"
        "5. 3 个自动提示标（运营零负担）：\n"
        "   - has_festival_timing: boolean + festival_tag: string（仅当口播或画面出现具体节日/大促时效如 双十一/双十二/年终宠粉/年终大促/双旦/跨年/圣诞/618 时填 true 与节点名；常青福利/常规价填 false 与 \"\"）\n"
        "   - is_aigc: boolean（含明显 AI 生成画面/人物填 true）\n"
        "   - context_dependent: boolean（仅当该段开头明显依赖前文语境如“刚才那支…”“第二点…”时填 true；绝大多数独立完整段落填 false）\n\n"
        "【L2 镜头组 & L1 单镜：三维标准替换指纹（跨片精准互换核心）】\n"
        "1. sg_function 必须选 8 大通用功能之一：\n" + "\n".join(sg_lines) + "\n"
        f"2. subject_zone 必须选 10 大作用部位/主体之一：{zone_lines}。\n"
        "3. canonical_intent（4–8 字标准动作意图短语，用于不同成片表达效果相同的镜头100%对齐！）：\n"
        "   - 【极重要】如果下方提供了【当前 SPU 已沉淀的标准意图词典】，只要表达效果一致，【必须原字复用】词典中已有的标准词，严禁换说法造近义词！\n"
        "   - 只有表达效果在词典中完全不存在时，才新拟一个不含人物/背景/颜色等废词的 4–8 字通用效果短语（如：眼下点涂拍开、半脸遮瑕对比、喷水搓揉实测、奶油质地刮取）。\n"
        "4. visual_summary 填写简短差异描述（≤24字，只写人物/光线/场景，避免冗长防止输出超长）。\n"
        "5. replace_policy（三级防穿帮局部替换资格）：\n"
        "   - FREE：产品特写/质地/非口型局部演示/手背实测等，支持单镜或组自由互换\n"
        "   - GROUP_ONLY：同一人物的连续前后对比或连续动作组，仅允许整组互换，禁拆一半\n"
        "   - LOCKED：正面出镜对口型口播、一镜到底内部、街头采访或微剧情对白，禁止局部挖换\n"
        f"6. 诚实填写 confidence (0.0~1.0)；归属存疑时低于 {CONFIDENCE_AUTO_PASS_THRESHOLD:.2f} 并在 doubts 说明。\n\n"
        "请严格只返回如下 JSON 对象：\n"
        "{\n"
        '  "frameworks": [\n'
        "    {\n"
        '      "fw_class": "FW_RECOMMEND",\n'
        '      "fw_subform": "DEEP_REVIEW",\n'
        '      "title": "达人遮瑕深度实测",\n'
        '      "persona": "美妆达人",\n'
        '      "persona_role": "KOL",\n'
        '      "audio_mode": "LIVE_SPEECH",\n'
        '      "visual_pack": "白底居中字幕",\n'
        '      "is_aigc": false,\n'
        '      "has_festival_timing": false,\n'
        '      "festival_tag": "",\n'
        '      "context_dependent": false,\n'
        '      "boundary_reason": "达人出镜同期原声讲解",\n'
        '      "confidence": 0.90,\n'
        '      "reasons": ["全程固定机位原声口播并穿插特写"],\n'
        '      "doubts": [],\n'
        '      "groups": [\n'
        "        {\n"
        '          "sg_function": "SG_DEMO",\n'
        '          "subject_zone": "ZONE_UNDER_EYE",\n'
        '          "canonical_intent": "眼下点涂拍开",\n'
        '          "replace_policy": "FREE",\n'
        '          "title": "黑眼圈点涂遮盖",\n'
        '          "shot_indices": [1, 2],\n'
        '          "action_tags": ["指腹拍开", "精准点涂"],\n'
        '          "trimmable": "CORE",\n'
        '          "asset_pack": null,\n'
        '          "cluster_reason": "同人眼下遮瑕动作聚拢",\n'
        '          "confidence": 0.88,\n'
        '          "doubts": []\n'
        "        }\n"
        "      ]\n"
        "    }\n"
        "  ],\n"
        '  "shot_details": [\n'
        "    {\n"
        '      "index": 1,\n'
        '      "sg_function": "SG_DEMO",\n'
        '      "subject_zone": "ZONE_UNDER_EYE",\n'
        '      "canonical_intent": "眼下点涂拍开",\n'
        '      "replace_policy": "FREE",\n'
        '      "action_tags": ["精准点涂"],\n'
        '      "visual_summary": "室内自然光黑发女生点涂左眼下泪沟",\n'
        '      "vo_text": "",\n'
        '      "confidence": 0.90\n'
        "    }\n"
        "  ]\n"
        "}\n"
        "关键校验：所有 groups 的 shot_indices 按顺序合并后必须精确等于 [1, 2, ..., N]（不遗漏、不重复、不乱序）。"
    )


def _strip_face_cluster_leak(text: str) -> str:
    """Remove internal anonymous face cluster labels like Face#D / 匿名人脸 Face#L from user-facing text."""
    s = str(text or "").strip()
    if not s:
        return s
    s = re.sub(r"匿名人脸\s*\[?\s*(?:Face\s*:)?\s*Face\s*#?[A-Z]\s*\]?", "", s, flags=re.IGNORECASE)
    s = re.sub(r"\[?\s*(?:Face\s*:)?\s*Face\s*#?[A-Z]\s*\]?", "", s, flags=re.IGNORECASE)
    s = re.sub(r"（\s*）|\(\s*\)", "", s)
    s = re.sub(r"\s{2,}", " ", s).strip(" ·,，;；（）()")
    return s


def _safe_float(
    value: Any,
    default: float = 0.85,
    *,
    lo: float | None = None,
    hi: float | None = None,
) -> float:
    num: float | None = None
    if isinstance(value, (int, float)) and not isinstance(value, bool):
        num = float(value)
    elif value is not None:
        raw = str(value).strip()
        if raw:
            try:
                num = float(raw)
            except (TypeError, ValueError):
                m = re.search(r"-?\d+(?:\.\d+)?", raw)
                if m:
                    try:
                        num = float(m.group(0))
                    except ValueError:
                        num = None
    if num is None or not math.isfinite(num):
        num = default
    if lo is not None:
        num = max(lo, num)
    if hi is not None:
        num = min(hi, num)
    return num


def _normalize_stage_b_payload(
    raw: dict[str, Any],
    *,
    shots_input: list[dict[str, Any]],
    fps: float,
    frame_count: int,
    brand_name: str,
    spu_name: str,
    raw_candidate_count: int,
    fp_filtered_log: list[dict[str, Any]],
) -> V1AnalysisResult:
    """Coerce model JSON into strictly validated contiguous V1AnalysisResult."""
    n_shots = len(shots_input)
    shot_by_idx = {int(s["index"]): s for s in shots_input}

    # Build shot details map
    detail_map: dict[int, dict[str, Any]] = {}
    for sd in raw.get("shot_details") or []:
        if isinstance(sd, dict) and sd.get("index") is not None:
            try:
                idx = int(sd["index"])
                if 1 <= idx <= n_shots:
                    detail_map[idx] = sd
            except (TypeError, ValueError):
                continue

    # Parse frameworks & repair shot coverage strictly in sequential order
    raw_fws = raw.get("frameworks") or []
    if not isinstance(raw_fws, list) or not raw_fws:
        raise ValueError("模型未返回 frameworks 列表")

    shot_func_override: dict[int, str] = {}
    shot_zone_override: dict[int, str] = {}
    shot_intent_override: dict[int, str] = {}
    shot_policy_override: dict[int, str] = {}
    shot_tags_override: dict[int, list[str]] = {}
    frameworks: list[V1Framework] = []
    next_shot_cursor = 1

    for fi, rfw in enumerate(raw_fws, 1):
        if not isinstance(rfw, dict):
            continue
        legacy_fw = str(rfw.get("fw_class") or rfw.get("fw_code") or "FW_NARRATION").strip()
        fw_code, subform = normalize_fw_code(legacy_fw, str(rfw.get("fw_subform") or rfw.get("sub_form") or ""))
        fw_groups_raw = rfw.get("groups") or []
        if not isinstance(fw_groups_raw, list):
            fw_groups_raw = []

        built_groups: list[V1ShotGroup] = []
        for gi, rg in enumerate(fw_groups_raw, 1):
            if not isinstance(rg, dict):
                continue
            indices_raw = rg.get("shot_indices") or []
            parsed_indices = []
            for x in indices_raw:
                try:
                    ix = int(x)
                    if 1 <= ix <= n_shots:
                        parsed_indices.append(ix)
                except (TypeError, ValueError):
                    continue
            if parsed_indices:
                end_ix = max(parsed_indices)
            else:
                end_ix = next_shot_cursor
            if next_shot_cursor > n_shots:
                break
            end_ix = max(next_shot_cursor, min(n_shots, end_ix))
            group_indices = list(range(next_shot_cursor, end_ix + 1))
            next_shot_cursor = end_ix + 1

            sg_code = str(rg.get("sg_function") or rg.get("func_code") or "SG_PRODUCT").strip()
            if sg_code not in SG_LABELS:
                sg_code = "SG_PRODUCT"
            g_title = _strip_face_cluster_leak(str(rg.get("title") or SG_LABELS[sg_code]).strip())[:80] or SG_LABELS[sg_code]
            g_tags = clean_action_tags(rg.get("action_tags"), g_title, SG_LABELS[sg_code])
            g_zone = normalize_subject_zone(rg.get("subject_zone"), f"{g_title} {' '.join(g_tags)}")
            g_intent = normalize_canonical_intent(rg.get("canonical_intent"), g_title, sg_code)
            g_policy = normalize_replace_policy(rg.get("replace_policy"), fw_code, sg_code)
            g_slot = build_slot_key(sg_code, g_zone, g_intent)
            g_conf = _safe_float(rg.get("confidence", rfw.get("confidence")), 0.85, lo=0.0, hi=1.0)
            g_doubts = [str(d).strip()[:160] for d in (rg.get("doubts") or []) if str(d).strip()]
            g_reasons = [str(r).strip()[:160] for r in (rg.get("reasons") or []) if str(r).strip()]
            trimmable = str(rg.get("trimmable") or "CORE").upper()
            if trimmable not in ("CORE", "OPTIONAL"):
                trimmable = "CORE"

            a = int(shot_by_idx[group_indices[0]]["start_frame"])
            b = int(shot_by_idx[group_indices[-1]]["end_frame"])
            built_groups.append(V1ShotGroup(
                id=f"G{fi}.{len(built_groups) + 1}",
                sg_function=sg_code,
                subject_zone=g_zone,
                canonical_intent=g_intent,
                slot_key=g_slot,
                replace_policy=g_policy,
                title=g_title,
                start_frame=a,
                end_frame=b,
                start_sec=round(a / fps, 3),
                end_sec=round(b / fps, 3),
                action_tags=g_tags,
                trimmable=trimmable,
                asset_pack=(str(rg["asset_pack"]).strip()[:64] if rg.get("asset_pack") else None),
                cluster_reason=_strip_face_cluster_leak(str(rg.get("cluster_reason") or ""))[:280],
                shot_indices=group_indices,
                confidence=g_conf,
                reasons=g_reasons,
                doubts=g_doubts,
            ))
            for ix in group_indices:
                shot_func_override[ix] = sg_code
                shot_zone_override[ix] = g_zone
                shot_intent_override[ix] = g_intent
                shot_policy_override[ix] = g_policy
                shot_tags_override[ix] = g_tags

        if not built_groups:
            if next_shot_cursor > n_shots:
                break
            ix = next_shot_cursor
            next_shot_cursor += 1
            a = int(shot_by_idx[ix]["start_frame"])
            b = int(shot_by_idx[ix]["end_frame"])
            built_groups.append(V1ShotGroup(
                id=f"G{fi}.1",
                sg_function="SG_PRODUCT",
                subject_zone="ZONE_PRODUCT",
                canonical_intent="产品画面呈现",
                replace_policy=normalize_replace_policy(None, fw_code, "SG_PRODUCT"),
                title="画面呈现",
                start_frame=a,
                end_frame=b,
                start_sec=round(a / fps, 3),
                end_sec=round(b / fps, 3),
                action_tags=["画面呈现"],
                shot_indices=[ix],
                confidence=0.6,
                doubts=["模型未给出该段子分组，已自动归并待复核"],
            ))
            shot_func_override[ix] = "SG_PRODUCT"
            shot_zone_override[ix] = "ZONE_PRODUCT"
            shot_intent_override[ix] = "产品画面呈现"
            shot_policy_override[ix] = normalize_replace_policy(None, fw_code, "SG_PRODUCT")
            shot_tags_override[ix] = ["画面呈现"]

        audio_mode = str(rfw.get("audio_mode") or "VOICEOVER").upper()
        if audio_mode not in ("BGM_ONLY", "VOICEOVER", "LIVE_SPEECH"):
            audio_mode = "VOICEOVER"
        persona_str = str(rfw.get("persona") or "通用主体").strip()[:64]
        persona_role = normalize_persona_role(rfw.get("persona_role"), legacy_fw, persona_str)
        festival_tag = str(rfw.get("festival_tag") or "").strip()[:40]
        has_festival = bool(rfw.get("has_festival_timing", False) or festival_tag)
        context_dep = bool(rfw.get("context_dependent", rfw.get("reusability") == "CONTEXT_BOUND"))
        fw_conf = _safe_float(rfw.get("confidence"), 0.85, lo=0.0, hi=1.0)
        fw_doubts = [str(d).strip()[:180] for d in (rfw.get("doubts") or []) if str(d).strip()]
        fw_reasons = [str(r).strip()[:180] for r in (rfw.get("reasons") or []) if str(r).strip()]

        raw_sub_style = rfw.get("subtitle_style") if isinstance(rfw.get("subtitle_style"), dict) else {}
        sub_style: dict[str, Any] = {}
        if raw_sub_style:
            py = _safe_float(raw_sub_style.get("position_y_ratio"), -1.0)
            if py >= 0:
                sub_style["position_y_ratio"] = round(max(0.25, min(0.90, py)), 3)
            lvl = str(raw_sub_style.get("font_size_level") or "medium").lower()
            if lvl in ("small", "medium", "large"):
                sub_style["font_size_level"] = lvl
            for ck in ("text_color", "outline_color"):
                cv = str(raw_sub_style.get(ck) or "").strip()
                if re.fullmatch(r"#[0-9a-fA-F]{6}", cv):
                    sub_style[ck] = cv.upper()
            if "has_bg_box" in raw_sub_style:
                sub_style["has_bg_box"] = bool(raw_sub_style.get("has_bg_box"))
        has_burned_sub = bool(rfw.get("has_burned_subtitle", True))

        frameworks.append(V1Framework(
            id=f"F{len(frameworks) + 1}",
            fw_class=fw_code,
            fw_subform=subform,
            title=str(rfw.get("title") or FW_LABELS[fw_code]).strip()[:100],
            start_frame=built_groups[0].start_frame,
            end_frame=built_groups[-1].end_frame,
            start_sec=built_groups[0].start_sec,
            end_sec=built_groups[-1].end_sec,
            persona=persona_str,
            persona_role=persona_role,
            audio_mode=audio_mode,
            visual_pack=str(rfw.get("visual_pack") or "默认字幕包装").strip()[:120],
            has_burned_subtitle=has_burned_sub,
            subtitle_style=sub_style,
            is_aigc=bool(rfw.get("is_aigc", False)),
            has_festival_timing=has_festival,
            festival_tag=festival_tag,
            context_dependent=context_dep,
            boundary_reason=str(rfw.get("boundary_reason") or "")[:280],
            confidence=fw_conf,
            reasons=fw_reasons,
            doubts=fw_doubts,
            groups=built_groups,
        ))

    if next_shot_cursor <= n_shots:
        rem = list(range(next_shot_cursor, n_shots + 1))
        a = int(shot_by_idx[rem[0]]["start_frame"])
        b = int(shot_by_idx[rem[-1]]["end_frame"])
        last_fw = frameworks[-1]
        tail_func = last_fw.groups[-1].sg_function if last_fw.groups else "SG_CTA"
        tail_zone = last_fw.groups[-1].subject_zone if last_fw.groups else "ZONE_PACK_DEAL"
        tail_intent = last_fw.groups[-1].canonical_intent if last_fw.groups else SG_LABELS[tail_func]
        tail_policy = normalize_replace_policy(None, last_fw.fw_class, tail_func)
        last_fw.groups.append(V1ShotGroup(
            id=f"G{len(frameworks)}.{len(last_fw.groups) + 1}",
            sg_function=tail_func,
            subject_zone=tail_zone,
            canonical_intent=tail_intent,
            replace_policy=tail_policy,
            title=SG_LABELS[tail_func],
            start_frame=a,
            end_frame=b,
            start_sec=round(a / fps, 3),
            end_sec=round(b / fps, 3),
            action_tags=clean_action_tags(None, SG_LABELS[tail_func]),
            shot_indices=rem,
            confidence=0.65,
            doubts=["尾段镜头由系统自动补齐覆盖，建议复核"],
        ))
        last_fw.end_frame = b
        last_fw.end_sec = round(b / fps, 3)
        last_fw.needs_review = True
        for ix in rem:
            shot_func_override[ix] = tail_func
            shot_zone_override[ix] = tail_zone
            shot_intent_override[ix] = tail_intent
            shot_policy_override[ix] = tail_policy
            shot_tags_override[ix] = [SG_LABELS[tail_func]]

    v1_shots: list[V1Shot] = []
    for s in shots_input:
        ix = int(s["index"])
        sd = detail_map.get(ix, {})
        sg = str(sd.get("sg_function") or shot_func_override.get(ix) or "SG_PRODUCT").strip()
        if sg not in SG_LABELS:
            sg = shot_func_override.get(ix) or "SG_PRODUCT"
        summary = _strip_face_cluster_leak(str(sd.get("visual_summary") or "").strip())[:280]
        tags = clean_action_tags(sd.get("action_tags") or shot_tags_override.get(ix), summary, SG_LABELS[sg])
        zone = normalize_subject_zone(sd.get("subject_zone") or shot_zone_override.get(ix), f"{summary} {' '.join(tags)}")
        intent = normalize_canonical_intent(sd.get("canonical_intent") or shot_intent_override.get(ix), summary, sg)
        raw_pol = sd.get("replace_policy") or shot_policy_override.get(ix)
        policy = str(raw_pol).upper() if raw_pol and str(raw_pol).upper() in REPLACE_POLICY_LABELS else (shot_policy_override.get(ix) or "FREE")
        st = str(s.get("shot_type") or "HARD_CUT")
        if st not in ("HARD_CUT", "JUMP_CUT", "LONG_TAKE", "MISSED_RECOVERED"):
            st = "HARD_CUT"
        v1_shots.append(V1Shot(
            index=ix,
            start_frame=int(s["start_frame"]),
            end_frame=int(s["end_frame"]),
            start_sec=round(int(s["start_frame"]) / fps, 3),
            end_sec=round(int(s["end_frame"]) / fps, 3),
            shot_type=st,
            sg_function=sg,
            subject_zone=zone,
            canonical_intent=intent,
            slot_key=build_slot_key(sg, zone, intent),
            replace_policy=policy,
            action_tags=tags,
            semantic_markers=s.get("semantic_markers") or [],
            visual_summary=summary or f"{SG_LABELS[sg]} · {intent}",
            vo_text=str(sd.get("vo_text") or "").strip()[:480],
            confidence=_safe_float(sd.get("confidence", s.get("confidence")), 0.85, lo=0.0, hi=1.0),
            scene_score=float(s.get("scene_score", 0.0) or 0.0),
        ))

    return V1AnalysisResult(
        brand_name=brand_name,
        spu_name=spu_name,
        fps=fps,
        frame_count=frame_count,
        duration_sec=round(frame_count / fps, 3),
        raw_candidate_count=raw_candidate_count,
        fp_filtered_log=fp_filtered_log,
        frameworks=frameworks,
        shots=v1_shots,
    )


def _build_speaker_turns(cues: list[dict[str, Any]]) -> list[dict[str, Any]]:
    turns: list[dict[str, Any]] = []
    for cue in cues:
        spk = str(cue.get("speaker") or "unknown").strip() or "unknown"
        st = float(cue.get("start_sec", 0.0) or 0.0)
        et = float(cue.get("end_sec", st) or st)
        txt = str(cue.get("text") or "").strip()
        if not txt:
            continue
        if turns and turns[-1]["speaker"] == spk:
            turns[-1]["end"] = max(turns[-1]["end"], et)
            turns[-1]["texts"].append(txt)
        else:
            turns.append({"speaker": spk, "start": st, "end": et, "texts": [txt]})
    return turns


def _format_roster_shot_tag(
    fh: dict[str, Any] | None,
    lip_status: str | None,
    dom_spk: str,
    roster_has_voice: set[str],
    raw_voice_scores_by_speaker: dict[str, dict[str, float]] | None = None,
) -> str:
    """Format per-shot roster hit tag, marking silent or voice-mismatched face hits as visual cameos."""
    if not fh:
        return ""
    src = str(fh.get("source") or "")
    name = str(fh.get("name") or "")
    if src == "voiceprint":
        return f" [花名册声纹:{name}/{fh['persona_role']} voiceprint={fh['score']:.2f}]"
    if src == "face+speaker":
        return f" [花名册:{name}/{fh['persona_role']} face+speaker={fh['score']:.2f}]"
    voice_mismatch = (
        name in roster_has_voice
        and dom_spk != "none"
        and raw_voice_scores_by_speaker is not None
        and dom_spk in raw_voice_scores_by_speaker
        and name in raw_voice_scores_by_speaker[dom_spk]
        and float(raw_voice_scores_by_speaker[dom_spk][name]) < 0.50
    )
    silent_cameo = bool(lip_status and lip_status != "ACTIVE")
    if voice_mismatch or silent_cameo:
        return f" [画面人脸:{name}(非本段声纹/客串)]"
    return f" [花名册:{name}/{fh['persona_role']} {src}={fh['score']:.2f}]"


def _build_stage_b1_prompt(spec: dict[str, Any], n_shots: int) -> str:
    fw_lines = []
    for cls in FW_CLASSES_V11:
        sfs = " / ".join(f"{sf['code']}({sf['name_zh']})" for sf in cls["sub_forms"])
        fw_lines.append(f"- {cls['code']} ({cls['name_zh']}): {sfs} —— {cls['role']}")
    role_lines = " / ".join(f"{k}({v})" for k, v in PERSONA_ROLE_LABELS.items())
    return (
        "你是三资堂/造物者短视频 L3 框架结构精拆专家（红脉工坊 v1.2 高精版）。\n"
        "你将同时看到：① 100% 镜头全覆盖概览故事板；② 火山 AI MediaKit 声纹分离 ASR（标明每段说话人与 ⚡声纹切换）；③ 全片匿名人脸聚类 `[Face:Face#X]`（零门槛跨品类判断同一位人物）；④ 品牌人物花名册（命中时硬绑定身份）。\n\n"
        "【L3 框架划分核心规则 — 先充分推理再输出】\n"
        "1. L3 代表可独立跨片抽换的母模块。满足以下实质变化时切分新框架：\n"
        "   ① 主体人物（结合 `[Face:Face#X]` 与声纹）发生切换；② 拍摄形式切换（一镜到底 / KOL/KOC推荐 / N段式口播 / 街头采访 / 微剧情 / 福利促销）；③ 独立视觉包装切换。\n"
        "   *注意*：声纹 ID 在 `<4s` 短句、变调报幕或标题卡时可能发生波动，【严禁】仅凭短句声纹跳变机械切碎。\n"
        "2. 【最小可复用完整性（前置预告 vs 后置验证）】：`<=2` 镜且 `<=5s` 的前置过渡标题/导语/章节开场（如“请学习新的减龄手法”等预告句），绝不单独切成一个孤立框架，必须并入其服务的后一段主体开头作为钩子。反之，紧跟在有口播段落末尾的 `<=2` 镜且 `<=5s` 无声效果验证/收尾展示镜（如揉搓测试、定格效果，其后紧接着明确的新说话人/新声纹/新视觉包装），属于前一段的收尾证明，**必须保留在前一段末尾**，严禁划归到下一位主讲人开头！\n"
        "3. 【无声 BGM 主体延续归属 & 语义自洽红线】：\n"
        "   - 紧跟在主讲人段落后的纯 BGM 无口播效果展示镜（如多光线成妆/效果特写），只要视觉主体 (`Face#X`) 延续前段同人，一律并入前段作为效果收尾！只有换了新人物或纯大促卡片才独立切段。\n"
        "   - 【红线】全程无口播 (`BGM_ONLY`) 的独立段落【严禁】归为 `FW_NARRATION`（N段式口播），只能归为 `FW_ONE_TAKE`（视觉/氛围反转）或 `FW_PROMO`（促销卡片）。\n"
        "4. 【N段式口播 vs KOL/KOC推荐 — 通用「有无出镜主讲人」原则（不设机械人脸占比阈值）】：\n"
        "   - 若段落内存在 `[花名册声纹:...]` 命中（且不属于 `FW_ONE_TAKE` / `FW_DRAMA` / `FW_INTERVIEW`），直接归为 `FW_RECOMMEND`（KOL/KOC推荐）并绑定该人物。\n"
        "   - 未命中花名册声纹时，只看一个通用本质：**本段是否存在一位「对着镜头口播讲解的出镜主讲人」？**\n"
        "     • **存在出镜主讲人**（哪怕剪辑师为了提高信息密度，在讲解过程中穿插了 50%~75% 的素人实测/产品微距/手背演示等辅助配图，只要叙述主线是“这位主讲人在推荐/教学”）→ 归为 `FW_RECOMMEND`（`audio_mode=\"LIVE_SPEECH\"`；后续 B-2 会自动只锁定主讲人本人正脸口型镜头，穿插的无口型辅助画面仍开放替换）。\n"
        "     • **纯画外音旁白混剪**（段内没有任何对着镜头说话的出镜主讲人，画面全是由不同素人默默展示痛点/动作、产品微距等素材拼起来配合画外音念稿）→ 归为 `FW_NARRATION`（`audio_mode=\"VOICEOVER\"`，`persona=\"通用旁白\"`，`persona_role=\"GENERIC\"`）。\n"
        "   - 在同一位说话人（`Speaker X`）连续旁白过程中，偶尔穿插的 1~2 镜带 `[画面人脸:...(非本段声纹/客串)]` 或 `[Lip:SILENT_FACE]` 的明星/达人演示素材属于旁白混剪配图，【严禁】把连续的 `FW_NARRATION` 拆出一段孤立的 `FW_RECOMMEND`！\n"
        "   - 在多人素材混剪（段内穿插 4 位以上互不相同的匿名人物 `Face#A/#B/#C/#D...` 配合同一画外音）中，偶尔混入的 1 镜被消音的他人张嘴素材（`[Lip:ACTIVE]`）不构成整段出镜主讲人，仍应归为 `FW_NARRATION`（N段式口播），严禁仅因孤立 1 镜张嘴改判为 `FW_RECOMMEND`。\n"
        "   - 【微剧情 `FW_DRAMA` vs 推荐段 `FW_RECOMMEND`】：当段落呈现**情景演绎、角色扮演/夸张造型人设（如外星人/反串/喜剧角色）、店员与顾客问答或双人情景对话**时，即使内容在对比产品或因剪辑紧凑导致 ASR 将问答双方合并为同一个 `Speaker ID`，仍应归为 `FW_DRAMA`（微剧情）；`FW_RECOMMEND` 仅用于真实达人/明星/素人以本人身份面对镜头直接口播推荐。\n"
        "   - 【严禁】把 `Face#A`、`匿名人脸 Face#L` 等内部聚类编号写进 `title` 或 `persona`（未知名主讲人请填自然称谓，如「出镜达人」「教程主讲」）。\n"
        "5. 【严禁】把同一个主讲人的连续推荐按“痛点-演示-总结”切碎；也不要把夹在同人教学中间的 <=2 秒静默展示镜单独切出来！\n"
        "6. 【一镜到底 ≥ 8 秒独立切分门槛】：独立人物/场景的连续单镜（或 1~2 镜完整情绪反转，且与后段不同主体），只要总时长 `>= 8.0s`，必须单独切分为 `FW_ONE_TAKE`（一镜到底）框架，【严禁】并入后续多人 `FW_NARRATION` 或不同人物的 `FW_RECOMMEND`；`< 8.0s` 的短开场钩子才并入后段开头。\n"
        "7. 【人物与身份优先级】：同场原生实拍前提下，本地花名册人脸命中 > 画面角标/口播自报家门 > 文件名线索（严禁无画面/声纹证据硬套文件名）。"
        "口播台词里出现「携手明星 XX」「XX 同款」「XX 推荐」等品牌合作/背书口号**不等于**本段是明星本人出镜推荐，严禁仅凭口播提到明星姓名就把非本人画面归属为该明星。\n"
        "   - 同时参考每镜本地多帧嘴部动态状态：`[Lip:ACTIVE]`=真实张嘴说话，`[Lip:SILENT_FACE]`=露脸但仅微笑/指脸/展示/静止（绝非对口型口播！），`[Lip:NO_FACE]`=无清晰正脸。判断时仅在露脸镜头内部对比 `[Lip:ACTIVE]` 与 `[Lip:SILENT_FACE]`（忽略穿插的无脸产品微距/实操 `[Lip:NO_FACE]`）；仅当未命中花名册且露脸镜头中说话占比不足 25%（或累计说话时长极短）时优先归为 `FW_NARRATION`。\n"
        "8. 3 个自动提示标：has_festival_timing+festival_tag（仅双十一/双十二/年终宠粉/双旦等具体节日节点为 true）、is_aigc、context_dependent。\n"
        "9. 【画面硬字幕检测与样式识别（必答）】：逐段判断画面中是否烧录了【口播硬字幕】`has_burned_subtitle`（忽略底部极小的合规免责声明如「彩妆产品仅物理遮盖」「妆备字」和角落 `@品牌` 水印）；若为 true，顺带填写 `subtitle_style`（纵向位置 `position_y_ratio` 0.25–0.90、`font_size_level` small/medium/large、`text_color`/`outline_color` #RRGGBB、`has_bg_box` 布尔值）；若画面硬字幕能看出 ASR 专有名词错别字（如「三芝堂」实为「三资堂」），请在顶层 `transcript_fixes` 返回 `[{\"wrong\":\"...\",\"right\":\"...\"}]`。\n\n"
        "可选 fw_class（只能选以下 6 大类）：\n" + "\n".join(fw_lines) + "\n"
        f"可选 persona_role：{role_lines}\n"
        "请严格返回如下 JSON：\n"
        "{\n"
        '  "transcript_fixes": [],\n'
        '  "frameworks": [\n'
        "    {\n"
        '      "start_shot": 1,\n'
        '      "end_shot": 10,\n'
        '      "fw_class": "FW_RECOMMEND",\n'
        '      "fw_subform": "ENDORSE",\n'
        '      "title": "标题",\n'
        '      "persona": "毛林林",\n'
        '      "persona_role": "CELEBRITY",\n'
        '      "audio_mode": "LIVE_SPEECH",\n'
        '      "speaker_ids": ["2"],\n'
        '      "visual_pack": "字幕角标包装风格",\n'
        '      "has_burned_subtitle": true,\n'
        '      "subtitle_style": {"position_y_ratio": 0.76, "font_size_level": "medium", "text_color": "#FFFFFF", "outline_color": "#000000", "has_bg_box": false},\n'
        '      "has_festival_timing": false,\n'
        '      "festival_tag": "",\n'
        '      "is_aigc": false,\n'
        '      "context_dependent": false,\n'
        '      "boundary_reason": "明确写出声纹与画面切换依据",\n'
        '      "confidence": 0.92,\n'
        '      "reasons": ["声纹与角标一致"],\n'
        '      "doubts": []\n'
        "    }\n"
        "  ]\n"
        "}\n"
        f"关键约束：frameworks 必须从 start_shot=1 开始严格连续、不重叠、不遗漏覆盖到 end_shot={n_shots}。"
    )


def _build_stage_b2_prompt(spec: dict[str, Any]) -> str:
    sg_lines = [f"- {f['code']} ({f['name_zh']}): {f['desc']}" for f in spec["l2_shot_groups"]["functions"]]
    zone_lines = " / ".join(f"{k}({v})" for k, v in SUBJECT_ZONE_LABELS.items())
    return (
        "你是三资堂/造物者镜头组与单镜语义标签专家（红脉工坊 v1.2 高精版）。\n"
        "现在只处理【单个已确定边界的 L3 框架】，请依据 240px 高清故事板、每镜匿名人脸编号 `[Face:Face#X]` 和镜头时长，精细聚类 L2 镜头组并为每个 L1 单镜填写标准替换指纹。\n\n"
        "【纯视觉打标红线】\n"
        "- 对后期配音/无声画面，必须严格依据【画面本身拍了什么】打标，【严禁】被原片配音台词情绪带偏（例如配音吐槽「显老/苦日子」但画面是高颜值完妆微笑时，绝不能归为痛点！）。\n"
        "- 【严禁】把 `Face#A`、`FaceD` 等内部聚类编号写进 `visual_summary` / `title` / `canonical_intent` / `cluster_reason`（请改用「女生/达人/模特」等自然描述）。\n\n"
        "【爆款吸睛（SG_HOOK）四无视觉排除法】\n"
        "- 凡非口型画面同时满足：① 无产品/包装本体；② 无涂抹/刷拭/敷膜实操动作；③ 无明确瑕疵痛点特写；④ 无前后分屏或防水/防蹭实测，仅呈现高颜值完妆微笑/回眸/阳光氛围/造型特写或猎奇/生活情绪反差空镜——**不论在片头还是穿插在 N段式中段**——一律归为 `SG_HOOK`（爆款吸睛），且 `canonical_intent` 固定二选一：\n"
        "  • `颜值氛围`（高颜值完妆微笑、回眸、氛围光、造型亮相）\n"
        "  • `猎奇反差`（生活情绪、搞怪、猎奇、反差转场等非颜值吸睛空镜）\n\n"
        "【L2 镜头组聚类 3 条硬规则】\n"
        "1. 【换人/换景即断】：只允许把**同一人物**（严格参考每镜 `[Face:Face#X]`）且**同一拍摄场景/机位**的连续动作链（如同一模特的 `涂抹 → 拍开/抹匀 → 展示`，或同一双手的 `开盖 → 取用/展示刷头`）合并为一个 `groups` 项；只要相邻镜头换了不同人物（`Face#A ≠ Face#B`）或切换到不相关场景，**必须断开**成独立的单元（哪怕都在讲同一痛点或都在展示效果）。\n"
        "2. 【同人同景按完整功能/动作单元切分（跨品类主体边界）】：\n"
        "   - 「纯产品/道具/容器演示」≠「真人身体部位实操」：凡是产品外观/刷头/质地/假睫毛模/纸卡/调膜碗等非真人皮肤画面（`SG_PRODUCT / ZONE_PRODUCT / ZONE_TEXTURE`），与真人眼睫/面部/唇部/眉部/手背实操（`SG_DEMO`）属于不同拍摄主体，**严禁跨界合组**；反之，同一产品/道具的连续多景别展示（如抽出刷头 → 展示拉丝 → 假睫毛模型刷拭）可归为同组 `SG_PRODUCT / ZONE_PRODUCT`。\n"
        "   - **反惯性载体判别**：必须逐镜独立观察背景与载体材质——只要画面出现**真人皮肤、真实眼球虹膜、真实唇纹/眉骨**，一律归为真人实操 `SG_DEMO`（及对应身体部位），【严禁】因前一镜是假睫毛模型/纸卡/刷头道具而惯性误标为 `SG_PRODUCT`。\n"
        "   - **同主体「实操 → 完妆展示」合组闭环**：同一模特或同一局部微距、在同一场景机位下，紧跟在实操演示（`SG_DEMO`）之后的同人/同眼完妆展示（`SG_COMPARE`，如放下手微笑亮相、举小镜子照出同一只眼完妆效果）视为同一完整使用闭环，合并为同一个 `GROUP_ONLY` 镜头组。\n"
        "   - 同一人物同场景连续正面口播（全为 `LOCKED`）不必因为说话时顺手举起产品或轻触眼部导致 `subject_zone` 细微变化而切碎，可合并为连续口播组。\n"
        "   - 其余非口型画面在 `sg_function`、`subject_zone` 或 `canonical_intent` 切换时断开为下一组。\n"
        "3. 【替换策略规范】：\n"
        "   - `FW_NARRATION`（后期配音）内**全部开放可替换，严禁标 LOCKED**：单镜标 `FREE`，≥2 镜同人连贯动作组标 `GROUP_ONLY`。\n"
        "   - `FW_ONE_TAKE` / `FW_DRAMA` / `FW_INTERVIEW` 整段标 `LOCKED`。\n"
        "   - `FW_RECOMMEND` / `FW_PROMO` 内仅**正面张嘴对口型说话**（`[Lip:ACTIVE]`）镜头标 `LOCKED`；凡标记 `[Lip:SILENT_FACE]` 的静默露脸镜头**严禁**以「对口型口播」理由标为 `LOCKED`，也不得在 `visual_summary` 中编造「对口型」描述，应按画面功能标为 `FREE` 或 `GROUP_ONLY`。\n\n"
        "可选 sg_function：\n" + "\n".join(sg_lines) + "\n"
        f"可选 subject_zone：{zone_lines}\n"
        "canonical_intent：4–8 字通用效果短语；若下方提供了【当前 SPU 已沉淀的标准意图词典】，**仅当画面视觉语义真正一致时**才原字复用；画面明显不同时【严禁硬套】旧词典，应给出贴合画面的新短语（SG_HOOK 仅允许 `颜值氛围` 或 `猎奇反差`）。\n"
        "replace_policy：FREE（单镜自由换）/ GROUP_ONLY（≥2镜同人连贯动作组整组互换）/ LOCKED（正面口型/一镜到底/街采/微剧情锁定）。\n"
        "【视觉硬字幕漏句补全（可选，严禁幻觉）】\n"
        "- 若本框架含烧录口播硬字幕，请务必读取故事板每镜第一张图（镜头开头）与最后一张图（镜头结尾）中下部的烧录口播字幕文字（忽略顶部固定栏目标题与角落备案声明），与下方 ASR 台词逐字比对：只要首帧或尾帧的口播硬字幕短语在下方 ASR 及相邻镜头中完全缺失，就必须原字填入顶层 `missing_phrases`（格式 `[{\"shot\": 镜号, \"position\": \"head\"|\"tail\", \"text\": \"原样抄录的短语\"}]`）；无漏句返回 `[]`，严禁编造或重复已有台词。\n"
        "严格返回 JSON：\n"
        "{\n"
        '  "missing_phrases": [],\n'
        '  "groups": [{"sg_function": "SG_DEMO", "subject_zone": "ZONE_FACE", "canonical_intent": "上脸涂抹展示", "replace_policy": "GROUP_ONLY", "title": "上脸涂抹流程", "shot_indices": [1, 2], "action_tags": ["轻拍推开"], "trimmable": "CORE", "cluster_reason": "同人连贯上脸演示", "confidence": 0.90, "doubts": []}],\n'
        '  "shot_details": [{"index": 1, "sg_function": "SG_DEMO", "subject_zone": "ZONE_FACE", "canonical_intent": "上脸涂抹展示", "replace_policy": "GROUP_ONLY", "action_tags": ["上脸涂抹"], "visual_summary": "室内自然光女生演示涂抹", "vo_text": "", "confidence": 0.90}]\n'
        "}\n"
        "约束：groups 的 shot_indices 必须精确连续覆盖本框架内全部镜头编号；visual_summary ≤ 24 字且不得包含 Face#X。"
    )


def _repair_framework_spans(
    raw_fws: list[dict[str, Any]],
    n_shots: int,
    *,
    speech_by_shot: dict[int, dict[str, Any]] | None = None,
    face_clusters: dict[int, str] | None = None,
) -> list[dict[str, Any]]:
    """Guarantee strictly contiguous, non-overlapping [1..n_shots] framework spans.

    When raw_fws leaves a numbering gap between prev_fw and curr_fw (e.g. F6:41..41, F7:44..44),
    assign gap shots based on speaker/face continuity and spoken-vs-silent mode instead of blindly
    dumping spoken shots into a trailing BGM_ONLY framework.
    """
    if not raw_fws or n_shots <= 0:
        return []
    spk_map = speech_by_shot or {}
    faces = face_clusters or {}
    repaired: list[dict[str, Any]] = []
    cursor = 1
    for fw in raw_fws:
        if not isinstance(fw, dict) or cursor > n_shots:
            continue
        try:
            raw_st = int(fw.get("start_shot", cursor))
            raw_ed = int(fw.get("end_shot", raw_st))
        except (TypeError, ValueError):
            continue

        if repaired and raw_st > cursor:
            prev_fw = repaired[-1]
            p_st, p_ed = int(prev_fw["start_shot"]), int(prev_fw["end_shot"])
            prev_spks = {str(x) for x in (prev_fw.get("speaker_ids") or []) if str(x) and str(x) != "unknown"}
            for k in range(p_st, p_ed + 1):
                for s_id in (spk_map.get(k) or {}).get("speakers") or []:
                    if s_id and str(s_id) != "unknown":
                        prev_spks.add(str(s_id))
            next_spks = {str(x) for x in (fw.get("speaker_ids") or []) if str(x) and str(x) != "unknown"}
            n_st_clamped = max(1, min(n_shots, raw_st))
            n_ed_clamped = max(n_st_clamped, min(n_shots, raw_ed))
            for k in range(n_st_clamped, n_ed_clamped + 1):
                for s_id in (spk_map.get(k) or {}).get("speakers") or []:
                    if s_id and str(s_id) != "unknown":
                        next_spks.add(str(s_id))
            prev_faces = {faces[k] for k in range(p_st, p_ed + 1) if k in faces}
            next_faces = {faces[k] for k in range(n_st_clamped, n_ed_clamped + 1) if k in faces}
            next_vo_at_start = str((spk_map.get(n_st_clamped) or {}).get("vo_text") or "").strip()
            next_is_silent = (
                str(fw.get("audio_mode") or "").upper() == "BGM_ONLY"
                or (str(fw.get("fw_class") or "").upper() == "FW_ONE_TAKE" and not next_vo_at_start)
            )
            gap_end = min(n_shots, raw_st - 1)
            for k in range(cursor, gap_end + 1):
                k_sp = spk_map.get(k) or {}
                k_vo = str(k_sp.get("vo_text") or "").strip()
                k_spks = {str(x) for x in (k_sp.get("speakers") or []) if str(x) and str(x) != "unknown"}
                k_face = faces.get(k)
                belongs_to_prev = (
                    (bool(k_vo) and (next_is_silent or (bool(k_spks & prev_spks) and not bool(k_spks & next_spks))))
                    or (k_face is not None and k_face in prev_faces and k_face not in next_faces)
                )
                if belongs_to_prev:
                    prev_fw["end_shot"] = k
                    cursor = k + 1
                else:
                    break

        if cursor > n_shots:
            break
        st = cursor
        ed = max(st, min(n_shots, raw_ed))
        copy_fw = dict(fw)
        copy_fw["start_shot"] = st
        copy_fw["end_shot"] = ed
        repaired.append(copy_fw)
        cursor = ed + 1
    if not repaired:
        return [{
            "start_shot": 1,
            "end_shot": n_shots,
            "fw_class": "FW_NARRATION",
            "fw_subform": "FAST_PITCH",
            "title": "默认分段",
            "persona": "通用主体",
            "persona_role": "GENERIC",
            "audio_mode": "VOICEOVER",
            "confidence": 0.6,
        }]
    if repaired[-1]["end_shot"] < n_shots:
        repaired[-1]["end_shot"] = n_shots
    return repaired


def _merge_short_silent_gaps(
    fws: list[dict[str, Any]],
    shots_input: list[dict[str, Any]],
    speech_by_shot: dict[int, dict[str, Any]],
    *,
    max_gap_sec: float = 2.0,
) -> list[dict[str, Any]]:
    """Merge tiny <=2.0s silent/BGM pause frameworks sandwiched between the same speaker/persona."""
    if len(fws) < 3:
        return fws
    shot_map = {int(s["index"]): s for s in shots_input}
    changed = True
    cur = [dict(f) for f in fws]
    while changed and len(cur) >= 3:
        changed = False
        out: list[dict[str, Any]] = []
        i = 0
        while i < len(cur):
            if 0 < i < len(cur) - 1:
                prev_fw = out[-1]
                mid_fw = cur[i]
                next_fw = cur[i + 1]
                st_s, ed_s = int(mid_fw["start_shot"]), int(mid_fw["end_shot"])
                dur = sum(
                    float(shot_map[k]["end_sec"]) - float(shot_map[k]["start_sec"])
                    for k in range(st_s, ed_s + 1)
                    if k in shot_map
                )
                mid_vo = " ".join(
                    str((speech_by_shot.get(k) or {}).get("vo_text") or "").strip()
                    for k in range(st_s, ed_s + 1)
                ).strip()
                is_silent_gap = dur <= max_gap_sec and (not mid_vo or str(mid_fw.get("audio_mode") or "").upper() == "BGM_ONLY")
                same_fw_cls = str(prev_fw.get("fw_class") or "") == str(next_fw.get("fw_class") or "")
                p_spks = {str(x) for x in (prev_fw.get("speaker_ids") or []) if str(x) and str(x) != "unknown"}
                n_spks = {str(x) for x in (next_fw.get("speaker_ids") or []) if str(x) and str(x) != "unknown"}
                same_persona = (
                    str(prev_fw.get("persona") or "").strip() == str(next_fw.get("persona") or "").strip()
                    and str(prev_fw.get("persona") or "").strip() not in ("", "通用主体")
                )
                if is_silent_gap and same_fw_cls and (same_persona or bool(p_spks & n_spks)):
                    prev_fw["end_shot"] = int(next_fw["end_shot"])
                    prev_fw["speaker_ids"] = sorted(p_spks | n_spks)
                    reasons = list(prev_fw.get("reasons") or [])
                    reasons.append(f"已自动合并中间 {dur:.1f}s 短静默过渡镜")
                    prev_fw["reasons"] = reasons[:6]
                    i += 2
                    changed = True
                    continue
            out.append(cur[i])
            i += 1
        cur = out
    return cur


def _span_duration_sec(fw: dict[str, Any], shot_map: dict[int, dict[str, Any]]) -> float:
    st_s, ed_s = int(fw["start_shot"]), int(fw["end_shot"])
    return sum(
        max(0.0, float(shot_map[k]["end_sec"]) - float(shot_map[k]["start_sec"]))
        for k in range(st_s, ed_s + 1)
        if k in shot_map
    )


def _span_vo_text(fw: dict[str, Any], speech_by_shot: dict[int, dict[str, Any]]) -> str:
    st_s, ed_s = int(fw["start_shot"]), int(fw["end_shot"])
    return " ".join(
        str((speech_by_shot.get(k) or {}).get("vo_text") or "").strip()
        for k in range(st_s, ed_s + 1)
    ).strip()


def _merge_short_intro_bridges(
    fws: list[dict[str, Any]],
    shots_input: list[dict[str, Any]],
    face_clusters: dict[int, str],
    *,
    max_sec: float = 5.0,
) -> list[dict[str, Any]]:
    """Absorb tiny <=2-shot transition/title-card frameworks into the following main framework."""
    if len(fws) < 2:
        return fws
    shot_map = {int(s["index"]): s for s in shots_input}
    cur = [dict(f) for f in fws]
    changed = True
    while changed and len(cur) >= 2:
        changed = False
        out: list[dict[str, Any]] = []
        i = 0
        while i < len(cur):
            fw = cur[i]
            if i < len(cur) - 1:
                nxt = cur[i + 1]
                st_s, ed_s = int(fw["start_shot"]), int(fw["end_shot"])
                cnt = ed_s - st_s + 1
                dur = _span_duration_sec(fw, shot_map)
                cls = str(fw.get("fw_class") or "").upper()
                cur_faces = {face_clusters[k] for k in range(st_s, ed_s + 1) if k in face_clusters}
                nxt_ixs = list(range(int(nxt["start_shot"]), int(nxt["end_shot"]) + 1))
                nxt_faces = {face_clusters[k] for k in nxt_ixs if k in face_clusters}
                shares_face = bool(cur_faces & nxt_faces)
                is_tiny_bridge = cls != "FW_PROMO" and cnt <= 2 and dur <= max_sec and (shares_face or (cnt == 1 and dur <= 4.5))
                if is_tiny_bridge:
                    merged = dict(nxt)
                    merged["start_shot"] = st_s
                    merged["speaker_ids"] = sorted(
                        {str(x) for x in (fw.get("speaker_ids") or []) if x}
                        | {str(x) for x in (nxt.get("speaker_ids") or []) if x}
                    )
                    reasons = list(merged.get("reasons") or [])
                    reasons.append(f"已自动并入前导短标题/过渡镜（S{st_s:02d}-S{ed_s:02d}, {dur:.1f}s）")
                    merged["reasons"] = reasons[:6]
                    out.append(merged)
                    i += 2
                    changed = True
                    continue
            out.append(fw)
            i += 1
        cur = out
    return cur


def _merge_same_face_silent_outro(
    fws: list[dict[str, Any]],
    shots_input: list[dict[str, Any]],
    speech_by_shot: dict[int, dict[str, Any]],
    face_clusters: dict[int, str],
) -> list[dict[str, Any]]:
    """Merge silent BGM showcase segments back into the preceding presenter framework when faces match."""
    if len(fws) < 2 or not face_clusters:
        return fws
    shot_map = {int(s["index"]): s for s in shots_input}
    out: list[dict[str, Any]] = [dict(fws[0])]
    for raw_fw in fws[1:]:
        fw = dict(raw_fw)
        prev = out[-1]
        st_s, ed_s = int(fw["start_shot"]), int(fw["end_shot"])
        mid_vo = _span_vo_text(fw, speech_by_shot)
        is_silent = (not mid_vo) or str(fw.get("audio_mode") or "").upper() == "BGM_ONLY"
        if is_silent and str(prev.get("fw_class") or "").upper() in ("FW_RECOMMEND", "FW_ONE_TAKE"):
            cur_ixs = list(range(st_s, ed_s + 1))
            prev_ixs = list(range(int(prev["start_shot"]), int(prev["end_shot"]) + 1))
            cur_sum = persona_registry.summarize_span_faces(cur_ixs, face_clusters)
            prev_sum = persona_registry.summarize_span_faces(prev_ixs, face_clusters)
            prev_last_face = next((face_clusters[k] for k in reversed(prev_ixs) if k in face_clusters), None)
            dom_cur = cur_sum["dominant_face"]
            if dom_cur and (dom_cur == prev_sum["dominant_face"] or dom_cur == prev_last_face):
                prev["end_shot"] = ed_s
                dur = _span_duration_sec(fw, shot_map)
                reasons = list(prev.get("reasons") or [])
                reasons.append(f"已自动并入同主体无声收尾展示（{dom_cur}, S{st_s:02d}-S{ed_s:02d}, {dur:.1f}s）")
                prev["reasons"] = reasons[:6]
                continue
        out.append(fw)
    return out


def _enforce_bgm_and_face_invariants(
    fws: list[dict[str, Any]],
    shots_input: list[dict[str, Any]],
    speech_by_shot: dict[int, dict[str, Any]],
    face_clusters: dict[int, str],
) -> list[dict[str, Any]]:
    """Enforce universal cross-category invariants:
    1. Pure silent/BGM segments can NEVER be FW_NARRATION (口播).
    2. Multi-face montage segments (dominant face < 55%, >= 3 unique faces) are FW_NARRATION.
    """
    out: list[dict[str, Any]] = []
    for raw_fw in fws:
        fw = dict(raw_fw)
        st_s, ed_s = int(fw["start_shot"]), int(fw["end_shot"])
        ixs = list(range(st_s, ed_s + 1))
        vo = _span_vo_text(fw, speech_by_shot)
        audio_mode = str(fw.get("audio_mode") or "").upper()
        cls = str(fw.get("fw_class") or "").upper()
        reasons = list(fw.get("reasons") or [])

        if (not vo or audio_mode == "BGM_ONLY") and cls == "FW_NARRATION":
            fw["fw_class"] = "FW_ONE_TAKE"
            fw["fw_subform"] = "AMBIENCE_FLIP" if len(ixs) >= 2 else "HOOK_TAKE"
            fw["audio_mode"] = "BGM_ONLY"
            reasons.append("规则纠正：全程无口播禁止归为N段式口播，已转为一镜到底展示")
            fw["reasons"] = reasons[:6]
            out.append(fw)
            continue

        # No mechanical dominant-face-ratio downgrade: FW_RECOMMEND allows heavy B-roll splicing
        # around a real on-camera anchor speaker or roster voiceprint hit.
        out.append(fw)

    # Guard: a trailing/subsequent BGM_ONLY or FW_ONE_TAKE must never swallow leading spoken shots
    # that belong to the immediately preceding spoken framework (same speaker or face).
    for i in range(1, len(out)):
        prev_fw = out[i - 1]
        fw = out[i]
        prev_cls = str(prev_fw.get("fw_class") or "").upper()
        cls = str(fw.get("fw_class") or "").upper()
        amode = str(fw.get("audio_mode") or "").upper()
        st_s, ed_s = int(fw["start_shot"]), int(fw["end_shot"])
        if prev_cls not in ("FW_PROMO", "FW_RECOMMEND", "FW_NARRATION"):
            continue
        if not (cls == "FW_ONE_TAKE" or amode == "BGM_ONLY") or ed_s <= st_s:
            continue
        p_st, p_ed = int(prev_fw["start_shot"]), int(prev_fw["end_shot"])
        prev_spks = {str(x) for x in (prev_fw.get("speaker_ids") or []) if str(x) and str(x) != "unknown"}
        for k in range(p_st, p_ed + 1):
            for s_id in (speech_by_shot.get(k) or {}).get("speakers") or []:
                if s_id and str(s_id) != "unknown":
                    prev_spks.add(str(s_id))
        prev_faces = {face_clusters[k] for k in range(p_st, p_ed + 1) if k in face_clusters}

        while st_s < ed_s:
            k_sp = speech_by_shot.get(st_s) or {}
            k_vo = str(k_sp.get("vo_text") or "").strip()
            k_chars = len(re.sub(r"\W+", "", k_vo))
            k_spks = {str(x) for x in (k_sp.get("speakers") or []) if str(x) and str(x) != "unknown"}
            k_face = face_clusters.get(st_s)
            shares_prev = bool(k_spks & prev_spks) or (k_face is not None and k_face in prev_faces)
            rem_has_silent = any(
                not str((speech_by_shot.get(m) or {}).get("vo_text") or "").strip()
                for m in range(st_s + 1, ed_s + 1)
            )
            if k_chars >= 4 and shares_prev and rem_has_silent:
                prev_fw["end_shot"] = st_s
                if k_spks:
                    prev_spks.update(k_spks)
                if k_face is not None:
                    prev_faces.add(k_face)
                st_s += 1
                fw["start_shot"] = st_s
            else:
                break
    return out


def _split_opening_or_ending_one_take(
    fws: list[dict[str, Any]],
    shots_input: list[dict[str, Any]],
    speech_by_shot: dict[int, dict[str, Any]],
    face_clusters: dict[int, str],
    *,
    min_sec: float = 8.0,
) -> list[dict[str, Any]]:
    """Split distinct leading/trailing single shots >= min_sec (default 8.0s) out as FW_ONE_TAKE.

    - FW_NARRATION: checks both leading and trailing standalone long shots.
    - FW_RECOMMEND: checks trailing standalone long shot only, requiring a distinct face
      AND predominantly BGM/silent audio (allowing <=1.5s / <=15% / <=8-char L-Cut tail bleed).
    """
    shot_map = {int(s["index"]): s for s in shots_input}
    out: list[dict[str, Any]] = []
    for raw_fw in fws:
        fw = dict(raw_fw)
        cls = str(fw.get("fw_class") or "").upper()
        st_s, ed_s = int(fw["start_shot"]), int(fw["end_shot"])
        if cls not in ("FW_NARRATION", "FW_RECOMMEND") or ed_s - st_s < 1:
            out.append(fw)
            continue

        leading_ot: dict[str, Any] | None = None
        trailing_ot: dict[str, Any] | None = None

        # Leading shot check (FW_NARRATION only)
        if cls == "FW_NARRATION" and ed_s - st_s >= 1 and st_s in shot_map:
            first_dur = max(0.0, float(shot_map[st_s]["end_sec"]) - float(shot_map[st_s]["start_sec"]))
            if first_dur >= min_sec:
                f_first = face_clusters.get(st_s)
                rest_faces = {face_clusters[k] for k in range(st_s + 1, ed_s + 1) if k in face_clusters}
                distinct = (
                    (f_first is not None and f_first not in rest_faces)
                    or (first_dur >= 10.0 and not rest_faces)
                    or (f_first is None and bool(rest_faces))
                )
                if distinct:
                    vo = str((speech_by_shot.get(st_s) or {}).get("vo_text") or "").strip()
                    spks = list((speech_by_shot.get(st_s) or {}).get("speakers") or [])
                    leading_ot = {
                        "start_shot": st_s,
                        "end_shot": st_s,
                        "fw_class": "FW_ONE_TAKE",
                        "fw_subform": "HOOK_TAKE",
                        "title": "单镜开场一镜到底",
                        "persona": str(fw.get("persona") or "通用主体") if str(fw.get("persona") or "") != "通用旁白" else "通用主体",
                        "persona_role": "GENERIC" if str(fw.get("persona_role") or "") in ("", "GENERIC") else fw.get("persona_role"),
                        "audio_mode": "LIVE_SPEECH" if vo else "BGM_ONLY",
                        "speaker_ids": spks,
                        "visual_pack": fw.get("visual_pack") or "",
                        "has_festival_timing": bool(fw.get("has_festival_timing")),
                        "festival_tag": str(fw.get("festival_tag") or ""),
                        "is_aigc": bool(fw.get("is_aigc")),
                        "context_dependent": False,
                        "boundary_reason": f"规则切分：开场独立长镜 S{st_s:02d}（{first_dur:.1f}s ≥ {min_sec:.0f}s）拆为「一镜到底」",
                        "confidence": max(0.85, _safe_float(fw.get("confidence"), 0.85, lo=0.0, hi=1.0)),
                        "reasons": [f"规则切分：开场独立长镜 ≥{min_sec:.0f}s 拆为「一镜到底」（{first_dur:.1f}s）"],
                        "doubts": [],
                    }
                    st_s += 1
                    fw["start_shot"] = st_s

        # Trailing shot check (FW_NARRATION and FW_RECOMMEND)
        if ed_s - st_s >= 1 and ed_s in shot_map:
            s_end = shot_map[ed_s]
            end_st_sec = float(s_end["start_sec"])
            end_ed_sec = float(s_end["end_sec"])
            last_dur = max(0.0, end_ed_sec - end_st_sec)
            if last_dur >= min_sec:
                f_last = face_clusters.get(ed_s)
                prev_faces = {face_clusters[k] for k in range(st_s, ed_s) if k in face_clusters}
                sp_entry = speech_by_shot.get(ed_s) or {}
                vo = str(sp_entry.get("vo_text") or "").strip()
                vo_chars = len(re.sub(r"\W+", "", vo))
                cues_in_shot = sp_entry.get("cues") or []
                speech_dur = sum(
                    max(0.0, min(end_ed_sec, float(c.get("end_sec") or 0.0)) - max(end_st_sec, float(c.get("start_sec") or 0.0)))
                    for c in cues_in_shot
                )
                predominantly_silent = (vo_chars == 0) or (
                    speech_dur <= 1.5 and (speech_dur / max(0.1, last_dur)) <= 0.15 and vo_chars <= 8
                )
                if cls == "FW_RECOMMEND":
                    distinct = (f_last is None or f_last not in prev_faces) and predominantly_silent
                    ot_audio = "BGM_ONLY"
                    ot_persona = "通用主体"
                    ot_role = "GENERIC"
                    ot_spks: list[str] = []
                else:
                    distinct = (f_last is not None and f_last not in prev_faces) or (
                        not vo and (f_last is None or f_last not in prev_faces)
                    )
                    ot_audio = "LIVE_SPEECH" if vo else "BGM_ONLY"
                    ot_persona = str(fw.get("persona") or "通用主体") if str(fw.get("persona") or "") != "通用旁白" else "通用主体"
                    ot_role = "GENERIC" if str(fw.get("persona_role") or "") in ("", "GENERIC") else fw.get("persona_role")
                    ot_spks = list(sp_entry.get("speakers") or [])
                if distinct:
                    trailing_ot = {
                        "start_shot": ed_s,
                        "end_shot": ed_s,
                        "fw_class": "FW_ONE_TAKE",
                        "fw_subform": "HOOK_TAKE",
                        "title": "单镜收尾一镜到底",
                        "persona": ot_persona,
                        "persona_role": ot_role,
                        "audio_mode": ot_audio,
                        "speaker_ids": ot_spks,
                        "visual_pack": fw.get("visual_pack") or "",
                        "has_festival_timing": bool(fw.get("has_festival_timing")),
                        "festival_tag": str(fw.get("festival_tag") or ""),
                        "is_aigc": bool(fw.get("is_aigc")),
                        "context_dependent": False,
                        "boundary_reason": f"规则切分：收尾独立长镜 S{ed_s:02d}（{last_dur:.1f}s ≥ {min_sec:.0f}s）拆为「一镜到底」",
                        "confidence": max(0.85, _safe_float(fw.get("confidence"), 0.85, lo=0.0, hi=1.0)),
                        "reasons": [f"规则切分：收尾独立长镜 ≥{min_sec:.0f}s 拆为「一镜到底」（{last_dur:.1f}s）"],
                        "doubts": [],
                    }
                    ed_s -= 1
                    fw["end_shot"] = ed_s

        if leading_ot is not None:
            out.append(leading_ot)
        out.append(fw)
        if trailing_ot is not None:
            out.append(trailing_ot)
    return out


def _pick_mode(values: list[str], default: str = "") -> str:
    cleaned = [v.strip() for v in values if isinstance(v, str) and v.strip()]
    if not cleaned:
        return default
    counts: dict[str, int] = {}
    for v in cleaned:
        counts[v] = counts.get(v, 0) + 1
    return max(counts.items(), key=lambda kv: kv[1])[0]


_LIPSYNC_HALLUCINATION_RE = re.compile(r"(正面)?指脸对口型分享|对口型口播|对口型说话|对口型分享|对口型")


def _clean_hallucinated_lipsync_text(text: str) -> str:
    if not text or "对口型" not in text:
        return text
    cleaned = _LIPSYNC_HALLUCINATION_RE.sub("微笑展示", text)
    return cleaned.strip()


def _span_lip_stats(
    start_shot: int,
    end_shot: int,
    shots_input: list[dict[str, Any]] | None,
    lip_motion_by_shot: dict[int, dict[str, Any]] | None,
    *,
    face_clusters: dict[int, str] | None = None,
) -> dict[str, float] | None:
    """Return cumulative lip-motion durations, ratios, and face-diversity stats across `[start_shot, end_shot]`."""
    if not lip_motion_by_shot or not shots_input:
        return None
    total = 0.0
    active = 0.0
    silent = 0.0
    active_shot_count = 0
    distinct_fcs: set[str] = set()
    for s in shots_input:
        ix = int(s["index"])
        if not (int(start_shot) <= ix <= int(end_shot)):
            continue
        dur = max(0.0, float(s.get("end_sec", 0.0) or 0.0) - float(s.get("start_sec", 0.0) or 0.0))
        total += dur
        st = (lip_motion_by_shot.get(ix) or {}).get("status")
        if st == "ACTIVE":
            active += dur
            active_shot_count += 1
        elif st == "SILENT_FACE":
            silent += dur
        if face_clusters:
            fc = str(face_clusters.get(ix) or "").strip()
            if fc:
                distinct_fcs.add(fc)
    if total <= 0.0:
        return None
    face = active + silent
    return {
        "total_sec": total,
        "face_sec": face,
        "active_sec": active,
        "active_face_ratio": (active / face) if face > 0.0 else 0.0,
        "active_total_ratio": active / total,
        "active_shot_count": active_shot_count,
        "distinct_face_clusters": len(distinct_fcs),
    }


def _passes_non_roster_lip_gate(stats: dict[str, float] | None) -> tuple[bool, str]:
    """Universal non-roster lip-motion gate: reject isolated talking clips in multi-person montages
    and require both face-shot ratio and minimum speaking duration."""
    if stats is None:
        return True, ""
    distinct_fcs = int(stats.get("distinct_face_clusters", 0) or 0)
    active_shots = int(stats.get("active_shot_count", 0) or 0)
    if distinct_fcs >= 4 and active_shots <= 1:
        return (
            False,
            f"唇动门禁：非花名册段含 {distinct_fcs} 位不同人物且仅孤立 {active_shots} 镜张嘴（疑似多人混剪夹杂消音素材），已归为N段式口播",
        )
    min_active_sec = min(2.5, 0.15 * stats["total_sec"])
    if stats["face_sec"] > 0.0 and stats["active_face_ratio"] >= 0.25 and stats["active_sec"] >= min_active_sec:
        return True, ""
    return (
        False,
        f"唇动门禁：非花名册段露脸说话占比 {stats['active_face_ratio']:.0%}（活跃 {stats['active_sec']:.1f}s / 露脸 {stats['face_sec']:.1f}s），已归为N段式口播",
    )


def _span_active_lip_ratio(
    start_shot: int,
    end_shot: int,
    shots_input: list[dict[str, Any]] | None,
    lip_motion_by_shot: dict[int, dict[str, Any]] | None,
) -> float | None:
    """Return cumulative ACTIVE lip-motion duration ratio in `[start_shot, end_shot]`, or None if unavailable."""
    stats = _span_lip_stats(start_shot, end_shot, shots_input, lip_motion_by_shot)
    return stats["active_total_ratio"] if stats is not None else None


def _enforce_l2_group_boundaries(
    groups: list[dict[str, Any]],
    shots_input: list[dict[str, Any]],
    face_clusters: dict[int, str],
    shot_details_by_ix: dict[int, dict[str, Any]],
    *,
    long_shot_sec: float = 8.0,
    fw_class: str = "",
    audio_mode: str = "",
    lip_motion_by_shot: dict[int, dict[str, Any]] | None = None,
) -> list[dict[str, Any]]:
    """Enforce deterministic L2 grouping & replace_policy guardrails:
    1. Hard face-change split: Face#A -> (optional None inserts) -> Face#B MUST split at Face#B.
    2. Isolated long-shot split: >=8s shot glued to an adjacent shot with different/missing face
       AND different subject_zone/sg_function MUST split.
    3. Single-shot policy normalization: 1-shot GROUP_ONLY -> FREE.
    4. LOCKED policy guardrails:
       - FW_NARRATION / VOICEOVER / BGM_ONLY: NEVER LOCKED (1-shot -> FREE, >=2 -> GROUP_ONLY).
       - FW_ONE_TAKE / FW_DRAMA / FW_INTERVIEW: ALWAYS LOCKED.
       - SILENT_FACE (lip_motion): NEVER LOCKED for lip-sync outside protected classes; clean hallucinated "对口型".
    """
    shot_map = {int(s["index"]): s for s in shots_input}
    out: list[dict[str, Any]] = []
    fw_cls = str(fw_class or "").upper()
    amode = str(audio_mode or "").upper()
    force_unlocked = fw_cls == "FW_NARRATION" or amode in ("VOICEOVER", "BGM_ONLY")
    force_locked = fw_cls in ("FW_ONE_TAKE", "FW_DRAMA", "FW_INTERVIEW")
    lip_map = lip_motion_by_shot or {}

    # Always sanitize hallucinated "对口型" descriptions on SILENT_FACE shots
    if lip_map:
        for si, sd in shot_details_by_ix.items():
            if (lip_map.get(int(si)) or {}).get("status") == "SILENT_FACE":
                vs = str(sd.get("visual_summary") or "")
                if "对口型" in vs:
                    sd["visual_summary"] = _clean_hallucinated_lipsync_text(vs)

    for g in groups:
        if not isinstance(g, dict):
            continue
        ixs = sorted({int(x) for x in (g.get("shot_indices") or []) if int(x) in shot_map})
        if not ixs:
            continue

        chunks: list[list[int]] = []
        cur: list[int] = [ixs[0]]
        last_face: str | None = face_clusters.get(ixs[0])

        for ix in ixs[1:]:
            prev_ix = cur[-1]
            cur_face = face_clusters.get(ix)
            prev_dur = max(0.0, float(shot_map[prev_ix]["end_sec"]) - float(shot_map[prev_ix]["start_sec"]))
            cur_dur = max(0.0, float(shot_map[ix]["end_sec"]) - float(shot_map[ix]["start_sec"]))
            prev_sd = shot_details_by_ix.get(prev_ix) or {}
            cur_sd = shot_details_by_ix.get(ix) or {}
            prev_face_direct = face_clusters.get(prev_ix)

            face_changed = cur_face is not None and last_face is not None and cur_face != last_face
            prev_sg = str(prev_sd.get("sg_function") or "").upper()
            cur_sg = str(cur_sd.get("sg_function") or "").upper()
            diff_func_or_zone = (
                bool(prev_sd.get("subject_zone")) and bool(cur_sd.get("subject_zone"))
                and str(prev_sd.get("subject_zone")) != str(cur_sd.get("subject_zone"))
            ) or (
                bool(prev_sg) and bool(cur_sg) and prev_sg != cur_sg
            )
            product_demo_boundary = {prev_sg, cur_sg} == {"SG_PRODUCT", "SG_DEMO"}
            cur_score = float(shot_map[ix].get("scene_score") or 0.0)
            face_to_macro_cut = (
                (cur_face != prev_face_direct)
                and (cur_face is None or prev_face_direct is None)
                and cur_score >= 45.0
            )
            face_mismatch_or_one_missing = (
                (cur_face != prev_face_direct)
                or (cur_face is None and prev_face_direct is None and diff_func_or_zone)
            )
            isolated_long = (
                (prev_dur >= long_shot_sec or cur_dur >= long_shot_sec)
                and face_mismatch_or_one_missing
            )

            if face_changed or product_demo_boundary or face_to_macro_cut or isolated_long:
                chunks.append(cur)
                cur = [ix]
                last_face = cur_face
            else:
                cur.append(ix)
                if cur_face is not None:
                    last_face = cur_face
        chunks.append(cur)

        was_split = len(chunks) > 1
        for sub_ixs in chunks:
            ng = dict(g)
            ng["shot_indices"] = sub_ixs
            if was_split:
                sds = [shot_details_by_ix.get(i) or {} for i in sub_ixs]
                sg = _pick_mode([str(s.get("sg_function") or "") for s in sds], str(g.get("sg_function") or ""))
                zone = _pick_mode([str(s.get("subject_zone") or "") for s in sds], str(g.get("subject_zone") or ""))
                intent = _pick_mode([str(s.get("canonical_intent") or "") for s in sds], str(g.get("canonical_intent") or ""))
                tags: list[str] = []
                for s in sds:
                    for t in s.get("action_tags") or []:
                        ts = str(t).strip()
                        if ts and ts not in tags:
                            tags.append(ts)
                if sg:
                    ng["sg_function"] = sg
                if zone:
                    ng["subject_zone"] = zone
                if intent:
                    ng["canonical_intent"] = intent
                    ng["title"] = intent
                if tags:
                    ng["action_tags"] = tags[:6]
                ng["cluster_reason"] = f"规则拆组（换人/长镜隔离）：保留同人连续片段"
            if force_locked:
                ng["replace_policy"] = "LOCKED"
                for si in sub_ixs:
                    sd = shot_details_by_ix.get(si)
                    if sd is not None:
                        sd["replace_policy"] = "LOCKED"
            elif force_unlocked:
                target_pol = "FREE" if len(sub_ixs) == 1 else "GROUP_ONLY"
                if str(ng.get("replace_policy") or "").upper() == "LOCKED" or (len(sub_ixs) == 1 and str(ng.get("replace_policy") or "").upper() == "GROUP_ONLY"):
                    ng["replace_policy"] = target_pol
                for si in sub_ixs:
                    sd = shot_details_by_ix.get(si)
                    if sd is not None and (str(sd.get("replace_policy") or "").upper() == "LOCKED" or (len(sub_ixs) == 1 and str(sd.get("replace_policy") or "").upper() == "GROUP_ONLY")):
                        sd["replace_policy"] = target_pol
            elif not force_locked and lip_map and all((lip_map.get(si) or {}).get("status") == "SILENT_FACE" for si in sub_ixs):
                target_pol = "FREE" if len(sub_ixs) == 1 else "GROUP_ONLY"
                if str(ng.get("replace_policy") or "").upper() == "LOCKED":
                    ng["replace_policy"] = target_pol
                for si in sub_ixs:
                    sd = shot_details_by_ix.get(si)
                    if sd is not None and str(sd.get("replace_policy") or "").upper() == "LOCKED":
                        sd["replace_policy"] = target_pol
            elif not force_locked and lip_map and str(ng.get("replace_policy") or "").upper() == "LOCKED":
                for si in sub_ixs:
                    if (lip_map.get(si) or {}).get("status") == "SILENT_FACE":
                        sd = shot_details_by_ix.get(si)
                        if sd is not None:
                            sd["replace_policy"] = "FREE"
            elif len(sub_ixs) == 1 and str(ng.get("replace_policy") or "").upper() == "GROUP_ONLY":
                ng["replace_policy"] = "FREE"
                sd = shot_details_by_ix.get(sub_ixs[0])
                if sd is not None and str(sd.get("replace_policy") or "").upper() == "GROUP_ONLY":
                    sd["replace_policy"] = "FREE"
            out.append(ng)

    # Merge adjacent same-face LOCKED speech groups in FW_RECOMMEND / FW_PROMO
    if fw_cls in ("FW_RECOMMEND", "FW_PROMO") and len(out) >= 2:
        merged_out: list[dict[str, Any]] = [out[0]]
        for ng in out[1:]:
            prev_g = merged_out[-1]
            prev_ixs = prev_g.get("shot_indices") or []
            cur_ixs = ng.get("shot_indices") or []
            prev_pol = str(prev_g.get("replace_policy") or "").upper()
            cur_pol = str(ng.get("replace_policy") or "").upper()
            contiguous = bool(prev_ixs) and bool(cur_ixs) and (prev_ixs[-1] + 1 == cur_ixs[0])
            last_face_prev = next((face_clusters[i] for i in reversed(prev_ixs) if i in face_clusters), None)
            first_face_cur = next((face_clusters[i] for i in cur_ixs if i in face_clusters), None)
            same_face = last_face_prev is not None and last_face_prev == first_face_cur
            if prev_pol == "LOCKED" and cur_pol == "LOCKED" and contiguous and same_face:
                combined_ixs = [*prev_ixs, *cur_ixs]
                prev_g["shot_indices"] = combined_ixs
                tags: list[str] = list(prev_g.get("action_tags") or [])
                for t in ng.get("action_tags") or []:
                    ts = str(t).strip()
                    if ts and ts not in tags:
                        tags.append(ts)
                if tags:
                    prev_g["action_tags"] = tags[:6]
                prev_g["cluster_reason"] = "同一人物连续正面口播（LOCKED）合并"
            else:
                merged_out.append(ng)
        out = merged_out

    # Merge contiguous same-subject SG_DEMO -> SG_COMPARE into a single GROUP_ONLY closure
    if not force_locked and len(out) >= 2:
        demo_merged: list[dict[str, Any]] = [out[0]]
        for ng in out[1:]:
            prev_g = demo_merged[-1]
            prev_ixs = prev_g.get("shot_indices") or []
            cur_ixs = ng.get("shot_indices") or []
            prev_sg = str(prev_g.get("sg_function") or "").upper()
            cur_sg = str(ng.get("sg_function") or "").upper()
            prev_pol = str(prev_g.get("replace_policy") or "").upper()
            cur_pol = str(ng.get("replace_policy") or "").upper()
            contiguous = bool(prev_ixs) and bool(cur_ixs) and (prev_ixs[-1] + 1 == cur_ixs[0])
            last_face_prev = next((face_clusters[i] for i in reversed(prev_ixs) if i in face_clusters), None)
            first_face_cur = next((face_clusters[i] for i in cur_ixs if i in face_clusters), None)
            prev_zone = str(prev_g.get("subject_zone") or "").upper()
            cur_zone = str(ng.get("subject_zone") or "").upper()
            cut_score = float(shot_map[cur_ixs[0]].get("scene_score") or 0.0) if cur_ixs else 999.0
            same_face_closure = last_face_prev is not None and last_face_prev == first_face_cur
            same_macro_closure = (
                last_face_prev is None
                and first_face_cur is None
                and bool(prev_zone)
                and prev_zone == cur_zone
                and cut_score < 65.0
            )
            if (
                prev_sg == "SG_DEMO"
                and cur_sg == "SG_COMPARE"
                and prev_pol != "LOCKED"
                and cur_pol != "LOCKED"
                and contiguous
                and (same_face_closure or same_macro_closure)
            ):
                combined_ixs = [*prev_ixs, *cur_ixs]
                prev_g["shot_indices"] = combined_ixs
                prev_g["replace_policy"] = "GROUP_ONLY"
                for si in combined_ixs:
                    sd = shot_details_by_ix.get(si)
                    if sd is not None and str(sd.get("replace_policy") or "").upper() != "LOCKED":
                        sd["replace_policy"] = "GROUP_ONLY"
                tags = list(prev_g.get("action_tags") or [])
                for t in ng.get("action_tags") or []:
                    ts = str(t).strip()
                    if ts and ts not in tags:
                        tags.append(ts)
                if tags:
                    prev_g["action_tags"] = tags[:6]
                prev_g["cluster_reason"] = "同人/同部位实操衔接完妆展示闭环合并"
            else:
                demo_merged.append(ng)
        out = demo_merged

    return out


def _apply_roster_authority(
    fws: list[dict[str, Any]],
    brand_roster: list[Any],
    face_hits: dict[int, dict[str, Any]],
    *,
    speaker_voice_hits: dict[str, dict[str, Any]] | None = None,
    speech_by_shot: dict[int, dict[str, Any]] | None = None,
    shot_embeddings: dict[int, list[float]] | None = None,
    raw_voice_scores_by_speaker: dict[str, dict[str, float]] | None = None,
    shots_input: list[dict[str, Any]] | None = None,
    lip_motion_by_shot: dict[int, dict[str, Any]] | None = None,
    face_clusters: dict[int, str] | None = None,
) -> list[dict[str, Any]]:
    """Enforce brand persona roster voiceprint priority, bidirectional falsification, & lip-motion L3 gate."""
    protected_classes = {"FW_ONE_TAKE", "FW_DRAMA", "FW_INTERVIEW", "FW_PROMO"}
    voice_hits = speaker_voice_hits or {}
    spk_map = speech_by_shot or {}
    raw_v_by_spk = raw_voice_scores_by_speaker or {}
    out: list[dict[str, Any]] = []
    for fw in fws:
        item = dict(fw)
        # Always sanitize leaked internal Face#X labels from user-facing title and persona
        cleaned_title = _strip_face_cluster_leak(str(item.get("title") or ""))
        if cleaned_title:
            item["title"] = cleaned_title
        cleaned_persona = _strip_face_cluster_leak(str(item.get("persona") or ""))
        if cleaned_persona:
            item["persona"] = cleaned_persona
        elif "Face" in str(item.get("persona") or ""):
            item["persona"] = "出镜达人" if str(item.get("fw_class") or "").upper() == "FW_RECOMMEND" else "通用主体"

        st_s, ed_s = int(item["start_shot"]), int(item["end_shot"])
        reasons = list(item.get("reasons") or [])
        fw_cls = str(item.get("fw_class") or "").upper()
        n_fw_shots = max(1, ed_s - st_s + 1)

        if not brand_roster:
            # Non-roster lip-motion L3 gate
            lip_stats = _span_lip_stats(st_s, ed_s, shots_input, lip_motion_by_shot, face_clusters=face_clusters)
            lip_ok, lip_reason = _passes_non_roster_lip_gate(lip_stats)
            if fw_cls == "FW_RECOMMEND" and not lip_ok:
                item["fw_class"] = "FW_NARRATION"
                item["fw_subform"] = "LISTICLE"
                item["audio_mode"] = "VOICEOVER"
                item["persona"] = "通用旁白"
                item["persona_role"] = "GENERIC"
                reasons.append(lip_reason)
                item["reasons"] = reasons[:6]
            out.append(item)
            continue

        # Street interviews feature multiple rotating passersby — never overwrite persona with a roster celebrity.
        if fw_cls == "FW_INTERVIEW":
            item["reasons"] = reasons[:6]
            out.append(item)
            continue

        # Tier 1: Direct voiceprint hit on the framework's dominant speaker (>= 50% of spoken shots)
        matched_voice: dict[str, Any] | None = None
        if voice_hits and spk_map:
            spk_counts: dict[str, int] = {}
            total_spoken = 0
            for ix in range(st_s, ed_s + 1):
                spks = (spk_map.get(ix) or {}).get("speakers") or []
                if spks:
                    s0 = str(spks[0])
                    if s0 and s0 != "unknown":
                        spk_counts[s0] = spk_counts.get(s0, 0) + 1
                        total_spoken += 1
            if total_spoken > 0:
                dom_spk, dom_cnt = max(spk_counts.items(), key=lambda kv: kv[1])
                if dom_spk in voice_hits and (dom_cnt / total_spoken) >= 0.50:
                    matched_voice = voice_hits[dom_spk]

        if matched_voice is not None:
            v_name = str(matched_voice["name"])
            v_role = str(matched_voice["persona_role"])
            v_score = float(matched_voice["score"])
            role_zh = PERSONA_ROLE_LABELS.get(v_role, v_role)
            item["persona"] = v_name
            item["persona_role"] = v_role
            item["confidence"] = max(_safe_float(item.get("confidence"), 0.85, lo=0.0, hi=1.0), 0.94)
            if fw_cls not in protected_classes:
                item["fw_class"] = "FW_RECOMMEND"
                item["fw_subform"] = normalize_subform("FW_RECOMMEND", str(item.get("fw_subform") or "ENDORSE"))
                item["audio_mode"] = "LIVE_SPEECH"
                reasons.append(f"花名册声纹命中：{v_name}({role_zh}, 相似度 {v_score:.2f})，自动归为KOL/KOC推荐")
            else:
                reasons.append(f"花名册声纹锁定：{v_name}({role_zh}, 相似度 {v_score:.2f})")
            if matched_voice.get("status") == "expired":
                doubts = list(item.get("doubts") or [])
                doubts.append(f"人物「{v_name}」在花名册中标记为授权已到期")
                item["doubts"] = doubts[:6]
            item["reasons"] = reasons[:6]
            out.append(item)
            continue

        # Tier 2: Existing face/cluster/speaker authority (never turn pure FW_NARRATION montage into KOL by 1-2 spliced faces)
        if fw_cls == "FW_NARRATION":
            item["reasons"] = reasons[:6]
            out.append(item)
            continue

        roster_hit_locked = False
        roster_has_voice = {
            str(p.name) for p in (brand_roster or []) if getattr(p, "voice_embeddings", None)
        }
        votes: dict[str, tuple[int, float, dict[str, Any]]] = {}
        for ix in range(st_s, ed_s + 1):
            h = face_hits.get(ix)
            if not h:
                continue
            cnt, best_sc, _ = votes.get(h["name"], (0, 0.0, h))
            votes[h["name"]] = (cnt + 1, max(best_sc, float(h["score"])), h)
        if votes:
            best_name, (cnt, best_sc, h) = max(votes.items(), key=lambda kv: (kv[1][0], kv[1][1]))
            enough_presence = (cnt >= 2 or (cnt / n_fw_shots) >= 0.30 or (n_fw_shots <= 3 and cnt >= 1))
            voice_vetoed = False
            if h["source"] != "voiceprint" and best_name in roster_has_voice and raw_v_by_spk and spk_map:
                spk_scores: list[float] = []
                for ix in range(st_s, ed_s + 1):
                    for spk in (spk_map.get(ix) or {}).get("speakers") or []:
                        sc_map = raw_v_by_spk.get(str(spk)) or {}
                        if best_name in sc_map:
                            spk_scores.append(float(sc_map[best_name]))
                if spk_scores and max(spk_scores) < 0.50:
                    voice_vetoed = True
            if enough_presence and not voice_vetoed and (h["source"] in ("face", "face+speaker", "voiceprint") or best_sc >= 0.85):
                item["persona"] = best_name
                item["persona_role"] = h["persona_role"]
                item["confidence"] = max(_safe_float(item.get("confidence"), 0.85, lo=0.0, hi=1.0), 0.92 if best_sc >= 0.42 else 0.86)
                src_label = {"face": "花名册人脸比对", "face+cluster": "花名册整簇联动", "face+speaker": "花名册人脸+声纹联动", "voiceprint": "花名册声纹"}.get(h["source"], "花名册")
                reasons.append(f"{src_label}锁定：{best_name}({PERSONA_ROLE_LABELS.get(h['persona_role'], h['persona_role'])}, 相似度 {best_sc:.2f})")
                if h.get("status") == "expired":
                    doubts = list(item.get("doubts") or [])
                    doubts.append(f"人物「{best_name}」在花名册中标记为授权已到期")
                    item["doubts"] = doubts[:6]
                roster_hit_locked = True

        if not roster_hit_locked:
            claimed_name = str(item.get("persona") or "").strip()
            matched = persona_registry.resolve_persona_by_name(brand_roster, claimed_name)
            if matched is not None:
                raw_face_max = persona_registry.compute_raw_face_max_by_name(brand_roster, shot_embeddings, st_s, ed_s)
                raw_voice_max: dict[str, float] = {}
                if raw_v_by_spk and spk_map:
                    for ix in range(st_s, ed_s + 1):
                        for spk in (spk_map.get(ix) or {}).get("speakers") or []:
                            for pn, sc in (raw_v_by_spk.get(str(spk)) or {}).items():
                                if pn not in raw_voice_max or sc > raw_voice_max[pn]:
                                    raw_voice_max[pn] = sc
                verdict = persona_registry.verify_roster_claim(
                    brand_roster,
                    claimed_name,
                    face_hits,
                    voice_hits,
                    st_s,
                    ed_s,
                    speech_by_shot=spk_map,
                    raw_face_max_by_name=raw_face_max or None,
                    raw_voice_max_by_name=raw_voice_max or None,
                )
                if verdict.get("rejected"):
                    item["persona"] = "通用旁白"
                    item["persona_role"] = "GENERIC"
                    t_orig = str(item.get("title") or "")
                    if matched.name and matched.name in t_orig:
                        t_clean = t_orig.replace(matched.name, "").strip(" ·-—_")
                        if t_clean:
                            item["title"] = t_clean
                    reasons.append(str(verdict.get("reason") or "花名册双向证伪：已否决"))
                    lip_stats = _span_lip_stats(st_s, ed_s, shots_input, lip_motion_by_shot, face_clusters=face_clusters)
                    lip_ok, _ = _passes_non_roster_lip_gate(lip_stats)
                    if fw_cls == "FW_RECOMMEND" and (lip_stats is None or not lip_ok):
                        item["fw_class"] = "FW_NARRATION"
                        item["fw_subform"] = "LISTICLE"
                        item["audio_mode"] = "VOICEOVER"
                        fw_cls = "FW_NARRATION"
                else:
                    item["persona"] = str(matched.name)
                    item["persona_role"] = str(matched.persona_role)
                    reasons.append(f"花名册身份校准：{matched.name}({PERSONA_ROLE_LABELS.get(matched.persona_role, matched.persona_role)})")
            # Generic non-roster lip-motion L3 gate
            lip_stats = _span_lip_stats(st_s, ed_s, shots_input, lip_motion_by_shot, face_clusters=face_clusters)
            lip_ok, lip_reason = _passes_non_roster_lip_gate(lip_stats)
            if fw_cls == "FW_RECOMMEND" and not lip_ok:
                item["fw_class"] = "FW_NARRATION"
                item["fw_subform"] = "LISTICLE"
                item["audio_mode"] = "VOICEOVER"
                item["persona"] = "通用旁白"
                item["persona_role"] = "GENERIC"
                reasons.append(lip_reason)

        item["reasons"] = reasons[:6]
        out.append(item)
    return out


def run_stage_b_structure(
    source_path: Path,
    work_dir: Path,
    info: dict[str, Any],
    shots_input: list[dict[str, Any]],
    *,
    brand_name: str = "",
    spu_name: str = "",
    video_name: str = "",
    raw_candidate_count: int = 0,
    fp_filtered_log: list[dict[str, Any]] | None = None,
    few_shot_examples: list[dict[str, Any]] | None = None,
    spu_intents_prompt: str = "",
    brand_roster: list[Any] | None = None,
    adapter: BaseMultimodalAdapter | None = None,
    progress: Callable[[int], None] | None = None,
    max_workers: int = 6,
    preloaded_speech_cues: list[dict[str, Any]] | None = None,
) -> V1AnalysisResult:
    """v1.2 fast high-precision structuring: parallel ASR + ArcFace/FaceCluster -> B1 (low) -> flat B2 (6x minimal)."""
    spec = load_spec()
    client = adapter or build_adapter()
    fps = float(info["fps"])
    frame_count = int(info["frame_count"])
    sample_video = resolve_sampling_video(source_path, work_dir, frame_count)
    n_shots = len(shots_input)

    # B-0: Reuse preloaded async MediaKit speaker ASR cues when available
    roster = list(brand_roster or [])
    roster_vocab = [str(getattr(r, "name", "") or "").strip() for r in roster if str(getattr(r, "name", "") or "").strip()]
    if preloaded_speech_cues is not None:
        speech_cues = preloaded_speech_cues
    else:
        speech_cues = load_speech_cues(work_dir)
        if not speech_cues and info.get("has_audio"):
            speech_cues = extract_speech_cues(
                source_path, work_dir, info,
                brand_name=brand_name, spu_name=spu_name, vocabulary=roster_vocab, adapter=client,
            )
    if speech_cues and n_shots >= 2 and not is_aligned_for_shots(work_dir, shots_input):
        base_cues = load_base_speech_cues(work_dir) or preloaded_speech_cues or speech_cues
        speech_cues = align_cues_to_shots(
            base_cues,
            shots_input,
            brand_name=brand_name,
            spu_name=spu_name,
            vocabulary=roster_vocab,
            adapter=client,
            audio_path=source_path if info.get("has_audio") else None,
        )
        _save_speech_cache(
            work_dir,
            speech_cues,
            "mediakit-asr",
            corrected=True,
            aligned=True,
            cuts_sha=_cuts_sha_for_shots(shots_input),
            align_version=ALIGN_VERSION,
            base_cues=base_cues,
        )
    speech_by_shot = assign_speech_to_shots(shots_input, speech_cues)
    turns = _build_speaker_turns([c for c in speech_cues if not c.get("suppressed_bgm")])
    shot_embeddings = persona_registry.extract_shot_face_embeddings(source_path, shots_input)
    lip_motion_by_shot = lip_motion.analyze_shots_lip_motion(source_path, shots_input)
    face_clusters = persona_registry.cluster_shot_faces(shot_embeddings)
    raw_voice_scores_by_speaker: dict[str, dict[str, float]] = {}
    speaker_voice_hits = (
        persona_registry.match_speakers_against_roster_voices(
            roster, source_path, speech_cues, raw_scores_out=raw_voice_scores_by_speaker,
        )
        if roster and info.get("has_audio") and speech_cues
        else {}
    )
    face_hits = (
        persona_registry.match_shots_against_roster(
            roster, source_path, shots_input, speech_by_shot,
            shot_embeddings=shot_embeddings, face_clusters=face_clusters,
            lip_motion_by_shot=lip_motion_by_shot,
            raw_voice_scores_by_speaker=raw_voice_scores_by_speaker,
        )
        if roster
        else {}
    )
    if speaker_voice_hits:
        for s in shots_input:
            ix = int(s["index"])
            spks = (speech_by_shot.get(ix) or {}).get("speakers") or []
            if spks and str(spks[0]) in speaker_voice_hits:
                face_hits[ix] = dict(speaker_voice_hits[str(spks[0])])
    if progress:
        progress(75)

    # B-1: Global L3 framework boundaries with 100% overview storyboards + speaker ASR + anonymous FaceCluster
    overview_boards = build_overview_storyboards(
        sample_video, info, shots_input, target_w=180, max_shots_per_sheet=16, quality=75,
    )
    turn_lines = [
        f"- [{t['start']:6.2f}s - {t['end']:6.2f}s] Speaker {t['speaker']} ({len(t['texts'])}句): {' '.join(t['texts'])[:100]}"
        for t in turns[:60]
    ]
    cluster_summary_lines: list[str] = []
    if face_clusters:
        by_lbl: dict[str, list[int]] = {}
        for ix, lbl in sorted(face_clusters.items()):
            by_lbl.setdefault(lbl, []).append(ix)
        for lbl, ixs in by_lbl.items():
            cluster_summary_lines.append(
                f"- {lbl}: {len(ixs)} 镜 (S{min(ixs):02d}–S{max(ixs):02d}, 例: {', '.join(f'S{x:02d}' for x in ixs[:8])})"
            )
    roster_has_voice = {
        str(p.name) for p in (roster or []) if getattr(p, "voice_embeddings", None)
    }
    shot_lines: list[str] = []
    prev_spk: str | None = None
    for s in shots_input:
        ix = int(s["index"])
        sp = speech_by_shot.get(ix) or {"vo_text": "", "speakers": []}
        dom_spk = sp["speakers"][0] if sp["speakers"] else "none"
        sw = f" ⚡声纹切换({prev_spk}->{dom_spk})" if (prev_spk is not None and dom_spk != prev_spk) else ""
        prev_spk = dom_spk
        fc_lbl = face_clusters.get(ix)
        fc_str = f" [Face:{fc_lbl}]" if fc_lbl else ""
        lip_st = (lip_motion_by_shot.get(ix) or {}).get("status")
        fh = face_hits.get(ix)
        fh_str = _format_roster_shot_tag(fh, lip_st, dom_spk, roster_has_voice, raw_voice_scores_by_speaker)
        lip_str = f" [Lip:{lip_st}]" if lip_st else ""
        markers = s.get("semantic_markers") or []
        mk_str = f" [软转折:{len(markers)}]" if markers else ""
        vo_disp = (sp["vo_text"][:100] + "...") if len(sp["vo_text"]) > 100 else (sp["vo_text"] or "（无人声）")
        shot_lines.append(
            f"S{ix:02d} [{float(s['start_sec']):6.2f}-{float(s['end_sec']):6.2f}s | {float(s['end_sec'])-float(s['start_sec']):4.1f}s] "
            f"[Speaker:{dom_spk}]{sw}{fc_str}{lip_str}{fh_str}{mk_str} 口播：{vo_disp}"
        )

    roster_block = persona_registry.format_roster_for_prompt(roster, video_name) if roster else ""
    few_shot_block = ""
    if few_shot_examples:
        compact = [
            {
                "frameworks": [
                    {
                        "fw_class": fw.get("fw_class"),
                        "fw_subform": fw.get("fw_subform"),
                        "title": fw.get("title"),
                        "persona": fw.get("persona"),
                    }
                    for fw in ex.get("frameworks", [])
                ]
            }
            for ex in few_shot_examples[:2]
        ]
        few_shot_block = "\n\n【同品牌/商品最近人工确认参考示例】\n" + json.dumps(compact, ensure_ascii=False)

    b1_user = (
        f"品牌：{brand_name or '未知'} | 商品/SPU：{spu_name or '未知'} | 文件名：{video_name}\n"
        f"总时长：{info['duration_ms'] / 1000.0:.2f}s | 共 {n_shots} 个物理镜头 | 附带 {len(overview_boards)} 张全覆盖概览故事板。\n"
        + ("\n【全片匿名人脸聚类总览（InsightFace ArcFace 512 维，无角标亦可辨同一人）】\n" + "\n".join(cluster_summary_lines) + "\n"
           if cluster_summary_lines
           else ("\n【提示】本地 InsightFace ArcFace 人脸引擎当前不可用，请依据声纹与画面角标/人物外观谨慎判断。\n"
                 if not persona_registry.face_models_available() else ""))
        + ("\n【品牌人物花名册】\n" + roster_block + "\n" if roster_block else "")
        + ("\n【MediaKit 声纹 ASR 连续说话人分段总览】\n" + "\n".join(turn_lines) + "\n" if turn_lines else "\n【提示】无可用 ASR 文本，请结合画面角标与字幕判断。\n")
        + "\n【逐镜对齐的台词、声纹切换、匿名人脸与花名册命中】\n"
        + "\n".join(shot_lines)
        + few_shot_block
    )
    if progress:
        progress(78)

    b1_raw = client.complete_json(
        system_prompt=_build_stage_b1_prompt(spec, n_shots),
        user_text=b1_user,
        images=overview_boards,
        max_tokens=4096,
        temperature=0.05,
        reasoning_effort="low",
    )
    visual_fixes = b1_raw.get("transcript_fixes") if isinstance(b1_raw, dict) else None
    if visual_fixes and speech_cues:
        speech_cues = apply_visual_fixes_to_cache(work_dir, speech_cues, visual_fixes)
        speech_by_shot = assign_speech_to_shots(shots_input, speech_cues)
    repaired_fws = _repair_framework_spans(
        b1_raw.get("frameworks") or [],
        n_shots,
        speech_by_shot=speech_by_shot,
        face_clusters=face_clusters,
    )
    repaired_fws = _merge_short_silent_gaps(repaired_fws, shots_input, speech_by_shot, max_gap_sec=2.0)
    repaired_fws = _merge_short_intro_bridges(repaired_fws, shots_input, face_clusters, max_sec=5.0)
    repaired_fws = _merge_same_face_silent_outro(repaired_fws, shots_input, speech_by_shot, face_clusters)
    repaired_fws = _enforce_bgm_and_face_invariants(repaired_fws, shots_input, speech_by_shot, face_clusters)
    repaired_fws = _split_opening_or_ending_one_take(repaired_fws, shots_input, speech_by_shot, face_clusters, min_sec=8.0)
    repaired_fws = _apply_roster_authority(
        repaired_fws,
        roster,
        face_hits,
        speaker_voice_hits=speaker_voice_hits,
        speech_by_shot=speech_by_shot,
        shot_embeddings=shot_embeddings,
        raw_voice_scores_by_speaker=raw_voice_scores_by_speaker,
        shots_input=shots_input,
        lip_motion_by_shot=lip_motion_by_shot,
        face_clusters=face_clusters,
    )
    speech_cues, bgm_cleared_shots = suppress_bgm_and_isolated_lyrics(
        shots_input, speech_cues, repaired_fws, work_dir=work_dir,
    )
    if bgm_cleared_shots:
        speech_by_shot = assign_speech_to_shots(shots_input, speech_cues)
    if progress:
        progress(84)

    # B-2: 3x concurrent per-framework 240px HD L2/L1 tagging (with auto-chunking & JSON retry)
    intent_block = ""
    if spu_intents_prompt.strip():
        intent_block = "\n\n【当前 SPU 已沉淀的标准意图词典 — 仅视觉语义真正一致时原字复用，严禁硬套】\n" + spu_intents_prompt.strip()
    b2_sys = _build_stage_b2_prompt(spec)
    max_chunk_shots = 18

    def _call_b2_chunk(
        fi: int,
        fw: dict[str, Any],
        chunk_shots: list[dict[str, Any]],
        *,
        compact_retry: bool = False,
    ) -> dict[str, Any]:
        c_start, c_end = int(chunk_shots[0]["index"]), int(chunk_shots[-1]["index"])
        sub_boards = build_shot_storyboards(
            sample_video, info, chunk_shots, max_shots_per_sheet=8, target_w=240, quality=80,
        )
        is_voiceover_fw = (
            str(fw.get("audio_mode") or "").upper() in ("VOICEOVER", "BGM_ONLY")
            or str(fw.get("fw_class") or "").upper() == "FW_NARRATION"
        )
        if is_voiceover_fw:
            sub_lines = [
                f"S{int(s['index']):02d} [{float(s['start_sec']):.2f}-{float(s['end_sec']):.2f}s | {max(0.0, float(s['end_sec']) - float(s['start_sec'])):.1f}s] "
                + (f"[Face:{face_clusters[int(s['index'])]}] " if int(s['index']) in face_clusters else "")
                + (f"[Lip:{lip_motion_by_shot[int(s['index'])]['status']}] " if int(s['index']) in lip_motion_by_shot else "")
                + "（后期配音画面：仅按视觉内容打标）"
                for s in chunk_shots
            ]
            line_header = "【本分片镜头信息（已屏蔽后期配音台词，严格按纯画面打标）】\n"
        else:
            sub_lines = [
                f"S{int(s['index']):02d} [{float(s['start_sec']):.2f}-{float(s['end_sec']):.2f}s | {max(0.0, float(s['end_sec']) - float(s['start_sec'])):.1f}s] "
                + (f"[Face:{face_clusters[int(s['index'])]}] " if int(s['index']) in face_clusters else "")
                + (f"[Lip:{lip_motion_by_shot[int(s['index'])]['status']}] " if int(s['index']) in lip_motion_by_shot else "")
                + f"[Speaker:{(speech_by_shot.get(int(s['index'])) or {}).get('speakers', ['none'])[0] if (speech_by_shot.get(int(s['index'])) or {}).get('speakers') else 'none'}] "
                + f"{(speech_by_shot.get(int(s['index'])) or {}).get('vo_text') or '（无人声）'}"
                for s in chunk_shots
            ]
            line_header = "【本分片 ASR 台词】\n"
        compact_note = (
            "\n\n【重要输出约束】上次输出发生截断或 JSON 格式错误。"
            "请严格输出合法、完整、紧凑的 JSON 对象；所有文字描述/summary/reason 均不超过 25 字，vo_text 留空由系统回填。"
            if compact_retry
            else "\n\n【提示】shot_details 中 vo_text 可留空（系统将自动回填真实 ASR 台词），请保持 JSON 简洁完整。"
        )
        subtitle_check_note = (
            "\n【核对任务】请对照故事板首帧与尾帧的烧录口播字幕，检查上述 ASR 开头或结尾是否漏吞短句；若漏吞请原字写入 missing_phrases。"
            if (not is_voiceover_fw and fw.get("has_burned_subtitle", True))
            else ""
        )
        b2_user = (
            f"所属框架 F{fi}：{fw.get('title')} ({fw.get('fw_class')}/{fw.get('fw_subform')}, "
            f"人设：{fw.get('persona')}, 身份：{fw.get('persona_role')}, 音轨：{fw.get('audio_mode')})\n"
            f"当前分片镜头范围：S{c_start:02d}–S{c_end:02d}（共 {len(chunk_shots)} 镜）。"
            f"请只覆盖 S{c_start:02d}–S{c_end:02d}，不要遗漏或超出范围。\n"
            + line_header + "\n".join(sub_lines) + subtitle_check_note + intent_block + compact_note
        )
        try:
            return client.complete_json(
                system_prompt=b2_sys,
                user_text=b2_user,
                images=sub_boards,
                max_tokens=10240,
                temperature=0.0 if compact_retry else 0.08,
                reasoning_effort="minimal",
            )
        except (ValueError, json.JSONDecodeError, RuntimeError) as exc:
            msg = str(exc)
            is_json_err = isinstance(exc, (ValueError, json.JSONDecodeError)) or ("JSON" in msg) or ("json" in msg)
            if not is_json_err or compact_retry:
                raise
            logger.warning(
                "Stage B-2 JSON parse failed for F%s S%02d-S%02d (%s); retrying with compact mode/halving",
                fi, c_start, c_end, msg,
            )
            if len(chunk_shots) > 9:
                mid = len(chunk_shots) // 2
                left = _call_b2_chunk(fi, fw, chunk_shots[:mid], compact_retry=True)
                right = _call_b2_chunk(fi, fw, chunk_shots[mid:], compact_retry=True)
                return {
                    "missing_phrases": [*(left.get("missing_phrases") or []), *(right.get("missing_phrases") or [])],
                    "groups": [*(left.get("groups") or []), *(right.get("groups") or [])],
                    "shot_details": [*(left.get("shot_details") or []), *(right.get("shot_details") or [])],
                }
            return _call_b2_chunk(fi, fw, chunk_shots, compact_retry=True)

    # Flatten ALL (framework, chunk) jobs into a single concurrent pool (max_workers=6)
    b2_tasks: list[tuple[int, int, dict[str, Any], list[dict[str, Any]]]] = []
    for fi, fw in enumerate(repaired_fws, 1):
        a_s, b_s = int(fw["start_shot"]), int(fw["end_shot"])
        sub_shots = [s for s in shots_input if a_s <= int(s["index"]) <= b_s]
        if not sub_shots:
            continue
        chunks = [sub_shots[i : i + max_chunk_shots] for i in range(0, len(sub_shots), max_chunk_shots)]
        for ci, chunk in enumerate(chunks):
            b2_tasks.append((fi, ci, fw, chunk))

    def _run_flat_chunk(task: tuple[int, int, dict[str, Any], list[dict[str, Any]]]) -> tuple[int, int, list[dict[str, Any]], dict[str, Any]]:
        fi, ci, fw, chunk = task
        return fi, ci, chunk, _call_b2_chunk(fi, fw, chunk)

    if len(b2_tasks) <= 1 or max_workers <= 1:
        chunk_outputs = [_run_flat_chunk(t) for t in b2_tasks]
    else:
        with ThreadPoolExecutor(max_workers=min(max_workers, len(b2_tasks))) as pool:
            chunk_outputs = list(pool.map(_run_flat_chunk, b2_tasks))

    by_fw: dict[int, list[tuple[int, list[dict[str, Any]], dict[str, Any]]]] = {}
    for fi, ci, chunk, part in chunk_outputs:
        by_fw.setdefault(fi, []).append((ci, chunk, part))

    b2_outputs: list[tuple[int, dict[str, Any], dict[str, Any]]] = []
    collected_missing_phrases: list[dict[str, Any]] = []
    for fi, fw in enumerate(repaired_fws, 1):
        parts = sorted(by_fw.get(fi, []), key=lambda x: x[0])
        merged_groups: list[dict[str, Any]] = []
        merged_details: list[dict[str, Any]] = []
        seen_group_shots: set[int] = set()
        for _ci, chunk, part in parts:
            chunk_set = {int(s["index"]) for s in chunk}
            for mp in part.get("missing_phrases") or []:
                if isinstance(mp, dict) and mp.get("shot") is not None:
                    try:
                        if int(mp["shot"]) in chunk_set and int(mp["shot"]) not in bgm_cleared_shots:
                            collected_missing_phrases.append(mp)
                    except (TypeError, ValueError):
                        continue
            for g in part.get("groups") or []:
                if not isinstance(g, dict):
                    continue
                valid_ixs = []
                for raw_ix in g.get("shot_indices") or []:
                    try:
                        ix = int(raw_ix)
                    except (TypeError, ValueError):
                        continue
                    if ix in chunk_set and ix not in seen_group_shots:
                        valid_ixs.append(ix)
                        seen_group_shots.add(ix)
                if valid_ixs:
                    cg = dict(g)
                    cg["shot_indices"] = sorted(set(valid_ixs))
                    merged_groups.append(cg)
            merged_details.extend(part.get("shot_details") or [])
        b2_outputs.append((fi, fw, {"groups": merged_groups, "shot_details": merged_details}))

    # Apply visually recovered missing hardcoded-subtitle phrases before VO backfill
    if collected_missing_phrases:
        speech_cues, added_mp = apply_missing_phrases_to_cues(
            shots_input, speech_cues, collected_missing_phrases, work_dir=work_dir,
        )
        if added_mp > 0:
            speech_by_shot = assign_speech_to_shots(shots_input, speech_cues)

    # Assemble combined payload, enforce deterministic L2 guardrails, & backfill true ASR vo_text
    combined_fws: list[dict[str, Any]] = []
    combined_shot_details: list[dict[str, Any]] = []
    detail_seen: set[int] = set()
    shot_details_by_ix: dict[int, dict[str, Any]] = {}
    for _fi, _fw, b2_res in sorted(b2_outputs, key=lambda x: x[0]):
        for sd in b2_res.get("shot_details") or []:
            if isinstance(sd, dict) and sd.get("index") is not None:
                try:
                    ix = int(sd["index"])
                except (TypeError, ValueError):
                    continue
                if ix in detail_seen:
                    continue
                detail_seen.add(ix)
                copy_sd = dict(sd)
                if ix in bgm_cleared_shots:
                    copy_sd["vo_text"] = ""
                else:
                    real_vo = str((speech_by_shot.get(ix) or {}).get("vo_text") or "").strip()
                    if real_vo and not str(copy_sd.get("vo_text") or "").strip():
                        copy_sd["vo_text"] = real_vo[:480]
                shot_details_by_ix[ix] = copy_sd
                combined_shot_details.append(copy_sd)

    for fi, fw, b2_res in sorted(b2_outputs, key=lambda x: x[0]):
        merged_fw = dict(fw)
        merged_fw["groups"] = _enforce_l2_group_boundaries(
            b2_res.get("groups") or [], shots_input, face_clusters, shot_details_by_ix,
            fw_class=str(fw.get("fw_class") or ""), audio_mode=str(fw.get("audio_mode") or ""),
            lip_motion_by_shot=lip_motion_by_shot,
        )
        combined_fws.append(merged_fw)

    # Ensure every shot with active ASR text gets vo_text backfilled even if VLM skipped shot_details
    for s in shots_input:
        ix = int(s["index"])
        if ix not in detail_seen and ix not in bgm_cleared_shots:
            real_vo = str((speech_by_shot.get(ix) or {}).get("vo_text") or "").strip()
            if real_vo:
                combined_shot_details.append({"index": ix, "vo_text": real_vo[:480]})

    result = _normalize_stage_b_payload(
        {"frameworks": combined_fws, "shot_details": combined_shot_details},
        shots_input=shots_input,
        fps=fps,
        frame_count=frame_count,
        brand_name=brand_name,
        spu_name=spu_name,
        raw_candidate_count=raw_candidate_count,
        fp_filtered_log=fp_filtered_log or [],
    )
    if progress:
        progress(92)
    return result


def run_full_pipeline(
    source_path: Path,
    work_dir: Path,
    info: dict[str, Any],
    candidates: list[dict[str, Any]],
    *,
    brand_name: str = "",
    spu_name: str = "",
    video_name: str = "",
    few_shot_examples: list[dict[str, Any]] | None = None,
    spu_intents_prompt: str = "",
    brand_roster: list[Any] | None = None,
    adapter: BaseMultimodalAdapter | None = None,
    progress: Callable[[int], None] | None = None,
) -> tuple[list[int], V1AnalysisResult]:
    """Run complete v1.2 Stage A + async MediaKit ASR + Stage B pipeline."""
    preloaded_cues: list[dict[str, Any]] | None = None
    asr_pool: ThreadPoolExecutor | None = None
    asr_future = None
    if info.get("has_audio"):
        cached = load_speech_cues(work_dir)
        if cached:
            preloaded_cues = cached
        else:
            asr_pool = ThreadPoolExecutor(max_workers=1, thread_name_prefix="mediakit-asr")
            roster_vocab = [str(getattr(r, "name", "") or "").strip() for r in (brand_roster or []) if str(getattr(r, "name", "") or "").strip()]
            asr_future = asr_pool.submit(
                extract_speech_cues, source_path, work_dir, info,
                brand_name=brand_name, spu_name=spu_name, vocabulary=roster_vocab, adapter=adapter,
            )
    try:
        stage_a = run_stage_a_cuts(
            source_path, info, candidates, work_dir=work_dir, adapter=adapter, progress=progress,
        )
        if asr_future is not None:
            try:
                preloaded_cues = asr_future.result()
            except Exception as exc:
                logger.warning("异步 MediaKit ASR 失败，降级为空字幕：%s", exc)
                preloaded_cues = []
    finally:
        if asr_pool is not None:
            asr_pool.shutdown(wait=False)
    hygiene_meta = stage_a.get("hygiene")
    if isinstance(hygiene_meta, dict) and hygiene_meta.get("black_spans") and preloaded_cues:
        hygiene_meta = dict(hygiene_meta)
        hygiene_meta["black_spans"] = frame_hygiene.classify_black_spans_audio(
            source_path, info, hygiene_meta["black_spans"], speech_cues=preloaded_cues,
        )
    result = run_stage_b_structure(
        source_path,
        work_dir,
        info,
        stage_a["shots"],
        brand_name=brand_name,
        spu_name=spu_name,
        video_name=video_name,
        raw_candidate_count=stage_a["raw_candidate_count"],
        fp_filtered_log=stage_a["fp_filtered_log"],
        few_shot_examples=few_shot_examples,
        spu_intents_prompt=spu_intents_prompt,
        brand_roster=brand_roster,
        adapter=adapter,
        progress=progress,
        preloaded_speech_cues=preloaded_cues,
    )
    if isinstance(hygiene_meta, dict):
        result.hygiene = hygiene_meta
    return stage_a["cuts"], result
