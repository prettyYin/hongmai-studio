"""Read-only replacement planning. Eligibility is independent of search-group membership."""
from __future__ import annotations

from dataclasses import dataclass
import re
from types import SimpleNamespace

from app.models import ClipAsset
from app.services.clip_engine import RESIDUAL_FRAMES

SG_COMPAT_GROUPS: tuple[frozenset[str], ...] = (
    frozenset({"SG_HOOK", "SG_PAIN"}),
    frozenset({"SG_PROOF", "SG_COMPARE"}),
    frozenset({"SG_PRODUCT", "SG_TRUST"}),
)

VO_ZONE_PATTERNS: tuple[tuple[str, str], ...] = (
    ("ZONE_UNDER_EYE", r"眼下|黑眼圈|泪沟|眼袋|卧蚕|眼纹|眼膜"),
    ("ZONE_EYE_LASH", r"睫毛|眼线|美瞳|太阳花|内眼线|下至|眼妆"),
    ("ZONE_BROW", r"眉毛|眉形|染眉|眉尾|眉头|眉笔"),
    ("ZONE_TZONE_NOSE", r"鼻翼|鼻子|T区|毛孔|黑头|白头|小气泡|草莓鼻"),
    ("ZONE_LIP", r"嘴唇|唇部|口红|唇釉|唇纹"),
    ("ZONE_HAND_ARM", r"手背|手臂|手上|腕部|虎口"),
    ("ZONE_FACE", r"全脸|半脸|脸颊|额头|下巴|脸上|上脸|全妆|面部|苹果肌|法令纹"),
)

_FACE_GROUP_ZONES = frozenset({"ZONE_FACE", "ZONE_UNDER_EYE", "ZONE_TZONE_NOSE"})


def extract_vo_zones(vo_text: str) -> set[str]:
    """Extract explicit body-zone references from the current spoken subtitle."""
    text = (vo_text or "").strip()
    if not text:
        return set()
    zones: set[str] = set()
    for zone, pattern in VO_ZONE_PATTERNS:
        if re.search(pattern, text):
            zones.add(zone)
    return zones


def _bigrams(text: str) -> set[str]:
    cleaned = re.sub(r"[\s,，。！？、;；:：·•\-_/()（）\[\]【】\"'“”‘’]+", "", (text or "").lower())
    if len(cleaned) < 2:
        return {cleaned} if cleaned else set()
    return {cleaned[i : i + 2] for i in range(len(cleaned) - 1)}


def intent_similarity(a: str, b: str, tags_a: set[str] | None = None, tags_b: set[str] | None = None) -> float:
    sa = (a or "").strip()
    sb = (b or "").strip()
    if sa and sb and sa == sb:
        return 1.0
    score = 0.0
    if sa and sb:
        if sa in sb or sb in sa:
            score = max(score, 0.72)
        ba, bb = _bigrams(sa), _bigrams(sb)
        if ba and bb:
            score = max(score, len(ba & bb) / len(ba | bb))
    if tags_a and tags_b:
        tag_j = len(tags_a & tags_b) / len(tags_a | tags_b)
        score = max(score, min(0.9, tag_j + 0.12 if tag_j > 0 else 0.0))
    return round(score, 4)


def _sg_compatible(a: str, b: str) -> bool:
    if a == b:
        return True
    return any(a in grp and b in grp for grp in SG_COMPAT_GROUPS)


def _is_v1_clean(asset: ClipAsset) -> bool:
    prof = asset.profile or {}
    return bool(prof.get("v1") and prof.get("clean_edition"))


@dataclass(frozen=True)
class View:
    asset: ClipAsset
    segment: int | None = None

    @property
    def profile(self):
        return self.asset.profile or {}

    @property
    def span(self):
        return self.profile["spans"][self.segment] if self.segment is not None else None

    @property
    def start(self):
        return self.span["start"] if self.span else self.asset.start_frame

    @property
    def end(self):
        return self.span["end"] if self.span else self.asset.end_frame

    @property
    def duration(self):
        return self.span["duration_ms"] if self.span else self.asset.duration_ms

    def field(self, name):
        return set((self.span or self.profile).get(name, []))

    def copies(self):
        # Map a clipped local interval back to the confirmed common footage's clock.
        for c in self.profile.get("copies", []):
            a, b = max(c["start"], self.start), min(c["end"], self.end)
            if a < b:
                delta = c["offset"] - c["start"]
                yield c["token"], a + delta, b + delta

    def media(self):
        if not self.span:
            return self.asset
        slices = [[mid, max(a, self.start), min(b, self.end)] for mid, a, b in self.asset.slices
                  if a < self.end and b > self.start]
        return SimpleNamespace(id=self.asset.id, revision_id=self.asset.revision_id, slices=slices)


