"""红脉工坊 v1.0 原料精准入库器。

将 v1.0 多模态分析结果（ClipFrameworkRevision）同步写入既有 `clip_assets` 表体系：
- L3 框架 (`kind = "framework"`) -> 7 大类 (`FW_*`) × 21 子形态
- L2 镜头组 (`kind = "group"`) -> 8 大通用功能 (`SG_*`)
- L1 物理镜头 (`kind = "shot"`) -> 4 类物理切点 + `semantic_markers`

彻底杜绝 `"未分类"` / `"未识别"` 黑洞：所有资产均带合法 v1.0 枚举分类、
动态 `action_tags`、父子成员树 (`L3 -> L2 -> L1`) 以及完整检索词。
"""
from __future__ import annotations

import hashlib
import re
import unicodedata
from typing import Any

from sqlalchemy import delete, select, update

from app.models import (
    BrandSpu,
    ClipAsset,
    ClipAssetAction,
    ClipAssetGroup,
    ClipAssetMember,
    ClipAssetSearchTerm,
    ClipFrameworkRevision,
    ClipLibraryImport,
    ClipLibraryMedia,
    ClipNameAllocation,
    ClipNameCounter,
    ClipRevision,
    ClipSource,
    utcnow_naive,
)
from sqlalchemy.dialects.mysql import insert as mysql_insert
from sqlalchemy.dialects.sqlite import insert as sqlite_insert

from app.services.clip_lab_storage import media_path
from app.services.v1_engine import frame_hygiene, intent_registry, visual_dedup
from app.services.v1_engine.taxonomy import (
    AUDIO_MODE_LABELS,
    CUT_TYPE_LABELS,
    FW_LABELS,
    PERSONA_ROLE_LABELS,
    REPLACE_POLICY_LABELS,
    REUSABILITY_LABELS,
    SG_LABELS,
    SUBFORM_LABELS,
    SUBJECT_ZONE_LABELS,
    TRIMMABLE_LABELS,
    V1AnalysisResult,
    build_slot_key,
    clean_action_tags,
)


def normalized(value: str) -> str:
    return unicodedata.normalize("NFKC", value or "").strip().casefold()


def prefix_for(name: str) -> str:
    value = unicodedata.normalize("NFKC", name or "素材")
    value = re.sub(r'[<>:"/\\|?*\x00-\x1f\s]+', "_", value).strip(" ._") or "素材"
    if re.fullmatch(r"(?i)(con|prn|aux|nul|com\d|lpt\d)(\..*)?", value):
        value = "_" + value
    return value.encode()[:230].decode("utf-8", "ignore").rstrip(" .")


def allocate(db, asset: ClipAsset) -> ClipNameAllocation:
    prefix = prefix_for(asset.name)
    key = hashlib.sha256(normalized(prefix).encode()).hexdigest()
    asset.name_key = key
    db.flush()
    previous = db.get(ClipNameAllocation, (asset.id, key))
    if previous:
        return previous
    table = ClipNameCounter
    values = dict(spu_id=asset.spu_id, name_key=key, serial=1)
    if db.get_bind().dialect.name == "sqlite":
        stmt = sqlite_insert(table).values(**values).on_conflict_do_update(
            index_elements=["spu_id", "name_key"], set_={"serial": table.serial + 1},
        )
    else:
        stmt = mysql_insert(table).values(**values).on_duplicate_key_update(serial=table.serial + 1)
    db.execute(stmt)
    number = db.scalar(
        select(table.serial).where(table.spu_id == asset.spu_id, table.name_key == key)
    )
    row = ClipNameAllocation(
        asset_id=asset.id, name_key=key, spu_id=asset.spu_id, prefix=prefix, serial=int(number),
    )
    db.add(row)
    return row


