"""时间轴口播与说话人提取（火山 AI MediaKit 云端 ASR + 跨句精校 + 镜头切点对齐）。

缓存格式 v4：
{
  "version": 4,
  "engine": "mediakit-asr",
  "corrected": true,
  "aligned": true,
  "cuts_sha": "...",
  "cues": [
    {"start_sec": 0.0, "end_sec": 2.4, "text": "...", "speaker": "1", "confidence": 0.96}
  ]
}
"""
from __future__ import annotations

import hashlib
import json
import logging
import re
from pathlib import Path
from typing import Any

import numpy as np

from app.services.v1_engine.ai_config import get_mediakit_config

logger = logging.getLogger(__name__)
CACHE_VERSION = 4
ALIGN_VERSION = 4
_PUNCT_STRIP_RE = re.compile(r"[\s,，。！？、;；:：·•\-_/()（）\[\]【】\"'“”‘’~～…]+")
_STRONG_END_PUNCT = set("。！？!?…")
_CLAUSE_BREAK_CHARS = set("，。！？、；：,;!?…")
_SOFT_BREAK_BEFORE = set("给看这那他她它我就还也都特超关非但因所如虽而")
_SOFT_BREAK_AFTER = set("的了啊呢吧呀吗话就")
_NON_LYRIC_KEYWORDS_RE = re.compile(
    r"(三资堂|造物者|睫毛|遮瑕|软膜|泥膜|眼膜|精华|喷雾|口红|唇|眉|眼线|卧蚕|粉底|面霜|"
    r"买|下单|福利|直播间|链接|拍|送|套组|划算|姐妹|同款|涂|刷|敷|试试|抢购|优惠|券|小黄车|到手|价格|只要|秒杀|首发)"
)
_AUDIO_SR = 16000
_RMS_FRAME_SAMPLES = 160  # 10ms @ 16kHz
_RMS_FRAME_SEC = 0.01

BUILTIN_HOMOPHONE_FIXES: tuple[tuple[str, str], ...] = (
    ("三字堂", "三资堂"),
    ("三芝堂", "三资堂"),
    ("三姿堂", "三资堂"),
    ("山资堂", "三资堂"),
    ("桑资堂", "三资堂"),
    ("三支堂", "三资堂"),
    ("三子堂", "三资堂"),
    ("三资唐", "三资堂"),
    ("造物哲", "造物者"),
    ("造物着", "造物者"),
    ("照物者", "造物者"),
    ("遮暇", "遮瑕"),
    ("遮狭", "遮瑕"),
    ("遮夏", "遮瑕"),
    ("遮侠", "遮瑕"),
    ("山文鱼", "三文鱼"),
    ("三文于", "三文鱼"),
    ("三文余", "三文鱼"),
    ("小慢腰", "小蛮腰"),
    ("小满腰", "小蛮腰"),
    ("睫毛打底高", "睫毛打底膏"),
    ("结毛打底", "睫毛打底"),
    ("洁毛打底", "睫毛打底"),
    ("苍英腿", "苍蝇腿"),
    ("仓蝇腿", "苍蝇腿"),
    ("卡分", "卡粉"),
    ("卡份", "卡粉"),
    ("卡文", "卡纹"),
    ("斑博", "斑驳"),
    ("脱装", "脱妆"),
    ("持装", "持妆"),
    ("补装", "补妆"),
    ("泪勾", "泪沟"),
    ("黑眼全", "黑眼圈"),
    ("软模", "软膜"),
    ("泥模", "泥膜"),
    ("眼模", "眼膜"),
    ("染美膏", "染眉膏"),
    ("染眉高", "染眉膏"),
    ("眼线胶比", "眼线胶笔"),
    ("眉比", "眉笔"),
    ("卧参", "卧蚕"),
    ("高光帮", "高光棒"),
    ("五粉遮瑕", "无粉遮瑕"),
    ("五分遮瑕", "无粉遮瑕"),
    ("无分遮瑕", "无粉遮瑕"),
    ("鱼杆纤维", "羽感纤维"),
    ("鱼竿纤维", "羽感纤维"),
    ("仿真鱼杆", "仿真羽感"),
    ("仿真鱼竿", "仿真羽感"),
    ("遮瑕加酵色", "遮瑕加校色"),
    ("三门鱼色", "三文鱼色"),
)


def load_domain_vocabulary() -> list[str]:
    """Load active brand, SPU, and persona names from DB for ASR proofreading."""
    try:
        from sqlalchemy import select
        from app.database import SessionLocal
        from app.models import Brand, BrandSpu, ClipPersona

        words: list[str] = []
        seen: set[str] = set()
        with SessionLocal() as db:
            for stmt in (
                select(Brand.name).where(Brand.is_active.is_(True)),
                select(BrandSpu.name).where(BrandSpu.is_active.is_(True)),
                select(ClipPersona.name),
            ):
                for val in db.scalars(stmt).all():
                    s = str(val or "").strip()
                    if s and len(s) <= 24 and s not in seen:
                        seen.add(s)
                        words.append(s)
        return words
    except Exception:
        return []


def apply_glossary_corrections(
    cues: list[dict[str, Any]],
    extra_fixes: list[tuple[str, str]] | None = None,
) -> list[dict[str, Any]]:
    """Apply deterministic homophone & brand/SKU corrections without touching timestamps."""
    pairs = list(BUILTIN_HOMOPHONE_FIXES)
    if extra_fixes:
        for wrong, right in extra_fixes:
            w = str(wrong or "").strip()
            r = str(right or "").strip()
            if w and r and w != r:
                pairs.append((w, r))
    # Longer source terms replace first to avoid partial shadowing.
    pairs.sort(key=lambda kv: -len(kv[0]))
    out: list[dict[str, Any]] = []
    for cue in cues:
        if not isinstance(cue, dict):
            continue
        item = dict(cue)
        text = str(item.get("text") or "")
        for wrong, right in pairs:
            if wrong in text:
                text = text.replace(wrong, right)
        item["text"] = text
        out.append(item)
    return out


def _norm_chars(text: str) -> str:
    return _PUNCT_STRIP_RE.sub("", text or "")


def _cuts_sha_for_shots(shots: list[dict[str, Any]]) -> str:
    cuts = [round(float(s["end_sec"]), 3) for s in shots[:-1]]
    return hashlib.sha1(json.dumps(cuts, separators=(",", ":")).encode("utf-8")).hexdigest()[:16]


