"""Turn validated local publications into ordered assets without changing the editor's cuts."""
from __future__ import annotations

import hashlib
import json
import re
import unicodedata
from dataclasses import dataclass, field

from sqlalchemy import delete, select, update
from sqlalchemy.dialects.mysql import insert as mysql_insert
from sqlalchemy.dialects.sqlite import insert as sqlite_insert

from app.models import (
    ClipAsset, ClipAssetAction, ClipAssetGroup, ClipAssetMember, ClipAssetSearchTerm, ClipLibraryMedia,
    ClipNameAllocation, ClipNameCounter, ClipRevision, ClipSource,
)
from pathlib import Path
from app.services.clip_engine import RESIDUAL_FRAMES
from app.services.clip_lab_storage import media_path
from app.services.clip_library_media import Piece
from app.services.v1_engine.catalog_v1 import normalized, prefix_for, allocate  # noqa: E402


class _LegacyActionsStub:
    """Safe no-op compatibility stub after removing Codex 0-token clip_actions."""
    MANIFEST = "action-v1.json"
    ANCHOR_DISTANCE = 0
    cv2 = type("_CV2", (), {"error": Exception})

    @staticmethod
    def examples_path(brand_id: int, spu_id: int) -> Path:
        return media_path(f"ActionExamples/{brand_id}/{spu_id}/examples.json")

    @staticmethod
    def material_units(*_args, **_kwargs) -> list:
        return []

    @staticmethod
    def opening_cover(*_args, **_kwargs):
        return None


actions = _LegacyActionsStub()
def add_library_names(*_args, **_kwargs):
    return None
def apply_catalog(*_args, **_kwargs):
    return None
def clean_color_demo(*_args, **_kwargs):
    return None
WHOLE_NAMES = {
    "narration": "N段式口播",
    "kol": "KOL/KOC推荐",
    "one_take": "一镜到底",
    "interview": "街头采访",
    "promo": "福利促销",
    "drama": "微剧情",
}
FW_TO_SECTION = {
    "FW_NARRATION": "narration",
    "FW_RECOMMEND": "kol",
    "FW_ONE_TAKE": "one_take",
    "FW_INTERVIEW": "interview",
    "FW_PROMO": "promo",
    "FW_DRAMA": "drama",
}
SECTION_TO_FW = {v: k for k, v in FW_TO_SECTION.items()}

UNKNOWN = "常规口播片段"
KOL = WHOLE_NAMES["kol"]
TAKE = WHOLE_NAMES["one_take"]


def normalized(value):
    return unicodedata.normalize("NFKC", value).strip().casefold()


def prefix_for(name):
    value = unicodedata.normalize("NFKC", name)
    value = re.sub(r'[<>:"/\\|?*\x00-\x1f\s]+', "_", value).strip(" ._") or UNKNOWN
    if re.fullmatch(r"(?i)(con|prn|aux|nul|com\d|lpt\d)(\..*)?", value):
        value = "_" + value
    # Reserve space for the number, extension and the filesystem's byte limit.
    return value.encode()[:230].decode("utf-8", "ignore").rstrip(" .")


def allocate(db, asset):
    """One atomic increment per new allocation, in the same transaction as the asset."""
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
            index_elements=["spu_id", "name_key"], set_={"serial": table.serial + 1})
    else:
        stmt = mysql_insert(table).values(**values).on_duplicate_key_update(serial=table.serial + 1)
    db.execute(stmt)
    number = db.scalar(select(table.serial).where(
        table.spu_id == asset.spu_id, table.name_key == key).with_for_update())
    if number > 99999999:
        raise ValueError("该名称的八位编号已用尽")
    row = ClipNameAllocation(asset_id=asset.id, name_key=key, spu_id=asset.spu_id,
                             prefix=prefix, serial=number)
    db.add(row)
    return row