def _ensure_source_media_record(db, source: ClipSource) -> ClipLibraryMedia:
    """Register the immutable original video as the backing ClipLibraryMedia piece."""
    existing = db.scalar(
        select(ClipLibraryMedia).where(ClipLibraryMedia.storage_key == source.storage_key)
    )
    path = media_path(source.storage_key)
    st = path.stat() if path.is_file() else None
    stamp_val = f"{st.st_size}-{st.st_mtime_ns}" if st else f"{source.size_bytes}-0"
    frame_count = int((source.stream_info or {}).get("frame_count") or 0)
    if existing:
        existing.stamp = stamp_val
        existing.start_frame = 0
        existing.end_frame = frame_count
        db.flush()
        return existing
    media = ClipLibraryMedia(
        source_id=source.id,
        job_id=None,
        storage_key=source.storage_key,
        stamp=stamp_val,
        start_frame=0,
        end_frame=frame_count,
    )
    db.add(media)
    db.flush()
    return media


def _search_terms(raw_items: list[str]) -> list[str]:
    out: list[str] = []
    seen: set[str] = set()
    for raw in raw_items:
        norm = normalized(str(raw))
        if not norm:
            continue
        if len(norm) > 150:
            norm = norm[:150]
        if norm not in seen:
            seen.add(norm)
            out.append(norm)
    return out


def _reset_asset_children(db, asset_id: int) -> None:
    db.execute(delete(ClipAssetGroup).where(ClipAssetGroup.asset_id == asset_id))
    db.execute(delete(ClipAssetAction).where(ClipAssetAction.asset_id == asset_id))
    db.execute(delete(ClipAssetSearchTerm).where(ClipAssetSearchTerm.asset_id == asset_id))
    db.execute(delete(ClipAssetMember).where(ClipAssetMember.parent_id == asset_id))


def _ensure_clean_media_records(
    db, source: ClipSource, clean_segments: list[dict[str, Any]] | None,
) -> list[tuple[int, int, ClipLibraryMedia, str]]:
    """Register clean silent ClipLibraryMedia rows for erased replaceable intervals."""
    if not clean_segments:
        return []
    registered: list[tuple[int, int, ClipLibraryMedia, str]] = []
    for seg in clean_segments:
        a = int(seg["start_frame"])
        b = int(seg["end_frame"])
        key = str(seg["storage_key"])
        seg_engine = str(seg.get("engine") or "mediakit-erase-pro-v5")
        path = media_path(key)
        st = path.stat() if path.is_file() else None
        stamp_val = str(seg.get("stamp") or (f"{st.st_size}-{st.st_mtime_ns}" if st else "0-0"))
        existing = db.scalar(select(ClipLibraryMedia).where(ClipLibraryMedia.storage_key == key))
        if existing:
            existing.source_id = source.id
            existing.stamp = stamp_val
            existing.start_frame = a
            existing.end_frame = b
            media = existing
        else:
            media = ClipLibraryMedia(
                source_id=source.id,
                job_id=None,
                storage_key=key,
                stamp=stamp_val,
                start_frame=a,
                end_frame=b,
            )
            db.add(media)
        db.flush()
        registered.append((a, b, media, seg_engine))
    return registered


def _find_clean_media(
    clean_medias: list[tuple[int, int, ClipLibraryMedia, str]], start_frame: int, end_frame: int,
) -> tuple[ClipLibraryMedia, str] | None:
    for a, b, media, seg_engine in clean_medias:
        if a <= start_frame and end_frame <= b:
            return media, seg_engine
    return None


