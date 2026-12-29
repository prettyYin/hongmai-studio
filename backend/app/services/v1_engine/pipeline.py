"""红脉工坊 v1.0 两阶段多模态自动拆片流水线。

Stage A: 高召回候选切点提案 -> 对比拼图 + 全片时间轴 -> 多模态审核（4条 FP 抑制 + JUMP_CUT 保留 + LONG_TAKE semantic_markers + MISSED_RECOVERED 补漏）
Stage B: L1 物理镜头故事板 + 口播句段 + 品牌/SPU 上下文 + 人工确认 few-shot -> 7大 L3 × 21 子形态 + 8大 L2 + 动态 action_tags + 置信度门控
"""
from __future__ import annotations

import json
import logging
from collections.abc import Callable
from pathlib import Path
from typing import Any

from app.services.v1_engine.contact_sheets import (
    build_candidate_sheets,
    build_shot_storyboards,
    build_timeline_sheets,
)
from app.services.v1_engine.model_adapter import BaseMultimodalAdapter, build_adapter
from app.services.v1_engine.speech_cues import extract_speech_cues, load_speech_cues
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


def _dedupe_cuts(raw_cuts: list[int], frame_count: int, min_gap: int = 4) -> list[int]:
    valid = sorted(set(int(c) for c in raw_cuts if 0 < int(c) < frame_count))
    kept: list[int] = []
    for c in valid:
        if not kept or c - kept[-1] >= min_gap:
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