def _supplement_shots(source, bounds, occupied):
    """Load ungrouped actions and the developer's interval-specific search terms."""
    path = actions.examples_path(source.brand_id, source.spu_id)
    if not path.is_file():
        return {}, {}
    try:
        data = json.loads(path.read_bytes())
        if (data["brand_id"], data["spu_id"]) != (source.brand_id, source.spu_id):
            return {}, {}
        keywords = {}
        for row in data.get("action_keywords", []):
            if row["content_sha256"] == source.content_sha256:
                key = (row["start_frame"], row["end_frame"], row["name"])
                keywords.setdefault(key, []).extend(row["keywords"])
        bank = [(int(e["signature"], 16), actions.Action.model_validate(e)) for e in data["examples"]]
        found = {}
        if bank:
            for n, images in actions.samples(media_path(source.work_key), bounds):
                if n in occupied:
                    continue
                distance, _, match = actions._recognize(int(actions.signature(images), 16), bank)
                if match and distance <= actions.ANCHOR_DISTANCE:
                    unit = dict(category=["使用演示", match.category], name=match.name, children=[])
                    add_library_names(unit)
                    found[n] = unit
        return found, keywords
    except (OSError, KeyError, IndexError, TypeError, ValueError, ZeroDivisionError, actions.cv2.error):
        return {}, {}


@dataclass
class Entry:
    kind: str
    first: int
    last: int
    start: int
    end: int
    data: dict
    original: bool
    slices: list[tuple[Piece, int, int]]
    children: list[Entry] = field(default_factory=list)
    # A clean edition can replace the default file without changing the logical asset's key.
    from_original: bool = False

    def ordered_actions(self):
        if self.children:
            for child in self.children:
                for word, a, b in child.ordered_actions():
                    if a < self.end and b > self.start:
                        yield word, max(a, self.start), min(b, self.end)
        elif spans := self.data.get("profile", {}).get("spans"):
            for part in spans:
                for word in part["name"].split("_"):
                    yield word, part["start"], part["end"]
        elif self.data["name"] not in (UNKNOWN, *WHOLE_NAMES.values()):
            for word in self.data["name"].split("_"):
                yield word, self.start, self.end


def _cover(pieces, start, end):
    """Use the earliest published usable file for each frame; never pad gaps."""
    pos, result = start, []
    while pos < end:
        piece = next((item for item in pieces if item.start <= pos < item.end), None)
        if not piece:
            return []
        stop = min(end, piece.end)
        result.append((piece, pos, stop))
        pos = stop
    return result


def _apply_editions(items, editions):
    """Resolve versions after classification. Never rebuild a protected parent from its children."""
    if not editions:
        return
    speech = [(item.start, item.end) for item in items if item.kind == "shot"
              and (item.data.get("profile") or {}).get("speech")]
    by_start = {p.start: p for p in editions if not any(a < p.end and p.start < b for a, b in speech)}
    for entry in items:
        if (entry.kind not in ("shot", "part", "demo") or entry.data.get("retain_section")
                or (entry.data.get("profile") or {}).get("speech")):
            continue
        wanted = "keep_audio" if entry.data["name"] == UNKNOWN else "silent"
        selected = []
        for _, start, end in entry.slices:
            pos = start
            while pos < end:
                piece = by_start.get(pos) or next((p for p in by_start.values() if p.start < pos < p.end), None)
                if not piece or piece.edition != wanted or piece.end <= pos:
                    break
                stop = min(end, piece.end)
                selected.append((piece, pos, stop))
                pos = stop
            if pos < end:
                break
        else:
            if selected:
                entry.from_original = entry.original
                entry.original = False
                entry.slices = selected


