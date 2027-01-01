"""SPU 级自生长标准意图词典 & 跨成片精准/语义互换匹配引擎。"""
from __future__ import annotations

import re
import unicodedata
from typing import Any

from sqlalchemy import delete, select

from app.models import (
    ClipAsset,
    ClipAssetAction,
    ClipAssetGroup,
    ClipAssetSearchTerm,
    ClipFrameworkRevision,
    ClipIntentTerm,
    ClipSource,
)
from app.services.v1_engine.taxonomy import (
    SG_LABELS,
    SUBJECT_ZONE_LABELS,
    build_slot_key,
    normalize_canonical_intent,
)


def _norm(value: str) -> str:
    s = unicodedata.normalize("NFKC", value or "").strip().casefold()
    return re.sub(r"[\s|｜·•\-_，,。、]+", "", s)


def _bigrams(text: str) -> set[str]:
    s = _norm(text)
    if len(s) < 2:
        return {s} if s else set()
    return {s[i : i + 2] for i in range(len(s) - 1)}


def _similarity(a_text: str, a_tags: list[str], b_text: str, b_tags: list[str]) -> float:
    ga, gb = _bigrams(a_text), _bigrams(b_text)
    name_score = len(ga & gb) / max(1, len(ga | gb)) if (ga or gb) else 0.0
    ta = {_norm(t) for t in (a_tags or []) if _norm(t)}
    tb = {_norm(t) for t in (b_tags or []) if _norm(t)}
    tag_score = len(ta & tb) / max(1, len(ta | tb)) if (ta or tb) else 0.0
    if ta and tb:
        return round(0.65 * name_score + 0.35 * tag_score, 3)
    return round(name_score, 3)


def list_spu_intents(db, spu_id: int) -> list[dict[str, Any]]:
    rows = db.scalars(
        select(ClipIntentTerm)
        .where(ClipIntentTerm.spu_id == spu_id)
        .order_by(ClipIntentTerm.sg_function, ClipIntentTerm.subject_zone, ClipIntentTerm.usage_count.desc(), ClipIntentTerm.id)
    ).all()
    return [
        {
            "id": r.id,
            "spu_id": r.spu_id,
            "sg_function": r.sg_function,
            "sg_function_label": SG_LABELS.get(r.sg_function, r.sg_function),
            "subject_zone": r.subject_zone,
            "subject_zone_label": SUBJECT_ZONE_LABELS.get(r.subject_zone, r.subject_zone),
            "intent_name": r.intent_name,
            "slot_key": build_slot_key(r.sg_function, r.subject_zone, r.intent_name),
            "aliases": list(r.aliases or []),
            "usage_count": r.usage_count,
        }
        for r in rows
    ]


def format_intents_for_prompt(db, spu_id: int, limit: int = 80) -> str:
    rows = db.scalars(
        select(ClipIntentTerm)
        .where(ClipIntentTerm.spu_id == spu_id)
        .order_by(ClipIntentTerm.usage_count.desc(), ClipIntentTerm.id)
        .limit(limit)
    ).all()
    if not rows:
        return ""
    grouped: dict[tuple[str, str], list[str]] = {}
    for r in rows:
        grouped.setdefault((r.sg_function, r.subject_zone), []).append(r.intent_name)
    lines = []
    for (sg, zone), names in grouped.items():
        lines.append(f"- [{sg} | {zone}] ({SG_LABELS.get(sg, sg)}·{SUBJECT_ZONE_LABELS.get(zone, zone)}): {' / '.join(names)}")
    return "\n".join(lines)