def _finalize_monotonic_cues(cues: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """Enforce strictly monotonic, non-overlapping cue timestamps compatible with clip_dub.window()."""
    if not cues:
        return []
    ordered = sorted(
        (dict(c) for c in cues if str(c.get("text") or "").strip()),
        key=lambda c: (float(c.get("start_sec") or 0.0), float(c.get("end_sec") or 0.0)),
    )
    out: list[dict[str, Any]] = []
    for item in ordered:
        st = round(max(0.0, float(item.get("start_sec") or 0.0)), 2)
        ed = round(max(st + 0.05, float(item.get("end_sec") or st + 0.05)), 2)
        if out and st < float(out[-1]["end_sec"]):
            prev_st = float(out[-1]["start_sec"])
            prev_ed = float(out[-1]["end_sec"])
            if prev_ed - st <= 0.12 and st >= prev_st + 0.05:
                out[-1]["end_sec"] = st
            else:
                mid = round((st + prev_ed) / 2.0, 2)
                if mid >= prev_st + 0.05:
                    out[-1]["end_sec"] = mid
                    st = mid
                else:
                    st = prev_ed
                if ed < st + 0.05:
                    ed = round(st + 0.05, 2)
        item["start_sec"] = st
        item["end_sec"] = ed
        out.append(item)
    return out


def proofread_speech_cues(
    cues: list[dict[str, Any]],
    *,
    brand_name: str = "",
    spu_name: str = "",
    vocabulary: list[str] | None = None,
    adapter: Any | None = None,
) -> list[dict[str, Any]]:
    """Two-step correction: deterministic glossary -> LLM homophone & cross-cue split-word proofread."""
    if not cues:
        return []
    cleaned = apply_glossary_corrections(cues)
    try:
        from app.services.v1_engine.model_adapter import build_adapter

        client = adapter or build_adapter()
    except Exception:
        logger.debug("LLM 校对适配器不可用，保留词典硬纠结果", exc_info=True)
        return cleaned

    vocab = list(dict.fromkeys([*(vocabulary or []), *load_domain_vocabulary()]))
    if brand_name:
        vocab.insert(0, brand_name)
    if spu_name:
        vocab.insert(0, spu_name)
    vocab = [v for v in dict.fromkeys(vocab) if v][:80]

    sys_prompt = (
        "你是短视频口播稿同音错别字与跨句断词精校助手（美妆/护肤电商运营）。\n"
        "输入每行包含行号与说话人 ID（格式：`行号 [spk=说话人]: 文本`）。\n"
        "请完成两类修正：\n"
        "1. **单行纠错**：仅修正明显的同音错别字、品牌名、商品名、达人名和美妆护肤专有名词；\n"
        "2. **跨句断词/吞字归位（重点关注 `[spk=]` 切换处）**：如果某个品牌名、商品名或完整词被 ASR 错误劈到相邻两行（例如上一行尾巴多吞了一个字，下一行开头缺字/变错字，如 `i: 真的爱了三` / `i+1: 层睫毛膏给你们看` 实为 `i: 真的爱了` / `i+1: 三资堂睫毛膏给你们看`），请把被吞的字归回正确那一行并还原完整词！\n"
        "红线：\n"
        "1. 严禁无故增删句子、严禁改写口语表达、严禁润色语序；\n"
        "2. 只返回**确实有修改**的行，未改动行不要返回；若整段无问题，返回 {\"fixes\": []}；\n"
        "3. 专有词表仅用于纠正同音错别字，严禁把口播里本来正确的近义词/形态词强行改写（如不要把「遮瑕液」改成「遮瑕膏」）。\n"
        "严格返回 JSON：{\"fixes\": [{\"i\": 3, \"t\": \"修正后的完整该行文本\"}]}"
    )

    chunk_size = 80
    result = [dict(c) for c in cleaned]
    for offset in range(0, len(result), chunk_size):
        chunk = result[offset : offset + chunk_size]
        lines = [
            f"{i} [spk={str(c.get('speaker') or '?')}]: {str(c.get('text') or '').strip()}"
            for i, c in enumerate(chunk)
            if str(c.get("text") or "").strip()
        ]
        if not lines:
            continue
        user_text = (
            f"品牌：{brand_name or '三资堂/造物者'} | 商品：{spu_name or '美妆护肤'}\n"
            + ("【专有词表】" + "、".join(vocab) + "\n" if vocab else "")
            + "【待校对口播行（格式 行号 [spk=说话人]: 文本）】\n"
            + "\n".join(lines)
        )
        try:
            resp = client.complete_json(
                system_prompt=sys_prompt,
                user_text=user_text,
                images=[],
                max_tokens=4096,
                temperature=0.0,
                reasoning_effort="minimal",
            )
            fixes = resp.get("fixes") if isinstance(resp, dict) else None
            if not isinstance(fixes, list):
                continue
            proposed: dict[int, str] = {}
            for fx in fixes:
                if not isinstance(fx, dict):
                    continue
                try:
                    idx = int(fx.get("i"))
                except (TypeError, ValueError):
                    continue
                new_text = str(fx.get("t") or "").strip()
                if 0 <= idx < len(chunk) and new_text:
                    proposed[idx] = new_text

            accepted_delta: dict[int, tuple[int, int]] = {}
            for idx, new_text in sorted(proposed.items()):
                orig = str(chunk[idx].get("text") or "").strip()
                if not orig or new_text == orig:
                    continue
                ratio = len(new_text) / max(1, len(orig))
                # Pair-aware guard when adjacent lines both changed (cross-boundary word repair)
                adj_pair = False
                for nb in (idx - 1, idx + 1):
                    if nb in proposed and 0 <= nb < len(chunk):
                        nb_orig = str(chunk[nb].get("text") or "").strip()
                        nb_new = proposed[nb]
                        comb_ratio = (len(new_text) + len(nb_new)) / max(1, len(orig) + len(nb_orig))
                        if 0.70 <= comb_ratio <= 1.35:
                            adj_pair = True
                            break
                lo, hi = (0.35, 1.85) if adj_pair else (0.55, 1.45)
                if not (lo <= ratio <= hi):
                    continue
                accepted_delta[idx] = (len(_norm_chars(orig)), len(_norm_chars(new_text)))
                result[offset + idx]["text"] = new_text

            # Proportionally shift shared boundary when adjacent cues transferred characters
            for idx in sorted(accepted_delta):
                if (idx + 1) not in accepted_delta:
                    continue
                a = result[offset + idx]
                b = result[offset + idx + 1]
                st_a, ed_a = float(a.get("start_sec") or 0.0), float(a.get("end_sec") or 0.0)
                st_b, ed_b = float(b.get("start_sec") or ed_a), float(b.get("end_sec") or ed_a)
                if abs(st_b - ed_a) > 0.25 or ed_b <= st_a + 0.2:
                    continue
                old_la, new_la = accepted_delta[idx]
                old_lb, new_lb = accepted_delta[idx + 1]
                if (new_la - old_la) * (new_lb - old_lb) < 0 and (new_la + new_lb) > 0:
                    total_dur = ed_b - st_a
                    new_split = round(st_a + total_dur * (new_la / (new_la + new_lb)), 2)
                    if st_a + 0.2 <= new_split <= ed_b - 0.2:
                        a["end_sec"] = new_split
                        b["start_sec"] = new_split
        except Exception:
            logger.warning("LLM 口播纠错分片失败 (offset=%d)，保留词典硬纠结果", offset, exc_info=True)
            continue

    return _finalize_monotonic_cues(apply_glossary_corrections(result))


def _protected_terms_for_split(brand_name: str, spu_name: str, vocabulary: list[str] | None) -> list[str]:
    terms: set[str] = set()
    for t in [brand_name, spu_name, *(vocabulary or [])]:
        s = _norm_chars(str(t or ""))
        if len(s) >= 2:
            terms.add(s)
    for wrong, right in BUILTIN_HOMOPHONE_FIXES:
        rw = _norm_chars(right)
        if len(rw) >= 2:
            terms.add(rw)
    terms.update({
        "三资堂", "造物者", "睫毛膏", "睫毛打底", "睫毛打底膏", "遮瑕液", "遮瑕膏",
        "三文鱼色", "小蛮腰", "苍蝇腿", "黑眼圈", "眼线笔", "眼线胶笔", "染眉膏",
        "软膜", "泥膜", "眼膜", "小气泡", "拍一发二", "拍一发2", "直播间", "刷头",
    })
    return sorted(terms, key=len, reverse=True)


def _protected_interior_positions(text: str, protected_terms: list[str]) -> set[int]:
    """Return char indices strictly inside any protected term occurrence (do not split there)."""
    blocked: set[int] = set()
    for term in protected_terms:
        start = 0
        while True:
            pos = text.find(term, start)
            if pos < 0:
                break
            for k in range(pos + 1, pos + len(term)):
                blocked.add(k)
            start = pos + 1
    return blocked


def _heuristic_split_text(
    text: str,
    ratios: list[float],
    protected_terms: list[str],
    *,
    min_chars: int = 2,
) -> list[str]:
    """Deterministic semantic-aware text split honoring protected terms & clause boundaries."""
    s = (text or "").strip()
    if not s or not ratios:
        return [s] if s else []
    n = len(s)
    blocked = _protected_interior_positions(s, protected_terms)
    cuts: list[int] = []
    prev_cut = 0
    for r_idx, ratio in enumerate(ratios):
        remaining_parts = len(ratios) - r_idx
        target = int(round(n * max(0.05, min(0.95, ratio))))
        lo = prev_cut + min_chars
        hi = n - remaining_parts * min_chars
        if lo > hi:
            return [s]
        target = max(lo, min(hi, target))
        best_pos = None
        best_cost = 1e9
        for pos in range(lo, hi + 1):
            dist = abs(pos - target)
            if pos in blocked:
                penalty = 100.0
            elif s[pos - 1] in _CLAUSE_BREAK_CHARS:
                penalty = -2.2
            elif s[pos] in _CLAUSE_BREAK_CHARS:
                penalty = 50.0
            elif pos >= 1 and s[pos - 1] in _SOFT_BREAK_AFTER:
                penalty = -0.7
            elif s[pos] in _SOFT_BREAK_BEFORE:
                penalty = -0.8
            else:
                penalty = 0.0
            cost = dist + penalty
            if cost < best_cost:
                best_cost = cost
                best_pos = pos
        if best_pos is None:
            return [s]
        cuts.append(best_pos)
        prev_cut = best_pos

    parts: list[str] = []
    last = 0
    for c in [*cuts, n]:
        seg = s[last:c].strip(" ，,、;；")
        if not seg:
            return [s]
        parts.append(seg)
        last = c
    return parts if all(len(_norm_chars(p)) >= min_chars for p in parts) else [s]


def _has_pause_or_punct_at_word_cut(words: list[dict[str, Any]], cut_t: float, *, min_pause_sec: float = 0.15) -> bool:
    """Return True if a cut boundary lands on punctuation or a clear inter-word pause."""
    prev_w = None
    next_w = None
    for w in words:
        mid = (float(w["s"]) + float(w["e"])) / 2.0
        if mid < cut_t:
            prev_w = w
        elif next_w is None:
            next_w = w
            break
    if prev_w is None or next_w is None:
        return False
    prev_txt = str(prev_w.get("t") or "").strip()
    if prev_txt and prev_txt[-1] in _CLAUSE_BREAK_CHARS:
        return True
    gap = float(next_w["s"]) - float(prev_w["e"])
    return gap >= min_pause_sec


def _heal_straddling_tail_fragments(
    cues: list[dict[str, Any]],
    *,
    silence_gap_sec: float = 1.5,
) -> list[dict[str, Any]]:
    """Heal already-split trailing short fragments before long silence/EOF (e.g. L-Cut tails)."""
    if len(cues) < 2:
        return [dict(c) for c in cues]
    healed: list[dict[str, Any]] = []
    i = 0
    ordered = [dict(c) for c in cues]
    while i < len(ordered):
        cur = ordered[i]
        if i + 1 < len(ordered):
            nxt = ordered[i + 1]
            sa = str(cur.get("speaker") or "").strip()
            sb = str(nxt.get("speaker") or "").strip()
            a_st = float(cur.get("start_sec") or 0.0)
            a_ed = float(cur.get("end_sec") or a_st)
            b_st = float(nxt.get("start_sec") or a_ed)
            b_ed = float(nxt.get("end_sec") or b_st)
            a_txt = str(cur.get("text") or "").strip()
            b_txt = str(nxt.get("text") or "").strip()
            b_dur = b_ed - b_st
            gap_after_b = (float(ordered[i + 2].get("start_sec") or 0.0) - b_ed) if (i + 2 < len(ordered)) else 999.0
            same_spk = bool(sa) and sa != "unknown" and sa == sb
            if (
                same_spk
                and abs(b_st - a_ed) <= 0.05
                and b_dur < 0.90
                and 0 < len(_norm_chars(b_txt)) <= 6
                and (not a_txt or a_txt[-1] not in _STRONG_END_PUNCT)
                and gap_after_b >= silence_gap_sec
            ):
                merged = dict(cur)
                merged["end_sec"] = round(b_ed, 2)
                merged["text"] = a_txt + b_txt
                if isinstance(cur.get("words"), list) and isinstance(nxt.get("words"), list):
                    merged["words"] = [*cur["words"], *nxt["words"]]
                else:
                    merged.pop("words", None)
                healed.append(merged)
                i += 2
                continue
        healed.append(cur)
        i += 1
    return healed


def _split_cue_by_words(
    cue: dict[str, Any],
    cut_times: list[float],
    *,
    min_chars: int = 2,
    min_pause_sec: float = 0.15,
) -> list[dict[str, Any]] | None:
    """Split a cue using word timestamps ONLY when every cut lands on punctuation or a clear pause."""
    words = cue.get("words") or []
    if len(words) < 2 or not cut_times:
        return None
    if any(not _has_pause_or_punct_at_word_cut(words, ct, min_pause_sec=min_pause_sec) for ct in cut_times):
        return None
    buckets: list[list[dict[str, Any]]] = [[] for _ in range(len(cut_times) + 1)]
    for w in words:
        mid = (float(w["s"]) + float(w["e"])) / 2.0
        bi = 0
        while bi < len(cut_times) and mid >= cut_times[bi]:
            bi += 1
        buckets[bi].append(w)
    if any(not b for b in buckets):
        return None
    parts = ["".join(str(w["t"]) for w in b).strip() for b in buckets]
    if any(len(_norm_chars(p)) < min_chars for p in parts):
        return None
    st = float(cue["start_sec"])
    ed = float(cue["end_sec"])
    bounds = [st, *cut_times, ed]
    out: list[dict[str, Any]] = []
    for p, b_words, a, b in zip(parts, buckets, bounds, bounds[1:]):
        item = {k: v for k, v in cue.items() if k != "words"}
        item["start_sec"] = round(a, 2)
        item["end_sec"] = round(b, 2)
        item["text"] = p
        item["words"] = b_words
        out.append(item)
    return out


def decode_audio_16k_mono(audio_path: Path | None, *, max_sec: float = 1800.0) -> np.ndarray | None:
    """Decode audio/video to 16kHz mono float32 PCM once (reuses persona_registry helper)."""
    if audio_path is None or not Path(audio_path).is_file():
        return None
    try:
        from app.services.v1_engine import persona_registry

        return persona_registry._decode_audio_16k_mono(Path(audio_path), max_sec=max_sec)
    except Exception:
        logger.warning("解码音频失败，跳过声学端点收缩: %s", audio_path, exc_info=True)
        return None


def _vocal_bandpass_rms_10ms(pcm16k: np.ndarray, sample_rate: int = _AUDIO_SR) -> tuple[np.ndarray, float]:
    """Compute 10ms short-time RMS envelope after a lightweight 300Hz-3400Hz FFT vocal bandpass."""
    arr = np.asarray(pcm16k, dtype=np.float32).ravel()
    if arr.size < _RMS_FRAME_SAMPLES:
        return np.zeros(0, dtype=np.float32), 0.008
    freqs = np.fft.rfftfreq(arr.size, d=1.0 / float(sample_rate))
    spec = np.fft.rfft(arr)
    mask = (freqs >= 300.0) & (freqs <= 3400.0)
    bp = np.fft.irfft(spec * mask, n=arr.size).astype(np.float32)
    win = max(1, int(round(sample_rate * _RMS_FRAME_SEC)))
    n_frames = bp.size // win
    if n_frames <= 0:
        return np.zeros(0, dtype=np.float32), 0.008
    shaped = bp[: n_frames * win].reshape(n_frames, win)
    rms = np.sqrt(np.mean(shaped * shaped, axis=1))
    noise_floor = float(np.percentile(rms, 15))
    p90 = float(np.percentile(rms, 90))
    vad_thresh = max(0.008, noise_floor * 3.0, p90 * 0.08)
    return rms, vad_thresh


def tighten_cue_boundaries_with_audio(
    cues: list[dict[str, Any]],
    *,
    audio_path: Path | None = None,
    pcm16k: np.ndarray | None = None,
    sample_rate: int = _AUDIO_SR,
    rms_envelope: np.ndarray | None = None,
    vad_thresh: float | None = None,
    max_trailing_scan_sec: float = 0.55,
    trailing_pad_sec: float = 0.06,
    max_leading_scan_sec: float = 0.25,
    leading_pad_sec: float = 0.03,
    min_cue_sec: float = 0.15,
) -> list[dict[str, Any]]:
    """Tighten ASR cue endpoints using a 300-3400Hz vocal bandpass 10ms RMS envelope.

    Trailing lag is kept within ~0.06-0.10s of the last real vocal energy frame.
    """
    if not cues:
        return []
    rms = rms_envelope
    thresh = vad_thresh
    if rms is None or thresh is None:
        pcm = pcm16k if pcm16k is not None else decode_audio_16k_mono(audio_path)
        if pcm is None or pcm.size == 0:
            return [dict(c) for c in cues]
        rms, thresh = _vocal_bandpass_rms_10ms(pcm, sample_rate=sample_rate)
    if rms.size == 0:
        return [dict(c) for c in cues]

    n_frames = int(rms.size)
    ordered = [dict(c) for c in cues]
    ordered.sort(key=lambda c: (float(c.get("start_sec") or 0.0), float(c.get("end_sec") or 0.0)))
    max_dur = n_frames * _RMS_FRAME_SEC

    for i, cue in enumerate(ordered):
        if cue.get("suppressed_bgm") or cue.get("origin") == "screen_recovered":
            continue
        cs = max(0.0, float(cue.get("start_sec") or 0.0))
        ce = min(max_dur, max(cs, float(cue.get("end_sec") or cs)))
        if ce - cs <= min_cue_sec:
            continue
        prev_end = float(ordered[i - 1].get("end_sec") or 0.0) if i > 0 else 0.0
        next_start = float(ordered[i + 1].get("start_sec") or 1e9) if (i + 1 < len(ordered)) else 1e9

        new_start, new_end = cs, ce

        # 1. Trailing silence shrink (core): scan [max(cs + min_cue_sec, ce - 0.55), ce] backward
        scan_lo_t = max(cs + min_cue_sec, ce - max_trailing_scan_sec)
        f_lo = max(0, min(n_frames - 1, int(scan_lo_t / _RMS_FRAME_SEC)))
        f_hi = max(f_lo, min(n_frames - 1, int(ce / _RMS_FRAME_SEC) - 1))
        tail_active = None
        for idx in range(f_hi, f_lo - 1, -1):
            if float(rms[idx]) >= float(thresh):
                tail_active = idx
                break
        if tail_active is not None:
            t_real_end = (tail_active + 1) * _RMS_FRAME_SEC
            cand_end = min(ce, t_real_end + trailing_pad_sec)
            cand_end = max(cs + min_cue_sec, prev_end + 0.05 if i > 0 and prev_end > cs else cs + min_cue_sec, cand_end)
            cand_end = min(cand_end, next_start) if next_start >= cs + min_cue_sec else cand_end
            new_end = min(ce, max(cs + min_cue_sec, cand_end))

        # 2. Leading silence shrink (symmetric): scan [cs, min(new_end - min_cue_sec, cs + 0.25)]
        lead_hi_t = min(new_end - min_cue_sec, cs + max_leading_scan_sec)
        if lead_hi_t > cs + _RMS_FRAME_SEC:
            lf_lo = max(0, min(n_frames - 1, int(cs / _RMS_FRAME_SEC)))
            lf_hi = max(lf_lo, min(n_frames - 1, int(lead_hi_t / _RMS_FRAME_SEC)))
            lead_active = None
            for idx in range(lf_lo, lf_hi + 1):
                if float(rms[idx]) >= float(thresh):
                    lead_active = idx
                    break
            if lead_active is not None and lead_active > lf_lo:
                t_real_start = lead_active * _RMS_FRAME_SEC
                cand_start = max(cs, prev_end, t_real_start - leading_pad_sec)
                if new_end - cand_start >= min_cue_sec:
                    new_start = cand_start

        cue["start_sec"] = round(new_start, 2)
        cue["end_sec"] = round(max(new_start + 0.05, new_end), 2)

    return _finalize_monotonic_cues(ordered)


def _find_energy_valley_near_cut(
    rms: np.ndarray | None,
    cut_sec: float,
    cue_start: float,
    cue_end: float,
    *,
    window_sec: float = 0.25,
    vad_thresh: float = 0.008,
) -> tuple[float, bool]:
    """Find the lowest 300-3400Hz energy valley in `cut_sec ± window_sec`.

    Returns `(t_valley, is_deep_valley)`.
    """
    if rms is None or rms.size < 3:
        return round(cut_sec, 2), False
    lo_t = max(cue_start + 0.15, cut_sec - window_sec)
    hi_t = min(cue_end - 0.15, cut_sec + window_sec)
    if hi_t <= lo_t + 0.02:
        return round(cut_sec, 2), False
    f_lo = max(0, min(int(rms.size) - 1, int(lo_t / _RMS_FRAME_SEC)))
    f_hi = max(f_lo + 1, min(int(rms.size), int(hi_t / _RMS_FRAME_SEC) + 1))
    seg = rms[f_lo:f_hi]
    if seg.size == 0:
        return round(cut_sec, 2), False
    if seg.size >= 3:
        smooth = np.convolve(np.pad(seg, 1, mode="edge"), np.array([1 / 3, 1 / 3, 1 / 3], dtype=np.float32), mode="valid")
    else:
        smooth = seg
    best_rel = int(np.argmin(smooth))
    best_val = float(smooth[best_rel])
    t_val = (f_lo + best_rel + 0.5) * _RMS_FRAME_SEC
    t_val = max(cue_start + 0.15, min(cue_end - 0.15, t_val))
    return round(t_val, 2), best_val < vad_thresh


def _compute_dominant_speakers(
    shots: list[dict[str, Any]],
    cues: list[dict[str, Any]],
) -> dict[int, str]:
    """Compute dominant speaker ID per shot, strongly preferring non-boundary cues."""
    inner_dur: dict[int, dict[str, float]] = {int(s["index"]): {} for s in shots}
    all_dur: dict[int, dict[str, float]] = {int(s["index"]): {} for s in shots}
    for cue in cues:
        if cue.get("suppressed_bgm"):
            continue
        spk = str(cue.get("speaker") or "").strip()
        if not spk or spk == "unknown":
            continue
        if not str(cue.get("text") or "").strip():
            continue
        cs = float(cue.get("start_sec") or 0.0)
        ce = max(cs + 0.05, float(cue.get("end_sec") or cs))
        cdur = max(0.05, ce - cs)
        for s in shots:
            ix = int(s["index"])
            ss = float(s["start_sec"])
            se = float(s["end_sec"])
            ov = min(ce, se) - max(cs, ss)
            if ov <= 0.0:
                continue
            all_dur[ix][spk] = all_dur[ix].get(spk, 0.0) + ov
            if (ov / cdur) >= 0.70:
                inner_dur[ix][spk] = inner_dur[ix].get(spk, 0.0) + ov

    dom: dict[int, str] = {}
    for s in shots:
        ix = int(s["index"])
        bucket = inner_dur[ix] if inner_dur[ix] else all_dur[ix]
        if bucket:
            dom[ix] = max(bucket.items(), key=lambda kv: kv[1])[0]
    return dom


def _heal_tiny_right_fragment(
    cues: list[dict[str, Any]],
    cut_secs: list[float],
    *,
    max_frag_chars: int = 3,
    max_gap_sec: float = 0.20,
) -> list[dict[str, Any]]:
    """Merge a tiny right-side split fragment (e.g. '你们') into the immediate next same-speaker cue ('来就来吧')."""
    if len(cues) < 2:
        return cues
    out: list[dict[str, Any]] = []
    i = 0
    while i < len(cues):
        cur = dict(cues[i])
        if cur.get("_from_split") and i + 1 < len(cues):
            nxt = cues[i + 1]
            sa = str(cur.get("speaker") or "").strip()
            sb = str(nxt.get("speaker") or "").strip()
            a_txt = str(cur.get("text") or "").strip()
            b_txt = str(nxt.get("text") or "").strip()
            a_st = float(cur.get("start_sec") or 0.0)
            a_ed = float(cur.get("end_sec") or a_st)
            b_st = float(nxt.get("start_sec") or a_ed)
            b_ed = float(nxt.get("end_sec") or b_st)
            crosses_cut = any(a_ed - 0.05 < ct < b_st + 0.05 for ct in cut_secs)
            same_spk = bool(sa) and sa != "unknown" and sa == sb
            if (
                same_spk
                and not crosses_cut
                and 0 < len(_norm_chars(a_txt)) <= max_frag_chars
                and (not a_txt or a_txt[-1] not in _STRONG_END_PUNCT)
                and (b_st - a_ed) <= max_gap_sec
            ):
                merged = dict(nxt)
                merged["start_sec"] = round(a_st, 2)
                merged["end_sec"] = round(b_ed, 2)
                merged["text"] = a_txt + b_txt
                merged.pop("_from_split", None)
                out.append(merged)
                i += 2
                continue
        cur.pop("_from_split", None)
        out.append(cur)
        i += 1
    return out


def align_cues_to_shots(
    cues: list[dict[str, Any]],
    shots: list[dict[str, Any]],
    *,
    brand_name: str = "",
    spu_name: str = "",
    vocabulary: list[str] | None = None,
    adapter: Any | None = None,
    audio_path: Path | None = None,
    pcm16k: np.ndarray | None = None,
    min_side_sec: float = 0.40,
    glued_min_side_sec: float = 0.25,
    min_side_chars: int = 2,
    speaker_snap_sec: float = 0.45,
    silence_gap_sec: float = 1.5,
) -> list[dict[str, Any]]:
    """Tighten endpoints with 300-3400Hz audio energy, heal split L-Cut tails, anchor speakers, & split glued cues."""
    if not cues:
        return []

    # Decode audio once for both endpoint tightening and cross-cut energy valley splitting
    rms: np.ndarray | None = None
    vad_thresh = 0.008
    pcm = pcm16k if pcm16k is not None else decode_audio_16k_mono(audio_path)
    if pcm is not None and pcm.size > 0:
        rms, vad_thresh = _vocal_bandpass_rms_10ms(pcm)

    tightened = (
        tighten_cue_boundaries_with_audio(cues, rms_envelope=rms, vad_thresh=vad_thresh)
        if rms is not None and rms.size > 0
        else _finalize_monotonic_cues(cues)
    )
    out = _heal_straddling_tail_fragments(tightened, silence_gap_sec=silence_gap_sec)
    if len(shots) < 2:
        return _finalize_monotonic_cues(out)

    cut_secs = sorted(float(s["end_sec"]) for s in shots[:-1] if float(s.get("end_sec", 0.0)) > 0.0)
    if not cut_secs:
        return _finalize_monotonic_cues(out)

    # Pass 1: Snap speaker-change boundaries to nearby physical shot cuts
    for i in range(len(out) - 1):
        a, b = out[i], out[i + 1]
        sa = str(a.get("speaker") or "").strip()
        sb = str(b.get("speaker") or "").strip()
        if not sa or not sb or sa == "unknown" or sb == "unknown" or sa == sb:
            continue
        ed_a, st_b = float(a["end_sec"]), float(b["start_sec"])
        if abs(st_b - ed_a) > 0.25:
            continue
        boundary = (ed_a + st_b) / 2.0
        nearest = min(cut_secs, key=lambda t: abs(t - boundary))
        if abs(nearest - boundary) <= speaker_snap_sec:
            if nearest - float(a["start_sec"]) >= 0.25 and float(b["end_sec"]) - nearest >= 0.25:
                a["end_sec"] = round(nearest, 2)
                b["start_sec"] = round(nearest, 2)

    dom_speakers = _compute_dominant_speakers(shots, out)

    def _adjacent_shots_for_cut(cut_t: float) -> tuple[dict[str, Any] | None, dict[str, Any] | None]:
        for s_prev, s_next in zip(shots, shots[1:]):
            if abs(float(s_prev["end_sec"]) - cut_t) <= 0.02:
                return s_prev, s_next
        return None, None

    # Pass 2: Identify straddling cues eligible for splitting (protecting L-Cut/J-Cut silence & short tails)
    protected_terms = _protected_terms_for_split(brand_name, spu_name, vocabulary)
    final_cues: list[dict[str, Any] | None] = [None] * len(out)
    pending_llm: list[dict[str, Any]] = []

    for idx, cue in enumerate(out):
        if cue.get("suppressed_bgm") or cue.get("origin") == "screen_recovered":
            final_cues[idx] = cue
            continue
        text = str(cue.get("text") or "").strip()
        cs, ce = float(cue["start_sec"]), float(cue["end_sec"])
        dur = ce - cs
        n_chars = len(_norm_chars(text))
        words = cue.get("words") if isinstance(cue.get("words"), list) else []
        eff_min_side = glued_min_side_sec if not words else min_side_sec
        if not text or dur <= eff_min_side * 2 or n_chars < min_side_chars * 2:
            final_cues[idx] = cue
            continue

        prev_gap = (cs - float(out[idx - 1]["end_sec"])) if idx > 0 else 0.0
        next_gap = (float(out[idx + 1]["start_sec"]) - ce) if (idx + 1 < len(out)) else 0.0

        raw_inside = [t for t in cut_secs if cs + eff_min_side <= t <= ce - eff_min_side]
        if not raw_inside:
            final_cues[idx] = cue
            continue

        valid_cuts: list[float] = []
        split_times: list[float] = []
        has_deep_valley = False
        last_t = cs
        for cand_t in raw_inside:
            piece_dur = cand_t - last_t
            rem_dur = ce - cand_t
            left_ratio = (cand_t - cs) / dur
            right_ratio = (ce - cand_t) / dur
            est_left = n_chars * (piece_dur / dur)
            est_rem = n_chars * (rem_dur / dur)
            # Guard 1: Protect L-Cut / J-Cut spillover into long silence/BGM shots
            if next_gap >= silence_gap_sec and (rem_dur < 1.0 or right_ratio < 0.45):
                continue
            if prev_gap >= silence_gap_sec and (piece_dur < 1.0 or left_ratio < 0.45):
                continue
            # Guard 2: Skip unbalanced short spillover unless anchored by explicit word pause/punctuation
            has_boundary = bool(words) and _has_pause_or_punct_at_word_cut(words, cand_t)
            if min(left_ratio, right_ratio) < 0.25 and not has_boundary:
                continue
            if piece_dur >= eff_min_side and est_left >= min_side_chars and rem_dur >= eff_min_side and est_rem >= min_side_chars:
                valid_cuts.append(cand_t)
                if not words and rms is not None and rms.size > 0:
                    t_val, is_deep = _find_energy_valley_near_cut(rms, cand_t, cs, ce, vad_thresh=vad_thresh)
                    # Keep valley timestamp strictly inside the cue and away from edges
                    if t_val - last_t >= eff_min_side and ce - t_val >= eff_min_side:
                        split_times.append(t_val)
                        has_deep_valley = has_deep_valley or is_deep
                    else:
                        split_times.append(cand_t)
                else:
                    split_times.append(cand_t)
                last_t = cand_t

        if not valid_cuts:
            final_cues[idx] = cue
            continue

        word_split = _split_cue_by_words(cue, valid_cuts, min_chars=min_side_chars)
        if word_split is not None:
            final_cues[idx] = {"_multi": word_split}
            continue

        # Speaker metadata for cut context
        spk_switch = False
        if len(valid_cuts) == 1:
            sp_prev, sp_next = _adjacent_shots_for_cut(valid_cuts[0])
            if sp_prev is not None and sp_next is not None:
                dp = dom_speakers.get(int(sp_prev["index"]))
                dn = dom_speakers.get(int(sp_next["index"]))
                spk_switch = bool(dp and dn and dp != dn)

        # For short unpunctuated cues require an acoustic, speaker or product boundary.
        # Ordinary single clauses remain intact without a model call.
        has_internal_punct = any(ch in _CLAUSE_BREAK_CHARS for ch in text[:-1])
        is_glued_no_words = (
            (not words)
            and (has_deep_valley or spk_switch)
            and any((ct - cs) >= glued_min_side_sec and (ce - ct) >= glued_min_side_sec for ct in valid_cuts)
        )
        # A complete brand + product followed by a new phrase is also a reliable
        # boundary when the visual cut agrees with its estimated speech position.
        product = _norm_chars((brand_name or "") + (spu_name or ""))
        product_boundary = (
            bool(brand_name and spu_name and adapter and not words and len(valid_cuts) == 1)
            and _norm_chars(text).startswith(product)
            and n_chars - len(product) >= min_side_chars
            and abs((valid_cuts[0] - cs) / dur - len(product) / n_chars) <= 0.15
        )
        if not has_internal_punct and n_chars < 14 and not is_glued_no_words and not product_boundary:
            final_cues[idx] = cue
            continue

        ratios = [round((t - cs) / dur, 3) for t in split_times]
        pending_llm.append({
            "idx": idx,
            "cue": cue,
            "text": text,
            "cuts": split_times,
            "raw_cuts": valid_cuts,
            "ratios": ratios,
            "prev_text": str(out[idx - 1].get("text") or "").strip() if idx > 0 else "",
            "next_text": str(out[idx + 1].get("text") or "").strip() if idx + 1 < len(out) else "",
            "has_deep_valley": has_deep_valley,
            "is_glued_no_words": is_glued_no_words,
            "speaker_switch_at_cut": spk_switch,
        })

    # Pass 3: Single batched LLM semantic split call with explicit keep_whole default
    llm_splits: dict[int, list[str]] = {}
    llm_keep_whole: set[int] = set()
    if pending_llm:
        client = adapter
        if client is None:
            try:
                from app.services.v1_engine.model_adapter import build_adapter

                client = build_adapter()
            except Exception:
                client = None

        if client is not None:
            split_sys = (
                "你是短视频口播跨镜头切点智能拆句助手。\n"
                "下面每条口播横跨了相邻物理镜头切点，`ratios` 是按声学谷值/时间比例计算的切分位置（如 [0.48] 表示大约在 48% 处拆成 2 段）。\n"
                "每项还可能附带 `prev_text`（前一句）、`next_text`（后一句）、`has_acoustic_valley`（切点附近是否有停顿谷值）、`speaker_switch`（切点两侧是否换说话人）。\n"
                "规则：\n"
                "1. **默认倾向保持整句不拆**（返回仅含原文的单元素数组 `\"parts\": [原文]`，系统会自动按说话人锚定归属主镜头）；\n"
                "2. **仅当**切点明确落在**两个独立完整分句之间**，或 ASR 把下一句开头粘连到了上一句末尾（如 `text=\"来来里边请你们\"` 且 `next_text=\"来就来吧\"` → 拆为 `[\"来来里边请\", \"你们\"]`；`text=\"真的爱了 | 三资堂的睫毛膏\"`）时才拆开；\n"
                "3. 若切点落在**单个完整动宾/主谓/修饰短语中间**（如「真的挑不出 | 其他缺点了」「就可以 | 用用它哦」「而且性价比 | 非常的高」），必须**保持整句不拆**，返回 `\"parts\": [原文]`；\n"
                "4. **严禁**把完整专有名词/品牌名/商品名/固定词劈开（如「三资堂」「睫毛膏」「遮瑕液」「三文鱼色」「特别适合新手」）；\n"
                "5. **严禁增删、改写、调换任何字词**，所有片段按顺序拼接后的有效字符必须与原文 100% 完全一致！\n"
                "6. 若选择拆分，每段至少 2 个有效字。\n"
                '严格返回 JSON：{"splits": [{"id": 0, "parts": ["左半句", "右半句"]}]}'
            )
            payload_items = [
                {
                    "id": i,
                    "text": p["text"],
                    "ratios": p["ratios"],
                    **({"prev_text": p["prev_text"]} if p["prev_text"] else {}),
                    **({"next_text": p["next_text"]} if p["next_text"] else {}),
                    **({"has_acoustic_valley": True} if p["has_deep_valley"] else {}),
                    **({"speaker_switch": True} if p["speaker_switch_at_cut"] else {}),
                }
                for i, p in enumerate(pending_llm)
            ]
            split_user = (
                (f"保护词（禁止从中间劈开）：{'、'.join(protected_terms[:30])}\n" if protected_terms else "")
                + json.dumps(payload_items, ensure_ascii=False)
            )
            try:
                resp = client.complete_json(
                    system_prompt=split_sys,
                    user_text=split_user,
                    images=[],
                    max_tokens=4096,
                    temperature=0.0,
                    reasoning_effort="minimal",
                )
                for row in (resp.get("splits") if isinstance(resp, dict) else None) or []:
                    if not isinstance(row, dict):
                        continue
                    try:
                        pid = int(row.get("id"))
                    except (TypeError, ValueError):
                        continue
                    parts = row.get("parts")
                    if not (0 <= pid < len(pending_llm)) or not isinstance(parts, list):
                        continue
                    item = pending_llm[pid]
                    clean_parts = [str(x or "").strip() for x in parts if str(x or "").strip()]
                    if len(clean_parts) == 1 and _norm_chars(clean_parts[0]) == _norm_chars(item["text"]):
                        llm_keep_whole.add(pid)
                        continue
                    if (
                        len(clean_parts) == len(item["cuts"]) + 1
                        and all(len(_norm_chars(p)) >= min_side_chars for p in clean_parts)
                        and _norm_chars("".join(clean_parts)) == _norm_chars(item["text"])
                    ):
                        llm_splits[pid] = clean_parts
            except Exception:
                logger.warning("LLM 跨镜口播语义拆句失败，自动切换为词边界规则兜底", exc_info=True)

        for pid, item in enumerate(pending_llm):
            cue = item["cue"]
            if pid in llm_keep_whole:
                final_cues[item["idx"]] = cue
                continue
            if pid in llm_splits:
                parts = llm_splits[pid]
            else:
                txt = item["text"]
                has_clause_punct = any(ch in _CLAUSE_BREAK_CHARS for ch in txt[:-1])
                allow_valley_heuristic = bool(item.get("has_deep_valley") and item.get("is_glued_no_words") and len(_norm_chars(txt)) >= 4)
                if not has_clause_punct and len(_norm_chars(txt)) < 14 and not allow_valley_heuristic:
                    final_cues[item["idx"]] = cue
                    continue
                parts = _heuristic_split_text(
                    txt, item["ratios"], protected_terms, min_chars=min_side_chars,
                )
            if len(parts) != len(item["cuts"]) + 1:
                final_cues[item["idx"]] = cue
                continue
            bounds = [float(cue["start_sec"]), *item["cuts"], float(cue["end_sec"])]
            raw_cuts = item.get("raw_cuts") or item["cuts"]
            split_rows: list[dict[str, Any]] = []
            for p_idx, (p_text, a, b) in enumerate(zip(parts, bounds, bounds[1:])):
                nc = {k: v for k, v in cue.items() if k != "words"}
                # Ensure each split piece cleanly sits on its intended side of the physical cut
                if p_idx == 0 and raw_cuts:
                    ct = float(raw_cuts[0])
                    if a < ct < b:
                        b = ct
                elif p_idx == len(parts) - 1 and raw_cuts:
                    ct = float(raw_cuts[-1])
                    if a < ct < b:
                        a = ct
                nc["start_sec"] = round(a, 2)
                nc["end_sec"] = round(max(a + 0.05, b), 2)
                nc["text"] = p_text
                if p_idx == len(parts) - 1:
                    nc["_from_split"] = True
                split_rows.append(nc)
            final_cues[item["idx"]] = {"_multi": split_rows}

    flattened: list[dict[str, Any]] = []
    for entry in final_cues:
        if entry is None:
            continue
        if "_multi" in entry:
            flattened.extend(entry["_multi"])
        else:
            flattened.append(entry)

    # Heal tiny right-side split fragments (e.g. "你们" + "来就来吧" -> "你们来就来吧")
    flattened = _heal_tiny_right_fragment(flattened, cut_secs)
    flattened = _finalize_monotonic_cues(flattened)

    # Pass 4: Speaker-consistency boundary snap for remaining cross-cut un-split cues
    dom_after = _compute_dominant_speakers(shots, flattened)
    for cue in flattened:
        if cue.get("suppressed_bgm") or cue.get("origin") == "screen_recovered":
            continue
        cue_spk = str(cue.get("speaker") or "").strip()
        if not cue_spk or cue_spk == "unknown":
            continue
        cs = float(cue["start_sec"])
        ce = float(cue["end_sec"])
        for s_prev, s_next in zip(shots, shots[1:]):
            cut_t = float(s_prev["end_sec"])
            if not (cs < cut_t < ce):
                continue
            p_ix, n_ix = int(s_prev["index"]), int(s_next["index"])
            dp = dom_after.get(p_ix)
            dn = dom_after.get(n_ix)
            ov_p = cut_t - max(cs, float(s_prev["start_sec"]))
            ov_n = min(ce, float(s_next["end_sec"])) - cut_t
            if cue_spk == dp and dn and cue_spk != dn and ov_p >= 0.20:
                cue["end_sec"] = round(cut_t, 2)
                break
            if cue_spk == dn and dp and cue_spk != dp and ov_n >= 0.20:
                cue["start_sec"] = round(cut_t, 2)
                break

    result = _finalize_monotonic_cues(flattened)
    if rms is not None and rms.size > 0:
        result = tighten_cue_boundaries_with_audio(result, rms_envelope=rms, vad_thresh=vad_thresh)
    return result


def realign_cached_source_cues(
    work_dir: Path,
    shots: list[dict[str, Any]],
    *,
    brand_name: str = "",
    spu_name: str = "",
    vocabulary: list[str] | None = None,
    adapter: Any | None = None,
    audio_path: Path | None = None,
    run_proofread: bool = True,
) -> tuple[list[dict[str, Any]], bool]:
    """Upgrade cached speech_cues.json with cross-cue proofreading and shot-cut alignment."""
    raw_cues = load_base_speech_cues(work_dir)
    if not raw_cues:
        return [], False
    updated = raw_cues
    if run_proofread:
        updated = proofread_speech_cues(
            updated, brand_name=brand_name, spu_name=spu_name, vocabulary=vocabulary, adapter=adapter,
        )
    aligned = align_cues_to_shots(
        updated, shots, brand_name=brand_name, spu_name=spu_name, vocabulary=vocabulary,
        adapter=adapter, audio_path=audio_path,
    )
    cuts_sha = _cuts_sha_for_shots(shots)
    _save_cache(
        work_dir, aligned, "mediakit-asr",
        corrected=True, aligned=True, cuts_sha=cuts_sha,
        align_version=ALIGN_VERSION, base_cues=updated,
    )
    changed = (
        len(aligned) != len(raw_cues)
        or any(
            str(a.get("text") or "") != str(b.get("text") or "")
            or abs(float(a.get("start_sec") or 0) - float(b.get("start_sec") or 0)) > 0.02
            or abs(float(a.get("end_sec") or 0) - float(b.get("end_sec") or 0)) > 0.02
            for a, b in zip(aligned, raw_cues)
        )
    )
    return aligned, changed


def apply_visual_fixes_to_cache(
    work_dir: Path,
    cues: list[dict[str, Any]],
    visual_fixes: list[dict[str, Any]] | list[tuple[str, str]],
) -> list[dict[str, Any]]:
    """Apply Stage B-1 visual subtitle typo corrections and persist v4 cache."""
    pairs: list[tuple[str, str]] = []
    for item in visual_fixes or []:
        if isinstance(item, dict):
            w = str(item.get("wrong") or "").strip()
            r = str(item.get("right") or "").strip()
        elif isinstance(item, (list, tuple)) and len(item) == 2:
            w = str(item[0] or "").strip()
            r = str(item[1] or "").strip()
        else:
            continue
        if w and r and w != r and 0.5 <= (len(r) / max(1, len(w))) <= 2.0:
            pairs.append((w, r))
    if not pairs or not cues:
        return cues
    updated = apply_glossary_corrections(cues, extra_fixes=pairs)
    changed = any(str(a.get("text") or "") != str(b.get("text") or "") for a, b in zip(cues, updated))
    if changed:
        prev_aligned = False
        prev_cuts_sha = ""
        prev_align_ver = 0
        prev_base: list[dict[str, Any]] | None = None
        try:
            cache_file = work_dir / "speech_cues.json"
            if cache_file.is_file():
                meta = json.loads(cache_file.read_text(encoding="utf-8"))
                if isinstance(meta, dict):
                    prev_aligned = bool(meta.get("aligned"))
                    prev_cuts_sha = str(meta.get("cuts_sha") or "")
                    prev_align_ver = int(meta.get("align_version") or 0)
                    if isinstance(meta.get("base_cues"), list):
                        prev_base = apply_glossary_corrections(meta["base_cues"], extra_fixes=pairs)
        except Exception:
            pass
        _save_cache(
            work_dir, updated, "mediakit-asr",
            corrected=True, aligned=prev_aligned, cuts_sha=prev_cuts_sha,
            align_version=prev_align_ver, base_cues=prev_base,
        )
        logger.info("已根据画面硬字幕校准口播错别字: pairs=%s", pairs)
    return updated


def load_base_speech_cues(work_dir: Path) -> list[dict[str, Any]]:
    """Return pre-split base cues if stored, otherwise fall back to cues."""
    path = work_dir / "speech_cues.json"
    if not path.is_file():
        return []
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
        if isinstance(data, dict) and isinstance(data.get("base_cues"), list) and data["base_cues"]:
            return data["base_cues"]
    except (OSError, ValueError):
        pass
    return load_speech_cues(work_dir)


def load_speech_cues(work_dir: Path, *, allow_legacy_empty: bool = True) -> list[dict[str, Any]]:
    """Read cached speech cues if present. Returns [] if missing or unreadable."""
    path = work_dir / "speech_cues.json"
    if not path.is_file():
        return []
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
        if isinstance(data, dict) and int(data.get("version") or 0) >= 2:
            cues = data.get("cues")
            return cues if isinstance(cues, list) else []
        if isinstance(data, list):
            if not data and not allow_legacy_empty:
                return []
            return data
        return []
    except (OSError, ValueError):
        return []


def _has_v2_cache(work_dir: Path) -> bool:
    path = work_dir / "speech_cues.json"
    if not path.is_file():
        return False
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
        return isinstance(data, dict) and int(data.get("version") or 0) >= 2
    except (OSError, ValueError):
        return False


def is_aligned_for_shots(work_dir: Path, shots: list[dict[str, Any]]) -> bool:
    path = work_dir / "speech_cues.json"
    if not path.is_file():
        return False
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
        return (
            isinstance(data, dict)
            and bool(data.get("aligned"))
            and int(data.get("align_version") or 0) >= ALIGN_VERSION
            and str(data.get("cuts_sha") or "") == _cuts_sha_for_shots(shots)
        )
    except (OSError, ValueError):
        return False


def _save_cache(
    work_dir: Path,
    cues: list[dict[str, Any]],
    engine: str,
    *,
    corrected: bool = True,
    aligned: bool = False,
    cuts_sha: str = "",
    align_version: int = 0,
    base_cues: list[dict[str, Any]] | None = None,
) -> None:
    cache = work_dir / "speech_cues.json"
    cache.parent.mkdir(parents=True, exist_ok=True)
    payload: dict[str, Any] = {
        "version": CACHE_VERSION,
        "engine": engine,
        "corrected": corrected,
        "aligned": aligned,
        "align_version": int(align_version if align_version else (ALIGN_VERSION if aligned else 0)),
        "cuts_sha": cuts_sha,
        "cues": cues,
    }
    if base_cues is not None:
        payload["base_cues"] = base_cues
    cache.write_text(
        json.dumps(payload, ensure_ascii=False, indent=2),
        encoding="utf-8",
    )


def extract_speech_cues(
    source_path: Path,
    work_dir: Path,
    info: dict[str, Any],
    *,
    brand_name: str = "",
    spu_name: str = "",
    vocabulary: list[str] | None = None,
    adapter: Any | None = None,
) -> list[dict[str, Any]]:
    """Extract timestamped speech cues with speaker IDs using Volcengine AI MediaKit ASR
    and automatically apply glossary + lightweight LLM homophone proofreading.
    """
    if not info.get("has_audio"):
        _save_cache(work_dir, [], "no-audio", corrected=True)
        return []

    if _has_v2_cache(work_dir):
        cached_raw = json.loads((work_dir / "speech_cues.json").read_text(encoding="utf-8"))
        cues = cached_raw.get("cues") if isinstance(cached_raw, dict) else []
        if isinstance(cues, list) and not cached_raw.get("corrected"):
            cues = proofread_speech_cues(
                cues, brand_name=brand_name, spu_name=spu_name, vocabulary=vocabulary, adapter=adapter,
            )
            _save_cache(work_dir, cues, str(cached_raw.get("engine") or "mediakit-asr"), corrected=True)
        return cues if isinstance(cues, list) else []

    legacy_cues = load_speech_cues(work_dir, allow_legacy_empty=False)
    if legacy_cues:
        corrected = proofread_speech_cues(
            legacy_cues, brand_name=brand_name, spu_name=spu_name, vocabulary=vocabulary, adapter=adapter,
        )
        _save_cache(work_dir, corrected, "legacy-corrected", corrected=True)
        return corrected

    mk_cfg = get_mediakit_config()
    if not mk_cfg.api_key:
        logger.info("未配置 AI MediaKit 密钥，跳过云端 ASR（保留视觉字幕驱动）")
        return []

    audio_path = work_dir / "_asr_16k.m4a"
    try:
        from app.services.clip_engine import _run, _tool
        from app.services.v1_engine.mediakit_client import MediaKitClient

        _run([
            _tool("ffmpeg"), "-hide_banner", "-v", "error", "-nostdin", "-y",
            "-i", str(source_path.resolve()),
            "-vn", "-ac", "1", "-ar", "16000", "-c:a", "aac", "-b:a", "128k",
            str(audio_path),
        ])
        if not audio_path.is_file() or not audio_path.stat().st_size:
            logger.warning("提取待识别音轨为空：%s", source_path.name)
            return []

        logger.info("启动 AI MediaKit 云端 ASR: file=%s audio_kb=%.1f", source_path.name, audio_path.stat().st_size / 1024.0)
        cues = MediaKitClient(mk_cfg).transcribe_local_audio(
            audio_path,
            language="cmn-Hans-CN",
            content_type="speech",
            enable_speaker_info=True,
            enable_confidence=True,
            poll_interval=3.0,
            timeout_sec=300.0,
        )
        cues = proofread_speech_cues(
            cues, brand_name=brand_name, spu_name=spu_name, vocabulary=vocabulary, adapter=adapter,
        )
        _save_cache(work_dir, cues, "mediakit-asr", corrected=True)
        speakers = sorted({str(c.get("speaker") or "") for c in cues if c.get("speaker")})
        logger.info("AI MediaKit ASR 完成: file=%s cues=%d speakers=%s", source_path.name, len(cues), speakers)
        return cues
    except Exception:
        logger.warning("AI MediaKit 云端 ASR 失败，已优雅降级为视觉字幕驱动", exc_info=True)
        return []
    finally:
        audio_path.unlink(missing_ok=True)


def _persist_cues_preserving_meta(work_dir: Path, cues: list[dict[str, Any]], *, fallback_shots: list[dict[str, Any]] | None = None) -> None:
    """Write updated cues back to speech_cues.json preserving existing alignment metadata."""
    cache_file = work_dir / "speech_cues.json"
    prev_aligned = False
    prev_cuts_sha = _cuts_sha_for_shots(fallback_shots) if fallback_shots else ""
    prev_align_ver = ALIGN_VERSION
    prev_base: list[dict[str, Any]] | None = None
    prev_engine = "mediakit-asr"
    try:
        if cache_file.is_file():
            meta = json.loads(cache_file.read_text(encoding="utf-8"))
            if isinstance(meta, dict):
                prev_aligned = bool(meta.get("aligned"))
                prev_cuts_sha = str(meta.get("cuts_sha") or prev_cuts_sha)
                prev_align_ver = int(meta.get("align_version") or prev_align_ver)
                prev_engine = str(meta.get("engine") or prev_engine)
                if isinstance(meta.get("base_cues"), list):
                    prev_base = meta["base_cues"]
    except Exception:
        pass
    _save_cache(
        work_dir, cues, prev_engine,
        corrected=True, aligned=prev_aligned, cuts_sha=prev_cuts_sha,
        align_version=prev_align_ver, base_cues=prev_base,
    )


def suppress_bgm_and_isolated_lyrics(
    shots: list[dict[str, Any]],
    cues: list[dict[str, Any]],
    frameworks: list[dict[str, Any]] | None = None,
    *,
    min_long_shot_sec: float = 8.0,
    max_lyric_chars: int = 8,
    max_coverage: float = 0.12,
    work_dir: Path | None = None,
) -> tuple[list[dict[str, Any]], set[int]]:
    """Mark cues inside `BGM_ONLY` frameworks and isolated lyric leakages as `suppressed_bgm: true`.

    Returns `(updated_cues, cleared_shot_indices)`.
    """
    working = [dict(c) for c in cues]
    cleared_shots: set[int] = set()
    if not shots or not working:
        return working, cleared_shots

    changed = False
    # Assign using current non-suppressed cues to locate cue ownership reliably
    by_shot = assign_speech_to_shots(shots, working)
    shot_map = {int(s["index"]): s for s in shots}
    cue_id_to_pos = {id(c): pos for pos, c in enumerate(working)}

    # Rule A: Clear all shots inside `BGM_ONLY` frameworks
    for fw in frameworks or []:
        if str(fw.get("audio_mode") or "").upper() != "BGM_ONLY":
            continue
        st_s = int(fw.get("start_shot") or 1)
        ed_s = int(fw.get("end_shot") or st_s)
        for ix in range(st_s, ed_s + 1):
            cleared_shots.add(ix)
            for c_ref in (by_shot.get(ix) or {}).get("cues") or []:
                pos = cue_id_to_pos.get(id(c_ref))
                if pos is not None and not working[pos].get("suppressed_bgm"):
                    working[pos]["suppressed_bgm"] = True
                    changed = True

    # Rule B: Isolated lyric leakage guardrail on long shots (>= 8s)
    ordered_ixs = sorted(shot_map.keys())
    for list_pos, ix in enumerate(ordered_ixs):
        if ix in cleared_shots:
            continue
        s = shot_map[ix]
        ss = float(s["start_sec"])
        se = float(s["end_sec"])
        dur = se - ss
        if dur < min_long_shot_sec:
            continue
        shot_cues = (by_shot.get(ix) or {}).get("cues") or []
        if len(shot_cues) != 1:
            continue
        c_ref = shot_cues[0]
        text = str(c_ref.get("text") or "").strip()
        if len(_norm_chars(text)) >= max_lyric_chars:
            continue
        if _NON_LYRIC_KEYWORDS_RE.search(text):
            continue
        cs = float(c_ref.get("start_sec") or 0.0)
        ce = max(cs, float(c_ref.get("end_sec") or cs))
        ov = max(0.0, min(ce, se) - max(cs, ss))
        if (ov / max(0.1, dur)) >= max_coverage:
            continue
        spk = str(c_ref.get("speaker") or "").strip()
        if not spk or spk == "unknown":
            continue
        # Check speakers of nearest previous and next spoken shots (outside cleared_shots)
        prev_spks: set[str] = set()
        for p_pos in range(list_pos - 1, -1, -1):
            p_ix = ordered_ixs[p_pos]
            if p_ix in cleared_shots:
                continue
            ps = (by_shot.get(p_ix) or {}).get("speakers") or []
            if ps:
                prev_spks = {str(x) for x in ps if x and str(x) != "unknown"}
                break
        next_spks: set[str] = set()
        for n_pos in range(list_pos + 1, len(ordered_ixs)):
            n_ix = ordered_ixs[n_pos]
            if n_ix in cleared_shots:
                continue
            ns = (by_shot.get(n_ix) or {}).get("speakers") or []
            if ns:
                next_spks = {str(x) for x in ns if x and str(x) != "unknown"}
                break
        adj_spks = prev_spks | next_spks
        if adj_spks and spk not in adj_spks:
            pos = cue_id_to_pos.get(id(c_ref))
            if pos is not None and not working[pos].get("suppressed_bgm"):
                working[pos]["suppressed_bgm"] = True
                cleared_shots.add(ix)
                changed = True
                logger.info("孤立唱词渗漏已过滤: S%02d spk=%s text=%s (%.2fs/%.2fs)", ix, spk, text, ov, dur)

    if changed and work_dir is not None:
        _persist_cues_preserving_meta(work_dir, working, fallback_shots=shots)
    return working, cleared_shots


def apply_missing_phrases_to_cues(
    shots: list[dict[str, Any]],
    cues: list[dict[str, Any]],
    missing_phrases: list[dict[str, Any]] | None,
    *,
    work_dir: Path | None = None,
) -> tuple[list[dict[str, Any]], int]:
    """Insert visually recovered hardcoded-subtitle phrases missing from current & ±1 adjacent shots."""
    if not shots or not missing_phrases:
        return [dict(c) for c in cues], 0
    working = [dict(c) for c in cues]
    shot_map = {int(s["index"]): s for s in shots}
    by_shot = assign_speech_to_shots(shots, working)
    added = 0

    for item in missing_phrases:
        if not isinstance(item, dict):
            continue
        try:
            ix = int(item.get("shot"))
        except (TypeError, ValueError):
            continue
        if ix not in shot_map:
            continue
        pos = str(item.get("position") or "head").strip().lower()
        if pos not in ("head", "tail"):
            continue
        text = str(item.get("text") or "").strip()
        norm_t = _norm_chars(text)
        if not (2 <= len(norm_t) <= 24):
            continue

        # Anti-hallucination guard: reject if already present in current shot or ±1 adjacent shots
        neighbor_texts = [
            _norm_chars(str((by_shot.get(k) or {}).get("vo_text") or ""))
            for k in (ix - 1, ix, ix + 1)
            if k in shot_map
        ]
        combined_norm = "".join(neighbor_texts)
        if norm_t in combined_norm or any(norm_t in nt for nt in neighbor_texts):
            logger.debug("视觉漏句防重护栏已拦截: S%02d %s", ix, text)
            continue

        s = shot_map[ix]
        ss = float(s["start_sec"])
        se = float(s["end_sec"])
        dur = se - ss
        if dur < 0.25:
            continue
        existing_in_shot = sorted(
            (by_shot.get(ix) or {}).get("cues") or [],
            key=lambda c: float(c.get("start_sec") or 0.0),
        )
        dom_spk = ((by_shot.get(ix) or {}).get("speakers") or [""])[0]
        est_dur = min(1.2, max(0.30, len(norm_t) * 0.16), dur * 0.45)

        if pos == "head":
            st = ss
            if existing_in_shot:
                first_st = float(existing_in_shot[0].get("start_sec") or se)
                if first_st - ss >= 0.25:
                    ed = min(first_st, ss + est_dur)
                else:
                    # Carve a small clean window right at shot start by gently trimming first cue's start
                    target_ed = round(min(ss + min(0.55, est_dur), float(existing_in_shot[0].get("end_sec") or se) - 0.15), 2)
                    if target_ed <= ss + 0.12:
                        ed = round(ss + 0.18, 2)
                    else:
                        ed = target_ed
                    # Find exact matching cue dict inside working and shift its start_sec forward cleanly
                    first_orig = existing_in_shot[0]
                    for w in working:
                        if (
                            w.get("text") == first_orig.get("text")
                            and abs(float(w.get("start_sec") or 0.0) - first_st) <= 0.02
                        ):
                            if float(w.get("end_sec") or se) - ed >= 0.15:
                                w["start_sec"] = round(ed, 2)
                            break
            else:
                ed = min(se, ss + est_dur)
        else:
            ed = se
            if existing_in_shot:
                last_ed = float(existing_in_shot[-1].get("end_sec") or ss)
                if se - last_ed >= 0.25:
                    st = max(last_ed, se - est_dur)
                else:
                    target_st = round(max(se - min(0.55, est_dur), float(existing_in_shot[-1].get("start_sec") or ss) + 0.15), 2)
                    st = target_st if target_st < se - 0.12 else round(se - 0.18, 2)
                    last_orig = existing_in_shot[-1]
                    for w in working:
                        if (
                            w.get("text") == last_orig.get("text")
                            and abs(float(w.get("end_sec") or 0.0) - last_ed) <= 0.02
                        ):
                            if st - float(w.get("start_sec") or ss) >= 0.15:
                                w["end_sec"] = round(st, 2)
                            break
            else:
                st = max(ss, se - est_dur)

        new_cue = {
            "start_sec": round(max(ss, st), 2),
            "end_sec": round(min(se, max(st + 0.05, ed)), 2),
            "text": text,
            "speaker": str(dom_spk or ""),
            "confidence": 0.85,
            "origin": "screen_recovered",
        }
        working.append(new_cue)
        by_shot = assign_speech_to_shots(shots, working)
        added += 1
        logger.info("视觉硬字幕漏句已补回: S%02d [%s] %.2f-%.2fs %s", ix, pos, new_cue["start_sec"], new_cue["end_sec"], text)

    if added > 0:
        working = _finalize_monotonic_cues(working)
        if work_dir is not None:
            _persist_cues_preserving_meta(work_dir, working, fallback_shots=shots)
    return working, added


def assign_speech_to_shots(
    shots: list[dict[str, Any]],
    cues: list[dict[str, Any]],
) -> dict[int, dict[str, Any]]:
    """Assign each active ASR cue to its owning shot using overlap + speaker-consistency anchoring.

    Skips cues marked `suppressed_bgm: true`.
    Returns `{shot_index: {"vo_text": str, "speakers": list[str], "cues": list[dict]}}`.
    """
    result: dict[int, dict[str, Any]] = {
        int(s["index"]): {"vo_text": "", "speakers": [], "cues": []}
        for s in shots
    }
    if not shots or not cues:
        return result

    active_cues = [c for c in cues if not c.get("suppressed_bgm") and str(c.get("text") or "").strip()]
    if not active_cues:
        return result

    dominant_speaker = _compute_dominant_speakers(shots, active_cues)
    shot_texts: dict[int, list[str]] = {int(s["index"]): [] for s in shots}
    shot_speakers: dict[int, list[str]] = {int(s["index"]): [] for s in shots}
    shot_cues: dict[int, list[dict[str, Any]]] = {int(s["index"]): [] for s in shots}

    for cue in active_cues:
        text = str(cue.get("text") or "").strip()
        cs = float(cue.get("start_sec", 0.0) or 0.0)
        ce = float(cue.get("end_sec", cs) or cs)
        if ce <= cs:
            ce = cs + 0.05

        overlaps: list[tuple[int, float]] = []
        for s in shots:
            ss = float(s["start_sec"])
            se = float(s["end_sec"])
            ov = min(ce, se) - max(cs, ss)
            if ov > 0.0:
                overlaps.append((int(s["index"]), ov))
        if not overlaps:
            continue

        best_idx, _best_ov = max(overlaps, key=lambda kv: kv[1])
        cue_spk = str(cue.get("speaker") or "").strip()
        if len(overlaps) >= 2 and cue_spk and cue_spk != "unknown":
            # Speaker-consistency anchoring when a cue straddles a shot cut
            ordered_ov = sorted(overlaps, key=lambda kv: kv[0])
            for (p_idx, p_ov), (n_idx, n_ov) in zip(ordered_ov, ordered_ov[1:]):
                if best_idx not in (p_idx, n_idx):
                    continue
                dp = dominant_speaker.get(p_idx)
                dn = dominant_speaker.get(n_idx)
                if cue_spk == dp and cue_spk != dn and (dn is not None or (p_ov >= 0.25 and (n_ov - p_ov) <= 0.35)):
                    best_idx = p_idx
                    break
                if cue_spk == dn and cue_spk != dp and (dp is not None or (n_ov >= 0.25 and (p_ov - n_ov) <= 0.35)):
                    best_idx = n_idx
                    break

        shot_texts[best_idx].append(text)
        shot_cues[best_idx].append(cue)
        if cue_spk and cue_spk not in shot_speakers[best_idx]:
            shot_speakers[best_idx].append(cue_spk)

    for s in shots:
        ix = int(s["index"])
        result[ix] = {
            "vo_text": " ".join(shot_texts[ix]).strip(),
            "speakers": shot_speakers[ix],
            "cues": shot_cues[ix],
        }
    return result