def _v1_timeline_entries(source, revision, bounds):
    """Build contiguous L1/L2 timeline entries directly from latest v1.2 payload."""
    from app.database import SessionLocal
    from app.services.v1_engine import catalog_v1
    from app.services.v1_engine.taxonomy import (
        FW_LABELS,
        SG_LABELS,
        build_slot_key,
        clean_action_tags,
        normalize_fw_code,
    )

    with SessionLocal() as _db:
        payload = catalog_v1.latest_v1_payload(_db, source.id, revision.id)
    if not isinstance(payload, dict) or not (payload.get("frameworks") or []):
        return None

    n_shots = max(0, len(bounds) - 1)
    if n_shots == 0:
        return None

    shot_map: dict[int, dict] = {}
    for raw_s in payload.get("shots") or []:
        if isinstance(raw_s, dict) and raw_s.get("index") is not None:
            try:
                shot_map[int(raw_s["index"])] = raw_s
            except (TypeError, ValueError):
                continue

    def _make_shot_entry(ix: int, fw_info: dict, g_info: dict | None = None) -> Entry:
        a, b = bounds[ix - 1], bounds[ix]
        raw_s = shot_map.get(ix) or {}
        sg_fn = str(raw_s.get("sg_function") or (g_info or {}).get("sg_function") or "SG_DEMO")
        zone = str(raw_s.get("subject_zone") or (g_info or {}).get("subject_zone") or "ZONE_FACE")
        intent = str(raw_s.get("canonical_intent") or (g_info or {}).get("canonical_intent") or raw_s.get("visual_summary") or SG_LABELS.get(sg_fn, "画面展示"))
        sg_label = SG_LABELS.get(sg_fn, sg_fn)
        policy = str(raw_s.get("replace_policy") or (g_info or {}).get("replace_policy") or "FREE")
        audio_mode = str(fw_info.get("audio_mode") or "VOICEOVER")
        slot_key = build_slot_key(sg_fn, zone, intent)
        tags = clean_action_tags(raw_s.get("action_tags") or (g_info or {}).get("action_tags") or [], intent, sg_label)
        name = f"{sg_label} · {intent}" if intent else sg_label
        kind = "fragment" if b - a <= RESIDUAL_FRAMES else "shot"
        profile = {
            "v1": True,
            "level": "shot",
            "fw_class": fw_info["fw_class"],
            "fw_subform": fw_info["fw_subform"],
            "sg_function": sg_fn,
            "subject_zone": zone,
            "canonical_intent": intent,
            "slot_key": slot_key,
            "replace_policy": policy,
            "audio_mode": audio_mode,
            "reusability": fw_info["reusability"],
            "persona": fw_info["persona"],
            "persona_role": fw_info["persona_role"],
            "has_festival_timing": fw_info["has_festival_timing"],
            "festival_tag": fw_info["festival_tag"],
            "action_tags": tags,
            "vo_text": str(raw_s.get("vo_text") or ""),
            "speech": policy == "LOCKED",
            "clean_edition": False,
            "visual_group_id": str(raw_s.get("visual_group_id") or ""),
            "copies": list(raw_s.get("copies") or []),
        }
        return Entry(
            kind, ix, ix, a, b,
            {"name": name, "category": [FW_LABELS.get(fw_info["fw_class"], sg_label)], "profile": profile},
            True, [], [],
        )

    shot_entries: dict[int, Entry] = {}
    group_entries: list[Entry] = []
    for fw in payload.get("frameworks") or []:
        if not isinstance(fw, dict):
            continue
        fw_class, fw_subform = normalize_fw_code(fw.get("fw_class"), fw.get("fw_subform"))
        fw_info = {
            "fw_class": fw_class,
            "fw_subform": fw_subform,
            "audio_mode": str(fw.get("audio_mode") or "VOICEOVER"),
            "reusability": str(fw.get("reusability") or "STANDALONE"),
            "persona": str(fw.get("persona") or ""),
            "persona_role": str(fw.get("persona_role") or "GENERIC"),
            "has_festival_timing": bool(fw.get("has_festival_timing") or fw.get("has_price_mechanism")),
            "festival_tag": str(fw.get("festival_tag") or ""),
        }
        for g in fw.get("groups") or []:
            if not isinstance(g, dict):
                continue
            ixs = sorted({
                int(x) for x in (g.get("shot_indices") or [])
                if str(x).isdigit() and 1 <= int(x) <= n_shots
            })
            if not ixs:
                continue
            # Ensure contiguous slice inside group
            contiguous = ixs == list(range(ixs[0], ixs[-1] + 1))
            g_children: list[Entry] = []
            for ix in ixs:
                if ix not in shot_entries:
                    shot_entries[ix] = _make_shot_entry(ix, fw_info, g)
                g_children.append(shot_entries[ix])
            if contiguous and len(g_children) >= 2:
                g_sg = str(g.get("sg_function") or "SG_DEMO")
                g_zone = str(g.get("subject_zone") or "ZONE_FACE")
                g_intent = str(g.get("canonical_intent") or g.get("title") or SG_LABELS.get(g_sg, "镜头组"))
                g_sg_label = SG_LABELS.get(g_sg, g_sg)
                g_policy = str(g.get("replace_policy") or "GROUP_ONLY")
                g_slot = build_slot_key(g_sg, g_zone, g_intent)
                g_tags = clean_action_tags(g.get("action_tags") or [], g_intent, g_sg_label)
                g_vg_id = str(g.get("visual_group_id") or "")
                g_copies = list(g.get("copies") or [])
                if not g_copies:
                    for ch in g_children:
                        g_copies.extend((ch.data.get("profile") or {}).get("copies") or [])
                g_profile = {
                    "v1": True,
                    "level": "group",
                    "fw_class": fw_info["fw_class"],
                    "fw_subform": fw_info["fw_subform"],
                    "sg_function": g_sg,
                    "subject_zone": g_zone,
                    "canonical_intent": g_intent,
                    "slot_key": g_slot,
                    "replace_policy": g_policy,
                    "audio_mode": fw_info["audio_mode"],
                    "reusability": fw_info["reusability"],
                    "persona": fw_info["persona"],
                    "persona_role": fw_info["persona_role"],
                    "has_festival_timing": fw_info["has_festival_timing"],
                    "festival_tag": fw_info["festival_tag"],
                    "action_tags": g_tags,
                    "speech": g_policy == "LOCKED",
                    "clean_edition": False,
                    "visual_group_id": g_vg_id,
                    "copies": g_copies,
                }
                group_entries.append(Entry(
                    "demo", ixs[0], ixs[-1], g_children[0].start, g_children[-1].end,
                    {
                        "name": f"{g_sg_label} · {g_intent}" if g_intent else g_sg_label,
                        "category": [FW_LABELS.get(fw_info["fw_class"], g_sg_label)],
                        "profile": g_profile,
                    },
                    True, [], g_children,
                ))

    default_fw = {
        "fw_class": "FW_NARRATION", "fw_subform": "FAST_PITCH", "audio_mode": "VOICEOVER",
        "reusability": "STANDALONE", "persona": "", "persona_role": "GENERIC",
        "has_festival_timing": False, "festival_tag": "",
    }
    for ix in range(1, n_shots + 1):
        if ix not in shot_entries:
            shot_entries[ix] = _make_shot_entry(ix, default_fw, None)
    return [*[shot_entries[ix] for ix in range(1, n_shots + 1)], *group_entries]