def register_or_resolve_intent(
    db,
    spu_id: int,
    sg_function: str,
    subject_zone: str,
    raw_intent: str,
    *,
    increment: bool = True,
) -> tuple[str, ClipIntentTerm]:
    clean = normalize_canonical_intent(raw_intent, "", sg_function)
    key = _norm(clean)
    existing = db.scalars(
        select(ClipIntentTerm).where(
            ClipIntentTerm.spu_id == spu_id,
            ClipIntentTerm.sg_function == sg_function,
            ClipIntentTerm.subject_zone == subject_zone,
        )
    ).all()

    # 1. Exact or normalized match on canonical name or alias
    for term in existing:
        if _norm(term.intent_name) == key:
            if increment:
                term.usage_count = int(term.usage_count or 0) + 1
            return term.intent_name, term
        if any(_norm(a) == key for a in (term.aliases or [])):
            if increment:
                term.usage_count = int(term.usage_count or 0) + 1
            return term.intent_name, term

    # 2. Auto-grow new canonical intent term
    term = ClipIntentTerm(
        spu_id=spu_id,
        sg_function=sg_function,
        subject_zone=subject_zone,
        intent_name=clean,
        aliases=[],
        usage_count=1 if increment else 0,
    )
    db.add(term)
    db.flush()
    return term.intent_name, term


def _rewrite_assets_slot_key(db, spu_id: int, old_keys: set[str], target: ClipIntentTerm) -> int:
    new_key = build_slot_key(target.sg_function, target.subject_zone, target.intent_name)
    updated = 0
    assets = db.scalars(
        select(ClipAsset).where(ClipAsset.spu_id == spu_id, ClipAsset.kind.in_(("group", "shot")))
    ).all()
    for asset in assets:
        prof = dict(asset.profile) if isinstance(asset.profile, dict) else {}
        if prof.get("slot_key") not in old_keys:
            continue
        old_key = prof["slot_key"]
        prof["canonical_intent"] = target.intent_name
        prof["slot_key"] = new_key
        prof["sg_function"] = target.sg_function
        prof["sg_function_label"] = SG_LABELS.get(target.sg_function, target.sg_function)
        prof["subject_zone"] = target.subject_zone
        prof["subject_zone_label"] = SUBJECT_ZONE_LABELS.get(target.subject_zone, target.subject_zone)
        asset.profile = prof
        asset.category = prof["sg_function_label"]

        # Refresh ClipAssetGroup slot_key marker
        db.execute(delete(ClipAssetGroup).where(ClipAssetGroup.asset_id == asset.id, ClipAssetGroup.group_name == old_key))
        exists = db.get(ClipAssetGroup, (asset.id, new_key))
        if not exists:
            db.add(ClipAssetGroup(asset_id=asset.id, group_name=new_key[:80]))
        term_norm = _norm(target.intent_name)
        if term_norm and not db.get(ClipAssetSearchTerm, (asset.id, term_norm)):
            db.add(ClipAssetSearchTerm(asset_id=asset.id, term=term_norm))
        # Ensure primary action reflects canonical intent if not present
        actions = db.scalars(select(ClipAssetAction).where(ClipAssetAction.asset_id == asset.id)).all()
        if not any(a.action == target.intent_name for a in actions):
            db.add(ClipAssetAction(
                asset_id=asset.id,
                position=len(actions),
                action=target.intent_name[:100],
                start_frame=asset.start_frame,
                end_frame=asset.end_frame,
            ))
        updated += 1

    # Also update saved ClipFrameworkRevision payloads so review editor stays in sync
    revs = db.scalars(
        select(ClipFrameworkRevision)
        .join(ClipSource, ClipSource.id == ClipFrameworkRevision.source_id)
        .where(
            ClipSource.spu_id == spu_id,
            ClipSource.deleted_at.is_(None),
            ClipSource.removed_at.is_(None),
        )
    ).all()
    for rev in revs:
        if not isinstance(rev.payload, dict):
            continue
        changed = False
        payload = dict(rev.payload)
        for fw in payload.get("frameworks") or []:
            for g in fw.get("groups") or []:
                if g.get("slot_key") in old_keys:
                    g["canonical_intent"] = target.intent_name
                    g["sg_function"] = target.sg_function
                    g["subject_zone"] = target.subject_zone
                    g["slot_key"] = new_key
                    changed = True
        for s in payload.get("shots") or []:
            if s.get("slot_key") in old_keys:
                s["canonical_intent"] = target.intent_name
                s["sg_function"] = target.sg_function
                s["subject_zone"] = target.subject_zone
                s["slot_key"] = new_key
                changed = True
        if changed:
            rev.payload = payload
    return updated