def _upsert_asset(
    db,
    *,
    source_key: str,
    source: ClipSource,
    revision: ClipRevision,
    kind: str,
    start_frame: int,
    end_frame: int,
    first_shot: int,
    last_shot: int,
    duration_ms: int,
    media_id: int,
    name: str,
    display_name: str,
    category: str,
    subtype: str | None,
    person: str | None,
    profile: dict[str, Any],
    groups: list[str],
    actions: list[tuple[str, int, int]],
    terms: list[str],
) -> ClipAsset:
    asset = db.scalar(select(ClipAsset).where(ClipAsset.source_key == source_key))
    if asset is None:
        asset = ClipAsset(
            source_key=source_key,
            source_id=source.id,
            spu_id=source.spu_id,
            revision_id=revision.id,
            created_by=source.created_by,
            kind=kind,
            active=True,
            original=True,
            start_frame=start_frame,
            end_frame=end_frame,
            first_shot=first_shot,
            last_shot=last_shot,
            duration_ms=max(1, duration_ms),
            slices=[[media_id, start_frame, end_frame]],
            name=name,
            display_name=display_name,
            name_key="pending",
            category=category,
            subtype=subtype,
            profile=profile,
            person=person,
            origin_candidates=[],
        )
        db.add(asset)
        allocate(db, asset)
    else:
        asset.revision_id = revision.id
        asset.kind = kind
        asset.active = True
        asset.deleted_at = None
        asset.deleted_by = None
        asset.original = True
        asset.start_frame = start_frame
        asset.end_frame = end_frame
        asset.first_shot = first_shot
        asset.last_shot = last_shot
        asset.duration_ms = max(1, duration_ms)
        asset.slices = [[media_id, start_frame, end_frame]]
        asset.name = name
        asset.display_name = display_name
        asset.category = category
        asset.subtype = subtype
        asset.profile = profile
        asset.person = person
        if not asset.name_key or asset.name_key == "pending":
            allocate(db, asset)
        _reset_asset_children(db, asset.id)
        db.flush()

    for gname in dict.fromkeys(g for g in groups if g):
        db.add(ClipAssetGroup(asset_id=asset.id, group_name=gname[:80]))
    for pos, (action_name, a, b) in enumerate(actions):
        db.add(ClipAssetAction(asset_id=asset.id, position=pos, action=action_name[:100], start_frame=a, end_frame=b))
    for term in _search_terms(terms):
        db.add(ClipAssetSearchTerm(asset_id=asset.id, term=term))
    return asset


def latest_v1_payload(db, source_id: int, revision_id: int) -> dict[str, Any] | None:
    """Return latest manual/confirmed or analysis v1.0 payload for this revision."""
    rows = db.scalars(
        select(ClipFrameworkRevision)
        .where(
            ClipFrameworkRevision.source_id == source_id,
            ClipFrameworkRevision.revision_id == revision_id,
        )
        .order_by(ClipFrameworkRevision.version.desc())
    ).all()
    # Prefer confirmed > draft > analysis
    for wanted in ("confirmed", "draft", "analysis"):
        for r in rows:
            if r.kind == wanted and isinstance(r.payload, dict) and str(r.payload.get("schema_version") or "").startswith("1."):
                return r.payload
    return None