def entries(source, revision, protected, labels, pieces, originals, errors, *, timeline=False, editions=()):
    """The target timeline uses the same units even before their media is published."""
    bounds = [0, *revision.cuts, source.stream_info["frame_count"]]
    if timeline:
        v1_items = _v1_timeline_entries(source, revision, bounds)
        if v1_items is not None:
            return v1_items
    barriers = {f for item in protected for f in (item.start_frame, item.end_frame)}
    units = actions.material_units(source, revision, barriers)
    by_shot, groups, covered = {}, [], set()
    # Prefer v1.1 multimodal framework/shot names when available for this revision.
    v1_fw_ranges = []
    if timeline:
        try:
            from app.database import SessionLocal
            from app.services.v1_engine import catalog_v1
            from app.services.v1_engine.taxonomy import FW_LABELS, SG_LABELS
            with SessionLocal() as _db:
                _payload = catalog_v1.latest_v1_payload(_db, source.id, revision.id)
            if isinstance(_payload, dict):
                v1_fw_ranges = _payload.get("frameworks") or []
                shot_name_map = {}
                for _s in (_payload.get("shots") or []):
                    _sg = SG_LABELS.get(_s.get("sg_function", ""), _s.get("sg_function", ""))
                    _ci = _s.get("canonical_intent") or _s.get("visual_summary") or ""
                    _idx = _s.get("index")
                    if _idx is not None:
                        shot_name_map[int(_idx)] = f"{_sg} · {_ci}" if _ci else (_sg or UNKNOWN)
                for _fw in v1_fw_ranges:
                    _fw_label = FW_LABELS.get(_fw.get("fw_class", ""), _fw.get("fw_class", ""))
                    _fw_title = _fw.get("title") or _fw.get("persona") or ""
                    _display = f"{_fw_label} · {_fw_title}" if _fw_title else (_fw_label or UNKNOWN)
                    for _g in (_fw.get("groups") or []):
                        _g_sg = SG_LABELS.get(_g.get("sg_function", ""), "")
                        _g_ci = _g.get("canonical_intent") or _g.get("title") or ""
                        _g_name = f"{_g_sg} · {_g_ci}" if (_g_sg and _g_ci) else (_g_ci or _display)
                        for _ix in (_g.get("shot_indices") or []):
                            _ix_int = int(_ix)
                            if _ix_int not in by_shot:
                                by_shot[_ix_int] = {
                                    "name": shot_name_map.get(_ix_int, _g_name),
                                    "category": [_fw_label or _g_sg or UNKNOWN],
                                }
                            covered.add(_ix_int)
        except Exception:
            pass
    for unit in units:
        first, last = unit["first_shot"], unit["last_shot"]
        covered.update(range(first, last + 1))
        if first == last:
            by_shot[first] = unit
        else:
            groups.append(unit)
            for part in unit.get("parts") or [unit]:
                for shot in part["children"]:
                    by_shot[shot["shot"]] = dict(shot, category=part["category"])
    singles, keywords = _supplement_shots(source, bounds, covered)
    by_shot.update(singles)
    spans = {n: item for item in protected for n in range(item.first_shot, item.last_shot + 1)}
    result, shots, folded = [], {}, {}
    cover = actions.opening_cover(bounds, barriers)
    for n, (a, b) in enumerate(zip(bounds, bounds[1:]), 1):
        span = spans.get(n)
        if n == 1 and cover and not timeline:
            continue
        if span and span.kind == "one_take":
            continue
        data = by_shot.get(n, dict(name=UNKNOWN, category=[UNKNOWN]))
        start, end = data.get("start_frame", a), data.get("end_frame", b)
        if not 0 <= start < end <= bounds[-1]:
            raise ValueError("原料索引区间无效")
        if span:
            original = originals.get(span.start_frame)
            slices = _cover([original], start, end) if original else []
        else:
            slices = _cover(pieces, start, end)
        if not slices and not timeline:
            if data.get("review_range") and any(p.start < end and p.end > start for p in pieces):
                errors.append(f"第 {n} 镜原料区间 [{start},{end}) 尚未覆盖完整")
            continue
        kind = "fragment" if end - start <= RESIDUAL_FRAMES else "shot"
        if terms := keywords.get((start, end, data["name"])):
            data = dict(data, search_terms=[*data.get("search_terms", []), *terms])
        if span and span.kind in ("interview", "promo"):
            data = dict(data, retain_section=True)
        item = Entry(kind, n, n, start, end, data, bool(span), slices)
        shots[n] = item
        result.append(item)

    def group(unit, kind):
        first, last = unit["first_shot"], unit["last_shot"]
        children = [shots.get(n) for n in range(first, last + 1)]
        if unit.get("parts"):
            children = [shots.get(part["first_shot"]) if part["first_shot"] == part["last_shot"]
                        else group(part, "part") for part in unit["parts"]]
        if not all(children):
            return None
        if (children[0].start != unit["start_frame"] or children[-1].end != unit["end_frame"]
                or any(l.end != r.start or l.original != r.original for l, r in zip(children, children[1:]))):
            raise ValueError("组合成员区间不连续")
        slices = []
        for child in children:
            if child.kind != "fragment":
                for piece, a, b in child.slices:
                    if slices and slices[-1][0] == piece and slices[-1][2] == a:
                        slices[-1] = (piece, slices[-1][1], b)
                    else:
                        slices.append((piece, a, b))
        if not slices and not timeline:
            return None
        if keywords:
            terms = [t for child in children for t in child.data.get("search_terms", [])]
            unit = dict(unit, search_terms=list(dict.fromkeys([*unit.get("search_terms", []), *terms])))
        if children[0].data.get("retain_section"):
            unit = dict(unit, retain_section=True)
        entry = Entry(kind, first, last, unit["start_frame"], unit["end_frame"],
                      unit, children[0].original, slices, children)
        result.append(entry)
        return entry

    for unit in groups:
        before = len(result)
        outer = group(unit, "demo")
        if outer:
            folded[outer.first] = outer
        else:
            for part in result[before:]:
                folded[part.first] = part
    apply_catalog(source, bounds, barriers, shots, result, folded)
    for item in protected:
        a, b = item.start_frame, item.end_frame
        if a not in originals and not timeline:
            continue
        name = WHOLE_NAMES[item.kind]
        children = []
        if item.kind != "one_take":
            n = item.first_shot
            while n <= item.last_shot:
                child = folded.get(n) or shots[n]
                children.append(child)
                n = child.last + 1
        data = dict(name=name, category=[name], person=labels.get((a, b)))
        result.append(Entry(item.kind, item.first_shot, item.last_shot, a, b, data, True,
                            [] if timeline else [(originals[a], a, b)], children))
    if timeline and cover and 1 not in folded and 2 not in folded and 1 in shots and 2 in shots:
        # A cover is meaningful only as part of the remix opening, never as a library asset.
        result.append(Entry("demo", 1, 2, 0, bounds[2], dict(name="开场", category=["开场引导"]),
                            False, [], [shots[1], shots[2]]))
    _apply_editions(result, editions)
    if editions:
        clean_color_demo(result)
    return result