def merge_intents(db, spu_id: int, source_ids: list[int], target_id: int) -> dict[str, Any]:
    target = db.get(ClipIntentTerm, target_id)
    if not target or target.spu_id != spu_id:
        raise ValueError("目标标准词不存在或不属于该商品")
    sources = db.scalars(
        select(ClipIntentTerm).where(
            ClipIntentTerm.spu_id == spu_id,
            ClipIntentTerm.id.in_(set(source_ids) - {target_id}),
        )
    ).all()
    if not sources:
        raise ValueError("请至少选择一条需要合并的近义词")

    old_keys: set[str] = set()
    aliases = list(target.aliases or [])
    alias_norms = {_norm(a) for a in aliases} | {_norm(target.intent_name)}
    total_usage = int(target.usage_count or 0)

    for src in sources:
        old_keys.add(build_slot_key(src.sg_function, src.subject_zone, src.intent_name))
        total_usage += int(src.usage_count or 0)
        for cand in [src.intent_name, *(src.aliases or [])]:
            if cand and _norm(cand) not in alias_norms:
                aliases.append(cand)
                alias_norms.add(_norm(cand))
        db.delete(src)

    target.aliases = aliases
    target.usage_count = total_usage
    db.flush()
    updated_assets = _rewrite_assets_slot_key(db, spu_id, old_keys, target)
    db.commit()
    return {
        "merged_count": len(sources),
        "updated_assets": updated_assets,
        "target_slot_key": build_slot_key(target.sg_function, target.subject_zone, target.intent_name),
    }


def rename_intent(db, term_id: int, new_name: str, aliases: list[str] | None = None) -> dict[str, Any]:
    term = db.get(ClipIntentTerm, term_id)
    if not term:
        raise ValueError("标准词不存在")
    clean = normalize_canonical_intent(new_name, "", term.sg_function)
    old_name = term.intent_name
    old_key = build_slot_key(term.sg_function, term.subject_zone, old_name)
    new_key = build_slot_key(term.sg_function, term.subject_zone, clean)

    if old_name != clean:
        clash = db.scalar(
            select(ClipIntentTerm).where(
                ClipIntentTerm.spu_id == term.spu_id,
                ClipIntentTerm.sg_function == term.sg_function,
                ClipIntentTerm.subject_zone == term.subject_zone,
                ClipIntentTerm.intent_name == clean,
                ClipIntentTerm.id != term.id,
            )
        )
        if clash:
            raise ValueError(f"已存在相同标准词「{clean}」，请使用合并功能")
    next_aliases = list(term.aliases or []) if aliases is None else [a.strip() for a in aliases if a.strip()]
    if old_name != clean and all(_norm(a) != _norm(old_name) for a in next_aliases):
        next_aliases.append(old_name)

    term.intent_name = clean
    term.aliases = next_aliases
    db.flush()
    updated_assets = _rewrite_assets_slot_key(db, term.spu_id, {old_key}, term) if old_key != new_key else 0
    db.commit()
    return {
        "id": term.id,
        "intent_name": term.intent_name,
        "slot_key": new_key,
        "aliases": term.aliases,
        "updated_assets": updated_assets,
    }