def segments(asset):
    for i, span in enumerate((asset.profile or {}).get("spans", [])):
        if span["uses"] and span["end"] - span["start"] > RESIDUAL_FRAMES:
            yield View(asset, i)


def overlap(left: View, right: View):
    if (left.asset.source_id == right.asset.source_id
            and left.start < right.end and right.start < left.end):
        return True
    return any(t == u and a < d and c < b for t, a, b in left.copies() for u, c, d in right.copies())


@dataclass
class Matches:
    choices: list[View]
    reason: str | None = None


class Pool:
    def __init__(self, assets):
        self.views = []
        self.copies = {}
        for asset in assets:
            if asset.kind not in ("shot", "group", "demo", "part") or asset.family_key or not asset.profile:
                continue
            view = View(asset)
            self.views.extend([view, *segments(asset)])
            if asset.kind == "shot":
                self.copies.setdefault(asset.source_id, []).extend(view.copies())

    def _find_v1(self, target: View, *, keep=True, vo_text="", duration=None, trial=False):
        tp = target.profile
        t_policy = str(tp.get("replace_policy") or "FREE")
        if t_policy == "LOCKED":
            return Matches([], "出镜口播/口型锁定，可整段替换所属框架")
        t_sg = str(tp.get("sg_function") or "")
        t_zone = str(tp.get("subject_zone") or "")
        t_intent = str(tp.get("canonical_intent") or "")
        t_slot = str(tp.get("slot_key") or "")
        t_tags = set(tp.get("action_tags") or [])
        if not t_sg:
            return Matches([], "待分析补充镜头功能")

        vo_zones = extract_vo_zones(vo_text or str(tp.get("vo_text") or ""))
        strict_vo_zones = vo_zones - {"ZONE_FACE"}
        min_dur = duration or 1
        excluded: dict[str, None] = {}
        ranked: list[tuple[int, int, float, int, int, int, View]] = []
        used = self.copies.get(target.asset.source_id, [])
        t_vg = str(tp.get("visual_group_id") or "")
        t_copy_tokens = {tok for tok, _, _ in target.copies()}

        for candidate in self.views:
            cp = candidate.profile
            if not cp.get("v1"):
                continue
            if candidate.asset.id == target.asset.id:
                continue
            if candidate.asset.source_id == target.asset.source_id:
                excluded["同源或区间重叠"] = None
                continue
            c_vg = str(cp.get("visual_group_id") or "")
            c_copy_tokens = {tok for tok, _, _ in candidate.copies()}
            if (t_vg and c_vg and t_vg == c_vg) or (t_copy_tokens and c_copy_tokens and (t_copy_tokens & c_copy_tokens)):
                excluded["与原位画面同源，已跳过"] = None
                continue
            if str(cp.get("replace_policy") or "") == "LOCKED":
                excluded["画面主旨或口型不符"] = None
                continue
            if candidate.asset.original and not _is_v1_clean(candidate.asset) and not trial:
                excluded["候选带原字幕，仅允许洁净静音素材"] = None
                continue
            c_sg = str(cp.get("sg_function") or "")
            c_zone = str(cp.get("subject_zone") or "")
            c_intent = str(cp.get("canonical_intent") or "")
            c_slot = str(cp.get("slot_key") or "")
            c_tags = set(cp.get("action_tags") or [])
            is_viral_pool = (t_sg == "SG_HOOK" and c_sg == "SG_HOOK")
            if candidate.asset.spu_id != target.asset.spu_id and not is_viral_pool:
                continue
            if not _sg_compatible(t_sg, c_sg):
                continue

            sim = intent_similarity(t_intent, c_intent, t_tags, c_tags)
            exact_slot = bool(t_slot and c_slot and t_slot == c_slot)
            tier: int | None = None
            if is_viral_pool:
                if strict_vo_zones and c_zone not in strict_vo_zones:
                    excluded["口播明确限定部位，已拦截跨部位替换"] = None
                    continue
                same_style = bool(t_intent and c_intent and t_intent == c_intent)
                tier = 0 if (exact_slot or same_style) else 1
            elif c_sg == t_sg and c_zone == t_zone and (exact_slot or sim >= 0.45):
                tier = 0
            else:
                if vo_zones:
                    allowed_zones = set(vo_zones)
                    if "ZONE_FACE" in allowed_zones:
                        allowed_zones.update(_FACE_GROUP_ZONES)
                    if c_zone not in allowed_zones:
                        excluded["口播明确限定部位，已拦截跨部位替换"] = None
                        continue
                # Generic VO relaxes subject_zone (face <-> hand-back, product <-> texture)
                same_broad = (
                    (t_sg in ("SG_DEMO", "SG_PROOF", "SG_COMPARE") and c_sg in ("SG_DEMO", "SG_PROOF", "SG_COMPARE"))
                    or (t_sg in ("SG_HOOK", "SG_PAIN") and c_sg in ("SG_HOOK", "SG_PAIN"))
                    or (t_sg in ("SG_PRODUCT", "SG_TRUST") and c_sg in ("SG_PRODUCT", "SG_TRUST"))
                )
                if sim >= 0.15 or (same_broad and (not vo_zones or c_zone == t_zone or (vo_zones & _FACE_GROUP_ZONES and c_zone in _FACE_GROUP_ZONES))):
                    tier = 1
                else:
                    continue

            if keep and any(t == u and a < d and c < b for t, a, b in candidate.copies() for u, c, d in used):
                excluded["本片其他位置已有相同画面"] = None
                continue
            if candidate.duration < min_dur:
                excluded["可用画面时长不足"] = None
                continue
            spu_penalty = 0 if candidate.asset.spu_id == target.asset.spu_id else 1
            ranked.append((
                tier,
                spu_penalty,
                -sim,
                abs(candidate.duration - target.duration),
                int(getattr(candidate.asset, "usage_count", 0) or 0),
                candidate.asset.id,
                candidate,
            ))

        if ranked:
            ranked.sort(key=lambda row: row[:6])
            return Matches([row[6] for row in ranked])
        return Matches([], "、".join(excluded) or "暂无同品可用洁净替换素材")

    def find(self, target: View, *, keep=True, local=False, required=(), duration=None, vo_text="", trial=False):
        if (target.profile or {}).get("v1"):
            return self._find_v1(target, keep=keep, vo_text=vo_text, duration=duration, trial=trial)
        if not target.field("uses"):
            return Matches([], "待开发者确认用途")
        if target.profile["speech"]:
            return Matches([], "出镜口播需保留原声与口型")
        if local and not target.profile["scene"]:
            return Matches([], "相邻画面连续性待确认，建议整组替换")
        needs = target.field("requires").union(required)
        used = self.copies.get(target.asset.source_id, [])
        excluded = {}
        result = []
        for candidate in self.views:
            if ((candidate.asset.id, candidate.segment) == (target.asset.id, target.segment)
                    or candidate.asset.spu_id != target.asset.spu_id
                    or not target.field("uses").intersection(candidate.field("uses"))):
                continue
            if overlap(target, candidate):
                reason = "同源或区间重叠"
            elif candidate.profile["role"] != target.profile["role"] or candidate.profile["speech"]:
                reason = "画面主旨或口型不符"
            elif not needs.issubset(candidate.field("features")):
                reason = "缺少口播明确要求的动作或卖点"
            elif local and target.profile["scene"] != candidate.profile["scene"]:
                reason = "相邻画面不连续，建议整组替换"
            elif keep and (target.asset.source_id == candidate.asset.source_id or any(
                    t == u and a < d and c < b for t, a, b in candidate.copies() for u, c, d in used)):
                reason = "本片其他位置已有相同画面"
            elif candidate.duration < (duration or target.duration):
                reason = "可用画面时长不足"
            else:
                result.append(candidate)
                continue
            excluded[reason] = None
        if result:
            # Prefer a complete unit. Do not suppress visually similar, independently shot variants.
            result.sort(key=lambda v: (v.segment is not None,
                                       -len(v.field("uses") & target.field("uses")),
                                       v.duration, v.asset.id))
            return Matches(result)
        return Matches([], "、".join(excluded) or "暂无其他同用途素材")


def plan(pool, targets):
    """Reserve the scarcest positions first. Targets are disjoint positions of one source."""
    return allocate([pool.find(t, local=bool(t.profile.get("scene"))) for t in targets])


def allocate(options, conflict=overlap):
    """Preserve caller order while reserving scarce material first."""
    reserved, decisions = [], {}
    for index, matches in sorted(enumerate(options), key=lambda row: len(row[1].choices)):
        choice = next((v for v in matches.choices if not any(conflict(v, r) for r in reserved)), None)
        if choice:
            reserved.append(choice)
        reason = None if choice else matches.reason or "候选已分配给其他位置"
        decisions[index] = (choice, reason)
    return [decisions[i] for i in range(len(options))]