def _identity(source, revision, item):
    # Whole originals survive re-numbering. Only their membership depends on the editor revision.
    scope = "whole" if item.kind in WHOLE_NAMES else revision.id
    if source.destination == "material":
        # Preserve usage counts, removals and filenames on unchanged intervals after proofreading.
        scope = "material"
    original = item.original or item.from_original
    return f"{source.spu_id}/{source.id}/{scope}/{item.kind}/{int(original)}/{item.start}/{item.end}"


def _publish_one(db, source, revision, times, item, asset, media, children):
    data = item.data
    slices = [[media[p.key].id, a, b] for p, a, b in item.slices]
    if not asset:
        asset = ClipAsset(source_key=_identity(source, revision, item), spu_id=source.spu_id,
                          source_id=source.id, created_by=revision.created_by, kind=item.kind,
                          start_frame=item.start, end_frame=item.end, original=item.original,
                          slices=slices, name_key="", name=data["name"])
        db.add(asset)
    elif asset.deleted_at:
        return None
    if asset.name == UNKNOWN:
        asset.name = data["name"]
    # A second publication may repair a missing file, but cannot silently replace a valid edit.
    if asset.original != item.original or any(p.edition for p, _, _ in item.slices):
        asset.original = item.original
        asset.slices = slices
    elif asset.slices != slices and not {mid for mid, _, _ in asset.slices}.issubset(m.id for m in media.values()):
        asset.slices = slices
    asset.active = True
    asset.revision_id = revision.id
    asset.first_shot, asset.last_shot = item.first, item.last
    asset.duration_ms = max(1, round(sum(times[b] - times[a] for _, a, b in item.slices)))
    keep_name = asset.name != data["name"]
    if not keep_name:
        asset.display_name = data.get("display_name", asset.name)
        asset.category = data["category"][0]
        asset.subtype = data["category"][1] if len(data["category"]) > 1 else None
    asset.review_range = data.get("review_range")
    asset.person = data.get("person")
    asset.family_key = data.get("family_key")
    asset.origin_key = data.get("origin_key")
    asset.origin_candidates = data.get("origin_candidates", [])
    db.flush()
    if item.kind != "fragment":
        allocate(db, asset)
    db.execute(delete(ClipAssetMember).where(ClipAssetMember.parent_id == asset.id))
    for i, child in enumerate(children):
        if child:
            db.add(ClipAssetMember(parent_id=asset.id, position=i, child_id=child.id))
    if not keep_name:
        for model in (ClipAssetAction, ClipAssetSearchTerm, ClipAssetGroup):
            db.execute(delete(model).where(model.asset_id == asset.id))
        asset.profile = data.get("profile")
        if asset.profile and asset.profile["spans"]:
            asset.profile = dict(asset.profile, spans=[
                dict(p, duration_ms=max(1, round(times[p["end"]] - times[p["start"]])))
                for p in asset.profile["spans"]])
        for group in sorted({asset.category, *(asset.profile or {}).get("groups", [])}):
            db.add(ClipAssetGroup(asset_id=asset.id, group_name=group))
        for i, (word, a, b) in enumerate(item.ordered_actions()):
            db.add(ClipAssetAction(asset_id=asset.id, position=i, action=word, start_frame=a, end_frame=b))
        terms = [asset.category, asset.name, asset.display_name, *data.get("search_terms", [])]
        if asset.person:
            terms.append(asset.person)
        for word in sorted({normalized(t) for t in terms if t and len(t) <= 160}):
            db.add(ClipAssetSearchTerm(asset_id=asset.id, term=word))
    return asset