def _build_stage_a_prompt(spec: dict[str, Any]) -> str:
    base_prompt = spec["llm_prompts"]["stage_a_l1_audit"]
    return (
        f"{base_prompt}\n\n"
        "请严格返回如下 JSON 格式（不要输出任何解释或 markdown 标记）：\n"
        "{\n"
        '  "kept_cuts": [{"frame": 120, "cut_type": "HARD_CUT", "confidence": 0.92, "reason": "切换为手部特写"}],\n'
        '  "filtered_cuts": [{"frame": 45, "rule_id": "FP_BURST_CLUSTER", "reason": "挥笔动作簇"}],\n'
        '  "missed_cuts": [{"frame": 310, "time_sec": 10.33, "confidence": 0.85, "reason": "深色膏体硬切至眼部微距"}],\n'
        '  "long_take_markers": [{"time_sec": 15.4, "from_func": "SG_DEMO", "to_func": "SG_COMPARE", "desc": "放下刷子睁眼对比"}]\n'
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
    adapter: BaseMultimodalAdapter | None = None,
    progress: Callable[[int], None] | None = None,
) -> dict[str, Any]:
    """Audit raw candidate cuts with multimodal vision model."""
    spec = load_spec()
    client = adapter or build_adapter()
    fps = float(info["fps"])
    frame_count = int(info["frame_count"])
    duration_sec = info["duration_ms"] / 1000.0
    score_map = {int(c["frame"]): float(c.get("score", 0.0)) for c in candidates}

    cand_sheets = build_candidate_sheets(source_path, info, candidates, max_candidates=30, rows_per_sheet=10)
    timeline_sheets, _ = build_timeline_sheets(source_path, info, max_frames=24, cols=6)
    images = [*cand_sheets, *timeline_sheets]
    if progress:
        progress(58)

    # Keep prompt concise with exact candidate list
    top_cands = sorted(candidates, key=lambda c: c["score"], reverse=True)[:30]
    top_cands = sorted(top_cands, key=lambda c: c["frame"])
    cand_lines = [
        f"- f={int(c['frame'])} (t={int(c['frame']) / fps:.2f}s, score={float(c['score']):.1f})"
        for c in top_cands
    ]
    user_text = (
        f"视频参数：时长 {duration_sec:.2f}s，帧数 {frame_count}，FPS={fps:.3f}。\n"
        f"共附带 {len(cand_sheets)} 张候选切点前后对比图（红线左侧为切前2帧，右侧为切后2帧），"
        f"以及 {len(timeline_sheets)} 张全片时间轴概览图。\n"
        f"候选切点列表（共 {len(top_cands)} 个，原始初检总数 {len(candidates)} 个）：\n"
        + ("\n".join(cand_lines) if cand_lines else "（无初检候选切点，请重点检查时间轴概览图是否漏切或为一镜到底）")
        + "\n请逐一判定保留或过滤，并检查时间轴概览图中是否存在漏检硬切与 >=8s 长镜头内部语义转折。"
    )

    data = client.complete_json(
        system_prompt=_build_stage_a_prompt(spec),
        user_text=user_text,
        images=images,
        max_tokens=4096,
        temperature=0.05,
    )
    if progress:
        progress(70)

    valid_cand_frames = {int(c["frame"]) for c in top_cands}
    kept_meta: dict[int, dict[str, Any]] = {}
    for item in data.get("kept_cuts") or []:
        if not isinstance(item, dict):
            continue
        f = _clamp_frame(item.get("frame"), frame_count)
        if 0 < f < frame_count:
            # Snap to nearest valid candidate if within 3 frames
            nearest = min(valid_cand_frames, key=lambda x: abs(x - f)) if valid_cand_frames else f
            if abs(nearest - f) <= 3:
                f = nearest
            ct = str(item.get("cut_type") or "HARD_CUT")
            if ct not in ("HARD_CUT", "JUMP_CUT", "LONG_TAKE", "MISSED_RECOVERED"):
                ct = "HARD_CUT"
            kept_meta[f] = {
                "cut_type": ct,
                "confidence": max(0.0, min(1.0, float(item.get("confidence", 0.85) or 0.85))),
                "reason": str(item.get("reason") or "")[:200],
            }

    for item in data.get("missed_cuts") or []:
        if not isinstance(item, dict):
            continue
        raw_f = item.get("frame")
        if raw_f is None and item.get("time_sec") is not None:
            raw_f = round(float(item["time_sec"]) * fps)
        f = _clamp_frame(raw_f, frame_count)
        if 0 < f < frame_count:
            kept_meta[f] = {
                "cut_type": "MISSED_RECOVERED",
                "confidence": max(0.0, min(1.0, float(item.get("confidence", 0.8) or 0.8))),
                "reason": str(item.get("reason") or "补漏硬切")[:200],
            }

    # Safety: if model returned zero kept cuts despite many strong candidates, fall back carefully
    # while still respecting long-take videos (<= 2 candidates means genuinely one take).
    if not kept_meta and len(top_cands) > 8:
        logger.warning("Stage A returned no cuts despite %d candidates; keeping high-score peaks", len(top_cands))
        for c in top_cands:
            if float(c["score"]) >= 45:
                kept_meta[int(c["frame"])] = {"cut_type": "HARD_CUT", "confidence": 0.65, "reason": "模型未确认切点，高分兜底保留"}

    cuts = _dedupe_cuts(list(kept_meta.keys()), frame_count, min_gap=4)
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

    # Attach semantic markers to the shot covering each timestamp
    for mk in data.get("long_take_markers") or []:
        if not isinstance(mk, dict):
            continue
        try:
            t_sec = float(mk.get("time_sec", 0))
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

    fp_log: list[dict[str, Any]] = []
    valid_rules = {"FP_BURST_CLUSTER", "FP_VFX_FLASH_FADE", "FP_OVERLAY_PROP_PIP", "FP_CAMERA_PAN"}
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

    return {
        "cuts": cuts,
        "shots": shots,
        "raw_candidate_count": len(candidates),
        "fp_filtered_log": fp_log,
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
            g_title = str(rg.get("title") or SG_LABELS[sg_code]).strip()[:80]
            g_tags = clean_action_tags(rg.get("action_tags"), g_title, SG_LABELS[sg_code])
            g_zone = normalize_subject_zone(rg.get("subject_zone"), f"{g_title} {' '.join(g_tags)}")
            g_intent = normalize_canonical_intent(rg.get("canonical_intent"), g_title, sg_code)
            g_policy = normalize_replace_policy(rg.get("replace_policy"), fw_code, sg_code)
            g_slot = build_slot_key(sg_code, g_zone, g_intent)
            g_conf = max(0.0, min(1.0, float(rg.get("confidence", rfw.get("confidence", 0.85)) or 0.85)))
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
                cluster_reason=str(rg.get("cluster_reason") or "")[:280],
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
        fw_conf = max(0.0, min(1.0, float(rfw.get("confidence", 0.85) or 0.85)))
        fw_doubts = [str(d).strip()[:180] for d in (rfw.get("doubts") or []) if str(d).strip()]
        fw_reasons = [str(r).strip()[:180] for r in (rfw.get("reasons") or []) if str(r).strip()]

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
        summary = str(sd.get("visual_summary") or "").strip()[:280]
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
            confidence=max(0.0, min(1.0, float(sd.get("confidence", s.get("confidence", 0.85)) or 0.85))),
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
    adapter: BaseMultimodalAdapter | None = None,
    progress: Callable[[int], None] | None = None,
) -> V1AnalysisResult:
    """Structure L1 shots into v1.1 6-class Frameworks + 3D slot fingerprints + replace_policy."""
    spec = load_spec()
    client = adapter or build_adapter()
    fps = float(info["fps"])
    frame_count = int(info["frame_count"])

    speech_cues = load_speech_cues(work_dir)
    if not speech_cues and info.get("has_audio"):
        speech_cues = extract_speech_cues(source_path, work_dir, info)

    storyboards = build_shot_storyboards(source_path, info, shots_input, max_shots_per_sheet=16)
    if len(storyboards) > 6:
        step = len(storyboards) / 6.0
        storyboards = [storyboards[int(i * step)] for i in range(6)]
    if progress:
        progress(80)

    shot_lines = []
    for s in shots_input:
        markers = s.get("semantic_markers") or []
        mk_str = f" [软转折:{len(markers)}]" if markers else ""
        shot_lines.append(
            f"S{s['index']:02d}: f{s['start_frame']}-f{s['end_frame']} "
            f"({s['start_frame'] / fps:.2f}-{s['end_frame'] / fps:.2f}s, "
            f"{(s['end_frame'] - s['start_frame']) / fps:.2f}s, {s.get('shot_type', 'HARD_CUT')}){mk_str}"
        )

    cue_lines = [
        f"[{c['start_sec']:.1f}-{c['end_sec']:.1f}s] {c['text']}"
        for c in speech_cues[:80]
    ]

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
                        "group_funcs": [g.get("sg_function") for g in fw.get("groups", [])],
                    }
                    for fw in ex.get("frameworks", [])
                ]
            }
            for ex in few_shot_examples[:2]
        ]
        few_shot_block = (
            "\n【同品牌/商品最近人工确认参考示例（仅供参考风格粒度，切勿照抄时间）】\n"
            + json.dumps(compact, ensure_ascii=False)
            + "\n"
        )

    intent_block = ""
    if spu_intents_prompt.strip():
        intent_block = (
            "\n\n【当前 SPU 已沉淀的标准意图词典 — 表达效果一致时必须原字复用】\n"
            + spu_intents_prompt.strip()
            + "\n"
        )

    user_text = (
        f"品牌：{brand_name or '未知'} | 商品/SPU：{spu_name or '未知'} | 文件名：{video_name}\n"
        f"总时长：{info['duration_ms'] / 1000.0:.2f}s | 总帧数：{frame_count} | FPS：{fps:.3f} | "
        f"音轨：{'有' if info.get('has_audio') else '无'}\n"
        f"附带 {len(storyboards)} 张 L1 物理镜头故事板拼图（每行对应一个物理镜 S01..S{len(shots_input):02d}）。\n"
        "请仔细阅读画面中的角标、人设、字幕文案与产品动作，完成 6 大运营框架归并、三维标准替换指纹与三级防穿帮标记。\n\n"
        f"【Stage A 已确认的 {len(shots_input)} 个物理镜头】\n"
        + "\n".join(shot_lines)
        + ("\n\n【辅助口播时间戳】\n" + "\n".join(cue_lines) if cue_lines else "\n\n【提示】无独立 ASR 文本，请直接结合故事板字幕与画面语义判断。")
        + intent_block
        + few_shot_block
    )

    system_prompt = _build_stage_b_prompt(spec)
    last_err: Exception | None = None
    for attempt in range(2):
        prompt_text = user_text
        if last_err is not None:
            prompt_text += f"\n\n【上次输出校验失败，请修正后重新输出合法 JSON】错误：{last_err}"
        raw = client.complete_json(
            system_prompt=system_prompt,
            user_text=prompt_text,
            images=storyboards,
            max_tokens=12288,
            temperature=0.1,
        )
        try:
            result = _normalize_stage_b_payload(
                raw,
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
        except Exception as exc:
            last_err = exc
            logger.warning("Stage B 校验第 %d 次失败：%s", attempt + 1, exc)

    assert last_err is not None
    raise RuntimeError(f"v1.0 结构化输出校验失败：{last_err}")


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
    adapter: BaseMultimodalAdapter | None = None,
    progress: Callable[[int], None] | None = None,
) -> tuple[list[int], V1AnalysisResult]:
    """Run complete Stage A + Stage B pipeline and return (cuts, V1AnalysisResult)."""
    stage_a = run_stage_a_cuts(
        source_path, info, candidates, adapter=adapter, progress=progress,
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
        adapter=adapter,
        progress=progress,
    )
    return stage_a["cuts"], result