def sync_source_assets(
    db,
    source: ClipSource,
    revision: ClipRevision,
    analysis: V1AnalysisResult | dict[str, Any],
    *,
    clean_segments: list[dict[str, Any]] | None = None,
) -> int:
    """Synchronize all L3 / L2 / L1 assets for one material source revision atomically.

    Strict isolation rule: benchmark/legacy originals are remix templates and MUST NEVER
    be cataloged into the 原料库 (clip_assets / clip_library_imports / clip_intent_terms).
    """
    if source.destination != "material":
        return 0

    if isinstance(analysis, dict):
        result = V1AnalysisResult.model_validate(analysis)
    else:
        result = analysis

    spu = db.get(BrandSpu, source.spu_id)
    spu_name = spu.name if spu else result.spu_name
    media = _ensure_source_media_record(db, source)
    clean_medias = _ensure_clean_media_records(db, source, clean_segments)
    has_orig_audio = bool((source.stream_info or {}).get("has_audio"))
    fps = float(result.fps)

    # Deactivate old active assets for this source before re-activating current revision keys
    db.execute(
        update(ClipAsset)
        .where(ClipAsset.source_id == source.id, ClipAsset.active.is_(True))
        .values(active=False)
    )
    db.flush()

    shot_map = {s.index: s for s in result.shots}
    hygiene = getattr(result, "hygiene", None)
    clean_shot_map: dict[int, tuple[int, int, int]] = {}
    seq_cursor = 0
    for s in sorted(result.shots, key=lambda x: x.index):
        cleaned = frame_hygiene.clean_shot_bounds(
            s.start_frame,
            s.end_frame,
            hygiene,
            apply_opening_cover=True,
        )
        if cleaned is not None:
            seq_cursor += 1
            clean_shot_map[s.index] = (cleaned[0], cleaned[1], seq_cursor)
    created_assets = 0
    dedup_candidates: list[ClipAsset] = []

    for fw in result.frameworks:
        fw_label = FW_LABELS[fw.fw_class]
        sf_label = SUBFORM_LABELS.get(fw.fw_subform, fw.fw_subform)
        role_label = PERSONA_ROLE_LABELS.get(fw.persona_role, fw.persona_role)

        fw_child_assets: list[ClipAsset] = []
        fw_all_tags: list[str] = []

        for g in fw.groups:
            sg_label = SG_LABELS[g.sg_function]
            g_zone_label = SUBJECT_ZONE_LABELS.get(g.subject_zone, g.subject_zone)
            g_intent, _ = intent_registry.register_or_resolve_intent(
                db, source.spu_id, g.sg_function, g.subject_zone, g.canonical_intent,
            )
            g_slot = build_slot_key(g.sg_function, g.subject_zone, g_intent)
            g_policy_label = REPLACE_POLICY_LABELS.get(g.replace_policy, g.replace_policy)
            shot_assets: list[ClipAsset] = []
            surviving_indices: list[int] = []

            for ix in g.shot_indices:
                if ix not in clean_shot_map:
                    continue
                cs, ce, seq_idx = clean_shot_map[ix]
                shot = shot_map[ix]
                surviving_indices.append(ix)
                s_sg_label = SG_LABELS[shot.sg_function]
                s_zone_label = SUBJECT_ZONE_LABELS.get(shot.subject_zone, shot.subject_zone)
                s_intent, _ = intent_registry.register_or_resolve_intent(
                    db, source.spu_id, shot.sg_function, shot.subject_zone, shot.canonical_intent,
                )
                s_slot = build_slot_key(shot.sg_function, shot.subject_zone, s_intent)
                s_policy_label = REPLACE_POLICY_LABELS.get(shot.replace_policy, shot.replace_policy)
                s_type_label = CUT_TYPE_LABELS.get(shot.shot_type, shot.shot_type)
                s_dur_ms = round((ce - cs) * 1000.0 / fps)
                s_tags = clean_action_tags(shot.action_tags, s_intent, s_sg_label)
                s_display = f"{s_sg_label} · {s_intent}"
                s_replaceable = shot.replace_policy in ("FREE", "GROUP_ONLY") or g.replace_policy in ("FREE", "GROUP_ONLY")
                s_clean_hit = _find_clean_media(clean_medias, cs, ce) if s_replaceable else None
                s_media_id = s_clean_hit[0].id if s_clean_hit else media.id
                s_is_clean = s_clean_hit is not None
                s_has_festival = bool(
                    fw.has_festival_timing and not s_is_clean and shot.replace_policy == "LOCKED"
                )
                s_festival_tag = fw.festival_tag if s_has_festival else ""
                s_profile = {
                    "v1": True,
                    "level": "shot",
                    "fw_class": fw.fw_class,
                    "fw_class_label": fw_label,
                    "fw_subform": fw.fw_subform,
                    "fw_subform_label": sf_label,
                    "sg_function": shot.sg_function,
                    "sg_function_label": s_sg_label,
                    "subject_zone": shot.subject_zone,
                    "subject_zone_label": s_zone_label,
                    "canonical_intent": s_intent,
                    "slot_key": s_slot,
                    "replace_policy": shot.replace_policy,
                    "replace_policy_label": s_policy_label,
                    "shot_type": shot.shot_type,
                    "shot_type_label": s_type_label,
                    "action_tags": s_tags,
                    "semantic_markers": [m.model_dump() for m in shot.semantic_markers],
                    "visual_summary": shot.visual_summary,
                    "vo_text": shot.vo_text,
                    "persona": fw.persona,
                    "persona_role": fw.persona_role,
                    "persona_role_label": role_label,
                    "audio_mode": fw.audio_mode,
                    "audio_mode_label": AUDIO_MODE_LABELS.get(fw.audio_mode, fw.audio_mode),
                    "is_aigc": fw.is_aigc,
                    "has_festival_timing": s_has_festival,
                    "festival_tag": s_festival_tag,
                    "context_dependent": fw.context_dependent,
                    "reusability": fw.reusability,
                    "reusability_label": REUSABILITY_LABELS.get(fw.reusability, fw.reusability),
                    "trimmable": g.trimmable,
                    "trimmable_label": TRIMMABLE_LABELS.get(g.trimmable, g.trimmable),
                    "confidence": shot.confidence,
                    "needs_review": shot.confidence < 0.80,
                    "clean_edition": s_is_clean,
                    "subtitle_erased": s_is_clean,
                    "audio_muted": s_is_clean,
                    "clean_engine": s_clean_hit[1] if s_clean_hit else "",
                    "has_original_audio_preview": has_orig_audio,
                    "groups": [s_sg_label, fw_label, "单镜"],
                    "speech": shot.replace_policy == "LOCKED",
                    "visual_group_id": shot.visual_group_id,
                    "copies": shot.copies,
                }
                s_key = f"v1:{source.id}:r{revision.version}:shot:{cs}:{ce}"
                s_groups = [
                    s_sg_label, fw_label, "单镜", shot.sg_function, fw.fw_class,
                    shot.subject_zone, f"rp:{shot.replace_policy}", s_slot,
                ]
                if s_is_clean:
                    s_groups.append("clean:erased")
                if s_has_festival:
                    s_groups.append("flag:festival")
                s_asset = _upsert_asset(
                    db,
                    source_key=s_key,
                    source=source,
                    revision=revision,
                    kind="shot",
                    start_frame=cs,
                    end_frame=ce,
                    first_shot=seq_idx,
                    last_shot=seq_idx,
                    duration_ms=s_dur_ms,
                    media_id=s_media_id,
                    name=f"{fw_label}_{s_sg_label}_{s_intent}",
                    display_name=s_display,
                    category=s_sg_label,
                    subtype=s_zone_label,
                    person=fw.persona if fw.persona != "通用主体" else None,
                    profile=s_profile,
                    groups=s_groups,
                    actions=[(s_intent, cs, ce), *[(tag, cs, ce) for tag in s_tags if tag != s_intent]],
                    terms=[
                        spu_name, source.original_name, fw_label, sf_label, s_sg_label,
                        s_zone_label, s_intent, s_type_label, fw.persona, role_label,
                        shot.visual_summary, shot.vo_text, s_festival_tag, *s_tags,
                        *[m.desc for m in shot.semantic_markers],
                    ],
                )
                s_asset.original = not s_is_clean
                shot_assets.append(s_asset)
                dedup_candidates.append(s_asset)
                created_assets += 1

            if not shot_assets:
                continue
            g_tags = clean_action_tags(g.action_tags, g_intent, sg_label)
            fw_all_tags.extend([g_intent, *g_tags])
            # Do NOT wrap a 1-shot unit in a redundant kind="group" asset; attach the shot directly to its framework.
            if len(shot_assets) == 1:
                fw_child_assets.append(shot_assets[0])
                continue
            g_start = min(s.start_frame for s in shot_assets)
            g_end = max(s.end_frame for s in shot_assets)
            g_first = min(s.first_shot for s in shot_assets)
            g_last = max(s.last_shot for s in shot_assets)
            g_dur_ms = round((g_end - g_start) * 1000.0 / fps)
            g_replaceable = g.replace_policy in ("FREE", "GROUP_ONLY")
            g_clean_hit = _find_clean_media(clean_medias, g_start, g_end) if g_replaceable else None
            g_media_id = g_clean_hit[0].id if g_clean_hit else media.id
            g_is_clean = g_clean_hit is not None
            g_has_festival = bool(
                fw.has_festival_timing and not g_is_clean and g.replace_policy == "LOCKED"
            )
            g_festival_tag = fw.festival_tag if g_has_festival else ""
            g_profile = {
                "v1": True,
                "level": "group",
                "fw_class": fw.fw_class,
                "fw_class_label": fw_label,
                "fw_subform": fw.fw_subform,
                "fw_subform_label": sf_label,
                "sg_function": g.sg_function,
                "sg_function_label": sg_label,
                "subject_zone": g.subject_zone,
                "subject_zone_label": g_zone_label,
                "canonical_intent": g_intent,
                "slot_key": g_slot,
                "replace_policy": g.replace_policy,
                "replace_policy_label": g_policy_label,
                "action_tags": g_tags,
                "asset_pack": g.asset_pack,
                "persona": fw.persona,
                "persona_role": fw.persona_role,
                "persona_role_label": role_label,
                "audio_mode": fw.audio_mode,
                "audio_mode_label": AUDIO_MODE_LABELS.get(fw.audio_mode, fw.audio_mode),
                "is_aigc": fw.is_aigc,
                "has_festival_timing": g_has_festival,
                "festival_tag": g_festival_tag,
                "context_dependent": fw.context_dependent,
                "reusability": fw.reusability,
                "reusability_label": REUSABILITY_LABELS.get(fw.reusability, fw.reusability),
                "trimmable": g.trimmable,
                "trimmable_label": TRIMMABLE_LABELS.get(g.trimmable, g.trimmable),
                "cluster_reason": g.cluster_reason,
                "confidence": g.confidence,
                "needs_review": g.needs_review,
                "doubts": g.doubts,
                "clean_edition": g_is_clean,
                "subtitle_erased": g_is_clean,
                "audio_muted": g_is_clean,
                "clean_engine": g_clean_hit[1] if g_clean_hit else "",
                "has_original_audio_preview": has_orig_audio,
                "groups": [sg_label, fw_label, "镜头组"],
                "visual_group_id": g.visual_group_id,
                "copies": g.copies,
            }
            g_key = f"v1:{source.id}:r{revision.version}:group:{g_start}:{g_end}"
            g_groups = [
                sg_label, fw_label, "镜头组", g.sg_function, fw.fw_class,
                g.subject_zone, f"rp:{g.replace_policy}", g_slot,
            ]
            if g_is_clean:
                g_groups.append("clean:erased")
            if g_has_festival:
                g_groups.append("flag:festival")
            g_asset = _upsert_asset(
                db,
                source_key=g_key,
                source=source,
                revision=revision,
                kind="group",
                start_frame=g_start,
                end_frame=g_end,
                first_shot=g_first,
                last_shot=g_last,
                duration_ms=g_dur_ms,
                media_id=g_media_id,
                name=f"{fw_label}_{sg_label}_{g_intent}",
                display_name=f"{sg_label} · {g_intent}",
                category=sg_label,
                subtype=g_zone_label,
                person=fw.persona if fw.persona != "通用主体" else None,
                profile=g_profile,
                groups=g_groups,
                actions=[(g_intent, g_start, g_end), *[(tag, g_start, g_end) for tag in g_tags if tag != g_intent]],
                terms=[
                    spu_name, source.original_name, fw_label, sf_label, sg_label,
                    g_zone_label, g_intent, g.title, fw.persona, role_label, g_festival_tag,
                    g.cluster_reason, *g_tags,
                    *(shot_map[ix].visual_summary for ix in surviving_indices),
                ],
            )
            g_asset.original = not g_is_clean
            for pos, s_asset in enumerate(shot_assets):
                db.add(ClipAssetMember(parent_id=g_asset.id, position=pos, child_id=s_asset.id))
            fw_child_assets.append(g_asset)
            dedup_candidates.append(g_asset)
            created_assets += 1

        if not fw_child_assets:
            continue
        fw_start = min(c.start_frame for c in fw_child_assets)
        fw_end = max(c.end_frame for c in fw_child_assets)
        fw_first_shot = min(c.first_shot for c in fw_child_assets)
        fw_last_shot = max(c.last_shot for c in fw_child_assets)
        fw_dur_ms = round((fw_end - fw_start) * 1000.0 / fps)
        fw_tags = list(dict.fromkeys(fw_all_tags))[:8]
        fw_shot_vgs = [
            shot_map[ix].visual_group_id
            for g in fw.groups
            for ix in g.shot_indices
            if ix in clean_shot_map and shot_map[ix].visual_group_id
        ]
        fw_vo_text = "".join(
            shot_map[ix].vo_text.strip()
            for g in fw.groups
            for ix in g.shot_indices
            if ix in clean_shot_map and (shot_map[ix].vo_text or "").strip()
        )
        fw_profile = {
            "v1": True,
            "level": "framework",
            "fw_class": fw.fw_class,
            "fw_class_label": fw_label,
            "fw_subform": fw.fw_subform,
            "fw_subform_label": sf_label,
            "action_tags": fw_tags,
            "persona": fw.persona,
            "persona_role": fw.persona_role,
            "persona_role_label": role_label,
            "audio_mode": fw.audio_mode,
            "audio_mode_label": AUDIO_MODE_LABELS.get(fw.audio_mode, fw.audio_mode),
            "visual_pack": fw.visual_pack,
            "is_aigc": fw.is_aigc,
            "has_festival_timing": fw.has_festival_timing,
            "festival_tag": fw.festival_tag,
            "context_dependent": fw.context_dependent,
            "has_price_mechanism": fw.has_festival_timing,
            "replace_policy": "FREE",
            "replace_policy_label": "整段自由互换",
            "reusability": fw.reusability,
            "reusability_label": REUSABILITY_LABELS.get(fw.reusability, fw.reusability),
            "boundary_reason": fw.boundary_reason,
            "confidence": fw.confidence,
            "needs_review": fw.needs_review,
            "reasons": fw.reasons,
            "doubts": fw.doubts,
            "clean_edition": False,
            "subtitle_erased": False,
            "audio_muted": False,
            "clean_engine": "",
            "has_original_audio_preview": has_orig_audio,
            "groups": [fw_label, "框架"],
            "visual_group_id": fw.visual_group_id,
            "shot_vg_sequence": fw_shot_vgs,
            "vo_text": fw_vo_text,
            "copies": fw.copies,
        }
        fw_key = f"v1:{source.id}:r{revision.version}:fw:{fw_start}:{fw_end}"
        fw_groups = [fw_label, "框架", fw.fw_class, "rp:FREE"]
        if fw.has_festival_timing:
            fw_groups.append("flag:festival")
        fw_asset = _upsert_asset(
            db,
            source_key=fw_key,
            source=source,
            revision=revision,
            kind="framework",
            start_frame=fw_start,
            end_frame=fw_end,
            first_shot=fw_first_shot,
            last_shot=fw_last_shot,
            duration_ms=fw_dur_ms,
            media_id=media.id,
            name=f"{fw_label}_{sf_label}_{fw.persona}",
            display_name=f"{fw_label} · {fw.title}",
            category=fw_label,
            subtype=sf_label,
            person=fw.persona if fw.persona != "通用主体" else None,
            profile=fw_profile,
            groups=fw_groups,
            actions=[(tag, fw_start, fw_end) for tag in fw_tags],
            terms=[
                spu_name, source.original_name, fw_label, sf_label,
                fw.title, fw.persona, role_label, fw.festival_tag, fw.visual_pack, fw.boundary_reason,
                *fw_tags, *[SG_LABELS[g.sg_function] for g in fw.groups],
            ],
        )
        for pos, child_asset in enumerate(fw_child_assets):
            db.add(ClipAssetMember(parent_id=fw_asset.id, position=pos, child_id=child_asset.id))
        dedup_candidates.append(fw_asset)
        created_assets += 1

    # Run near-duration (±15%) visual dedup across active material assets
    visual_dedup.apply_near_duration_dedup(db, source, dedup_candidates)

    # Record/update ClipLibraryImport status as ready
    fp = hashlib.sha256(f"v1:{source.id}:{revision.id}:{created_assets}".encode()).hexdigest()
    imp = db.scalar(select(ClipLibraryImport).where(ClipLibraryImport.revision_id == revision.id))
    if imp is None:
        imp = ClipLibraryImport(
            source_id=source.id,
            revision_id=revision.id,
            fingerprint=fp,
            status="ready",
            progress=100,
            count=created_assets,
            errors=[],
        )
        db.add(imp)
    else:
        imp.fingerprint = fp
        imp.status = "ready"
        imp.progress = 100
        imp.count = created_assets
        imp.errors = []
        imp.lease_until = None
        imp.updated_at = utcnow_naive()

    db.flush()
    return created_assets