def publish(db, source, revision, times, items):
    """Caller fences the lease and takes a write lock before loading previous publications."""
    db.execute(update(ClipSource).where(ClipSource.id == source.id)
               .values(updated_at=ClipSource.updated_at))
    existing = {a.source_key: a for a in db.scalars(select(ClipAsset).where(
        ClipAsset.source_id == source.id).execution_options(include_deleted=True).with_for_update())}
    files = {m.storage_key: m for m in db.scalars(select(ClipLibraryMedia).where(
        ClipLibraryMedia.source_id == source.id).with_for_update())}
    media = {}
    for item in items:
        for p, _, _ in item.slices:
            if p.key in media:
                continue
            row = files.get(p.key)
            if not row:
                row = ClipLibraryMedia(source_id=source.id, storage_key=p.key, job_id=p.job_id,
                                       start_frame=p.start, end_frame=p.end)
                db.add(row)
            if (row.start_frame, row.end_frame) != (p.start, p.end):
                raise ValueError("媒体文件与历史区间冲突")
            row.stamp = p.stamp
            media[p.key] = row
    db.flush()
    saved = {}
    for entry in items:
        saved[id(entry)] = _publish_one(db, source, revision, times, entry,
            existing.get(_identity(source, revision, entry)), media, [saved[id(c)] for c in entry.children])
    live = {a.id for a in saved.values() if a}
    for asset in existing.values():
        if (source.destination == "material" or asset.revision_id == revision.id) and asset.id not in live:
            asset.active = False
        elif (revision.version == source.version and asset.original and asset.id not in live
              and asset.kind in WHOLE_NAMES):
            asset.active = False
    db.flush()
    # Compare complete intervals, never the relative publication order of two workers.
    versions = dict(db.execute(select(ClipRevision.id, ClipRevision.version)
                               .where(ClipRevision.source_id == source.id)).all())
    assets = list(db.scalars(select(ClipAsset).where(ClipAsset.source_id == source.id,
                                                     ClipAsset.active.is_(True))))
    coverage = {}
    for version in sorted(versions.values(), reverse=True):
        current = [a for a in assets if versions[a.revision_id] == version]
        for asset in current:
            pos = asset.start_frame
            for a, b in sorted(coverage.items()):
                if a > pos:
                    break
                pos = max(pos, b)
            if pos >= asset.end_frame or (asset.original and version != source.version):
                asset.active = False
        for asset in current:
            if asset.active and asset.kind in ("shot", *WHOLE_NAMES):
                coverage[asset.start_frame] = max(asset.end_frame, coverage.get(asset.start_frame, 0))
    return len(live)