def find_matching_assets(db, asset: ClipAsset, limit: int = 12) -> dict[str, Any]:
    """Find exact slot_key matches & semantic fallback matches from OTHER videos of the same SPU."""
    prof = asset.profile if isinstance(asset.profile, dict) else {}
    slot_key = str(prof.get("slot_key") or "")
    replace_policy = str(prof.get("replace_policy") or "FREE")

    if asset.kind in ("group", "shot") and replace_policy == "LOCKED":
        return {
            "slot_key": slot_key,
            "replace_policy": replace_policy,
            "blocked_reason": "该素材为口型/一镜到底/微剧情锁定内容，禁止局部挖换，请按 L3 框架整段替换。",
            "exact_matches": [],
            "semantic_matches": [],
        }

    my_sg = prof.get("sg_function")
    is_viral_hook = asset.kind in ("shot", "group") and my_sg == "SG_HOOK"
    if is_viral_hook:
        from app.models import ClipAssetGroup
        stmt = (
            select(ClipAsset, ClipSource)
            .join(ClipSource, ClipSource.id == ClipAsset.source_id)
            .join(ClipAssetGroup, ClipAssetGroup.asset_id == ClipAsset.id)
            .where(
                ClipAssetGroup.group_name == "SG_HOOK",
                ClipAsset.kind.in_(("shot", "group")),
                ClipAsset.source_id != asset.source_id,
                ClipAsset.active.is_(True),
                ClipAsset.deleted_at.is_(None),
                ClipSource.deleted_at.is_(None),
                ClipSource.removed_at.is_(None),
                ClipSource.destination == "material",
            )
        )
    else:
        stmt = (
            select(ClipAsset, ClipSource)
            .join(ClipSource, ClipSource.id == ClipAsset.source_id)
            .where(
                ClipAsset.spu_id == asset.spu_id,
                ClipAsset.kind == asset.kind,
                ClipAsset.source_id != asset.source_id,
                ClipAsset.active.is_(True),
                ClipAsset.deleted_at.is_(None),
                ClipSource.deleted_at.is_(None),
                ClipSource.removed_at.is_(None),
            )
        )
    rows = db.execute(stmt).all()
    seen_ids: set[int] = set()

    exact: list[tuple[int, float, ClipAsset, ClipSource, float]] = []
    semantic: list[tuple[int, float, ClipAsset, ClipSource, float]] = []
    my_dur = max(1, asset.duration_ms)
    my_fw = prof.get("fw_class")
    my_zone = prof.get("subject_zone")
    my_intent = str(prof.get("canonical_intent") or asset.display_name)
    my_tags = list(prof.get("action_tags") or [])
    my_vg = str(prof.get("visual_group_id") or "")
    my_copy_tokens = {
        str(c.get("token") or "") for c in (prof.get("copies") or [])
        if isinstance(c, dict) and c.get("token")
    }
    seen_vgs: set[str] = set()

    for cand, src in rows:
        if cand.id in seen_ids:
            continue
        seen_ids.add(cand.id)
        cp = cand.profile if isinstance(cand.profile, dict) else {}
        cand_vg = str(cp.get("visual_group_id") or "")
        cand_copy_tokens = {
            str(c.get("token") or "") for c in (cp.get("copies") or [])
            if isinstance(c, dict) and c.get("token")
        }
        if (my_vg and cand_vg and my_vg == cand_vg) or (my_copy_tokens and cand_copy_tokens and (my_copy_tokens & cand_copy_tokens)):
            continue
        if cand_vg:
            if cand_vg in seen_vgs:
                continue
            seen_vgs.add(cand_vg)
        dur_ratio = max(cand.duration_ms / my_dur, my_dur / max(1, cand.duration_ms))
        spu_pen = 0 if cand.spu_id == asset.spu_id else 1

        if asset.kind == "framework":
            if cp.get("fw_class") == my_fw:
                exact.append((spu_pen, dur_ratio, cand, src, 1.0))
            continue

        if cp.get("replace_policy") == "LOCKED":
            continue

        cand_slot = str(cp.get("slot_key") or "")
        if is_viral_hook:
            cand_intent = str(cp.get("canonical_intent") or cand.display_name)
            if (slot_key and cand_slot == slot_key) or (my_intent and cand_intent == my_intent):
                exact.append((spu_pen, dur_ratio, cand, src, 1.0))
            else:
                semantic.append((spu_pen, dur_ratio, cand, src, 0.7))
        elif slot_key and cand_slot == slot_key:
            exact.append((spu_pen, dur_ratio, cand, src, 1.0))
        elif my_sg and cp.get("sg_function") == my_sg and cp.get("subject_zone") == my_zone:
            sim = _similarity(my_intent, my_tags, str(cp.get("canonical_intent") or cand.display_name), list(cp.get("action_tags") or []))
            if sim >= 0.20:
                semantic.append((spu_pen, -sim, cand, src, sim))

    exact.sort(key=lambda t: (t[0], t[1]))
    semantic.sort(key=lambda t: (t[0], t[1]))

    return {
        "slot_key": slot_key,
        "replace_policy": replace_policy,
        "blocked_reason": None,
        "exact_matches": [(cand, src, score) for _, _, cand, src, score in exact[:limit]],
        "semantic_matches": [(cand, src, score) for _, _, cand, src, score in semantic[:limit]],
    }
