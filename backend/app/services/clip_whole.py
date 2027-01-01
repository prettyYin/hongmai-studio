"""Whole-original alternatives for the studio, on the first archive's frame grid."""
from dataclasses import dataclass, field
from functools import lru_cache
from itertools import combinations
import logging
import re

import numpy as np

from types import SimpleNamespace
from app.services import clip_engine, clip_originals, clip_presenter
from app.services import clip_candidates as match, clip_remix as remix

# Current rule: swap strictly within the same framework class (A->A1, B->B1).
# Set to "cross_class" in the future to allow flexible recomposition (A2+C+E+F).
FW_COMPAT_MODE = "same_class"
WHOLE_OVERLAP_REJECT_RATIO = 0.50
_GENERIC_PERSONAS = {"", "通用主体", "未命名", "未知", "通用"}


def _asset_section(asset) -> str | None:
    if not asset:
        return None
    if asset.kind in remix.clip_library.WHOLE_NAMES:
        return asset.kind
    prof = asset.profile or {}
    if asset.kind == "framework" and prof.get("v1"):
        return remix.clip_library.FW_TO_SECTION.get(prof.get("fw_class"))
    return None


def _norm_persona(name: str | None) -> str:
    val = re.sub(r"[\s@]+", "", str(name or "")).strip().lower()
    if val in _GENERIC_PERSONAS or "通用" in val:
        return ""
    return val

clip_visual = SimpleNamespace(frames=lambda *_a, **_k: None, same=lambda *_a, **_k: False)
clip_groups = SimpleNamespace(reused=lambda a, b: bool(a.get("signature") and a.get("signature") == b.get("signature")))
from app.services.clip_lab_storage import media_path
from app.services.clip_combinations import Pick


@dataclass
class Segment:
    movie: object
    span: tuple
    kind: str
    asset: object = None
    group: dict = field(default_factory=dict)
    person: str | None = None
    faces: list = field(default_factory=list)
    identities: set = field(default_factory=set)
    duplicate_of: tuple | None = None

    @property
    def key(self):
        return (self.movie.source.id, *self.span)


@lru_cache(maxsize=192)
def audible(path, stamp):
    samples = clip_engine._run([clip_engine._tool("ffmpeg"), "-v", "error", "-nostdin",
                                "-i", str(path), "-vn", "-ac", "1", "-ar", "8000", "-f", "s16le", "-"])
    pcm = np.frombuffer(samples, dtype="<i2").astype(float)
    return bool(pcm.size and np.sqrt(np.mean(pcm**2)) > 32)


def warm_recent(stopping):
    """Warm the web process's versioned caches without holding a DB session during decoding."""
    from sqlalchemy import select
    from app.database import SessionLocal
    from app.models import ClipSource

    with SessionLocal() as db:
        ids = list(db.scalars(select(ClipSource.id).where(
            ClipSource.work_key.is_not(None), ClipSource.removed_at.is_(None)
        ).order_by(ClipSource.id.desc()).limit(16)))
    for source_id in ids:
        if stopping():
            return
        try:
            with SessionLocal() as db:
                source = db.get(ClipSource, source_id)
                if not source:
                    continue
                movie = remix.movie(db, source)
            clip_visual.frames(movie)
            for item in movie.ranges:
                if stopping():
                    return
                if item.kind == "kol":
                    clip_presenter.samples(movie, (item.start_frame, item.end_frame))
                if source.destination != "benchmark" and source.stream_info["has_audio"]:
                    path = clip_originals.asset_path(source, item)
                    if path.is_file():
                        audible(path, remix.media.stamp(path))
        except (OSError, KeyError, IndexError, ValueError, clip_engine.ClipEngineError):
            logging.getLogger(__name__).debug("Skipped preview warmup for source %s", source_id)


def compatible(main, entry, candidate, files):
    movie = candidate.movie
    a, b = candidate.span
    src = movie.source.stream_info
    dst = main.source.stream_info
    if abs((src["width"]/src["height"])/(dst["width"]/dst["height"])-1) > .04:
        return False
    if FW_COMPAT_MODE == "same_class" and candidate.kind != entry.kind:
        return False
    if FW_COMPAT_MODE == "cross_class" and "promo" in (candidate.kind, entry.kind) and candidate.kind != entry.kind:
        return False
    cand_prof = (candidate.asset.profile or {}) if candidate.asset else {}
    if cand_prof.get("v1") and candidate.asset.kind == "framework":
        if str(cand_prof.get("reusability") or "STANDALONE") == "CONTEXT_BOUND":
            return False
        cand_fest = bool(cand_prof.get("has_festival_timing") or cand_prof.get("has_price_mechanism"))
        target_range = next((r for r in main.ranges if r.start_frame == entry.start and r.end_frame == entry.end), None)
        target_fest = bool(getattr(target_range, "has_festival_timing", False))
        if cand_fest:
            if not target_fest:
                return False
            c_tag = str(cand_prof.get("festival_tag") or "").strip()
            t_tag = str(getattr(target_range, "festival_tag", "") or "").strip()
            if c_tag and t_tag and c_tag != t_tag:
                return False
        if candidate.kind != "one_take" or not entry.start:
            if not src.get("has_audio"):
                return False
        return True
    if candidate.kind != entry.kind:
        return False
    if candidate.kind != "one_take" or not entry.start:
        if not src["has_audio"] or not audible(media_path(files[0]["key"]), files[0]["stamp"]):
            return False
    say = movie.speech(a, b)
    if candidate.kind == "kol":
        if not say and candidate.group.get("speech_ratio", 0) < .15:
            return False
        if not entry.start and re.match("接下来|然后|其次|最后", say):
            return False
        if entry.end < len(main.times)-1 and re.search("最后总结|本期到这里|下期再见", say):
            return False
    elif candidate.kind == "one_take" and entry.start:
        lead = main.speech_between([max(0, main.times[entry.start]-2300), main.times[entry.start]])
        if any(scene in lead and scene not in say for scene in ("婚礼现场", "在车站", "在室内")):
            return False
    return True


def same_recording(a, b):
    # Retiming the entire recording changes absolute frame counts, but not
    # relative cut positions or the ordered midpoint signatures. Allow a
    # frame of rounding at each cut, never a match by rhythm alone.
    fields = {"lengths", "signature", "duration_ms"}
    if not (fields <= a.keys() and fields <= b.keys() and a["signature"] and b["signature"]):
        return False
    x, y = a["lengths"], b["lengths"]
    if len(x) < 4 or len(x) != len(y) or len(a["signature"]) != len(b["signature"]):
        return False
    if min(x) <= 0 or min(y) <= 0:
        return False
    if np.max(np.abs(np.cumsum(x)/sum(x) - np.cumsum(y)/sum(y))) > 1/sum(x) + 1/sum(y):
        return False
    normalized = dict(b, lengths=x, duration_ms=a["duration_ms"])
    return clip_groups.reused(a, normalized)


def collect(inputs, targets, footage):
    """Deduplicate different publications of one recommendation. Faces only
    constrain co-occurrence, never merge separate recordings into one picture."""
    main = inputs.main
    group_maps = {}
    def segment(movie, kind, span, asset=None):
        seg = Segment(movie, span, kind, asset)
        if kind == "kol":
            sid = movie.source.id
            if sid not in group_maps:
                job = clip_originals.latest_group_job(inputs.db, sid, ready=True)
                group_maps[sid] = {(g["start_frame"], g["end_frame"]): g
                                   for g in (job.result["groups"] if job else [])}
            seg.group = group_maps[sid].get(span, {})
            prof = (asset.profile or {}) if asset else {}
            if not (prof.get("v1") and prof.get("persona")):
                try:
                    seg.faces = clip_presenter.samples(movie, span)
                except Exception:
                    seg.faces = []
            seg.person = (asset.person if asset else None) or prof.get("persona") or None
            if not _norm_persona(seg.person):
                seg.person = None
            seg.identities.add("person/" + str(seg.key))
        return seg

    all_assets = list(inputs.assets.values())
    retained = {}
    candidates = []
    for entry in targets:
        span = entry.start, entry.end
        parent = next((a for a in all_assets if a.source_id == main.source.id and _asset_section(a) == entry.kind
                       and (a.start_frame, a.end_frame) == span), None)
        if parent is None:
            r_meta = next((r for r in main.ranges if r.start_frame == entry.start and r.end_frame == entry.end), None)
            if r_meta is not None:
                parent = remix.ClipAsset(
                    source_id=main.source.id, start_frame=entry.start, end_frame=entry.end,
                    kind="framework", person=getattr(r_meta, "persona", None) or None,
                    profile={
                        "v1": True, "fw_class": getattr(r_meta, "fw_class", "FW_NARRATION"),
                        "persona": getattr(r_meta, "persona", ""),
                        "has_festival_timing": getattr(r_meta, "has_festival_timing", False),
                        "festival_tag": getattr(r_meta, "festival_tag", ""),
                        "reusability": getattr(r_meta, "reusability", "STANDALONE"),
                    },
                )
        retained[entry.start] = segment(main, entry.kind, span, parent)
    kinds = {e.kind for e in targets}
    for a in all_assets:
        sec = _asset_section(a)
        is_whole_cand = sec is not None and (a.original or (a.kind == "framework" and (a.profile or {}).get("v1")))
        if not is_whole_cand or a.source_id == main.source.id:
            continue
        if FW_COMPAT_MODE == "same_class" and sec not in kinds:
            continue
        donor_src = inputs.sources.get(a.source_id)
        if donor_src is None or donor_src.destination != "material":
            continue
        try:
            view = match.View(a)
            inputs.resolve(view)
            candidates.append(segment(inputs.donor(view), sec, (view.start, view.end), a))
        except (OSError, ValueError, KeyError, IndexError, clip_engine.ClipEngineError):
            continue
    for left, right in combinations([*retained.values(), *candidates], 2):
        if left.kind != right.kind:
            continue
        reused = same_recording(left.group, right.group)
        if reused and right.movie is not main and not right.duplicate_of:
            right.duplicate_of = left.duplicate_of or left.key
        if left.kind != "kol":
            continue
        lp, rp = _norm_persona(left.person), _norm_persona(right.person)
        named = bool(lp and rp)
        same_face = bool(left.faces and right.faces and clip_presenter.same(left.faces, right.faces))
        if (reused or (named and lp == rp) or same_face):
            # A pair-specific conflict also covers an unknown retained presenter.
            key = f"person/{left.key}/{right.key}"
            left.identities.add(key)
            right.identities.add(key)
    return retained, candidates


def visual_id(entry, key):
    return remix.digest([entry.end, "whole", key])


def framework_overlap_stats(whole_view, movie, main, copies) -> tuple[float, float, tuple[tuple[object, int], ...]]:
    """Compute (overlap_ratio, overlap_ms, shot_durations) for a whole-framework candidate against the entire original."""
    total_ms = max(1.0, float(movie.times[whole_view.end] - movie.times[whole_view.start]))
    raw_items = [c for c in (whole_view.profile.get("copies") or []) if isinstance(c, dict)]

    # Build deduplicated per-shot visual durations for batch diversity drill-down
    vg_spans: list[tuple[int, int, str]] = []
    for item in raw_items:
        tok = item.get("token")
        if isinstance(tok, str) and tok.startswith("vg_"):
            x = max(whole_view.start, int(item.get("start") or 0))
            y = min(whole_view.end, int(item.get("end") or 0))
            if x < y:
                vg_spans.append((x, y, tok))
    vg_spans.sort()
    dur_by_key: dict[object, float] = {}
    last_cov = whole_view.start
    covered_ms = 0.0
    for x, y, tok in vg_spans:
        if y > last_cov:
            seg_ms = float(movie.times[y] - movie.times[max(last_cov, x)])
            if seg_ms > 0:
                key = ("vg", tok)
                dur_by_key[key] = dur_by_key.get(key, 0.0) + seg_ms
                covered_ms += seg_ms
            last_cov = y
    uncovered_ms = total_ms - covered_ms
    if uncovered_ms > 50.0:
        fallback_key = (movie.source.id, whole_view.start, whole_view.end)
        dur_by_key[fallback_key] = dur_by_key.get(fallback_key, 0.0) + uncovered_ms
    shot_durations = tuple((k, round(ms)) for k, ms in dur_by_key.items() if round(ms) > 0)

    if movie.source.id == main.source.id:
        return 1.0, total_ms, shot_durations

    overlap_spans: list[tuple[int, int]] = []
    for item in raw_items:
        tok = item.get("token")
        if isinstance(tok, str) and tok.startswith("vg_"):
            if copies.get(tok):
                x = max(whole_view.start, int(item.get("start") or 0))
                y = min(whole_view.end, int(item.get("end") or 0))
                if x < y:
                    overlap_spans.append((x, y))
        else:
            delta = int(item.get("offset") or 0) - int(item.get("start") or 0)
            for a, b in copies.get(tok, ()):
                x = max(whole_view.start, int(item.get("start") or 0), a - delta)
                y = min(whole_view.end, int(item.get("end") or 0), b - delta)
                if x < y:
                    overlap_spans.append((x, y))
    last = whole_view.start
    overlap_ms = 0.0
    for x, y in sorted(overlap_spans):
        if y > last:
            overlap_ms += float(movie.times[y] - movie.times[max(last, x)])
            last = y
    overlap_ratio = min(1.0, overlap_ms / total_ms)
    return overlap_ratio, overlap_ms, shot_durations


def make_pick(studio, entry, candidate, pinned=False):
    from app.services.clip_studio import origins
    a = candidate.asset
    v = match.View(a)
    movie, main = candidate.movie, studio.main
    row = remix.position(studio.inputs, remix._target(main, entry), v, "整段替换，保留原声与字幕")
    # The parent owns the unmodified audio and picture. Its children still
    # carry evidence of overlap with the original, even after cleaning.
    copies = list((a.profile or {}).get("copies") or [])
    if not copies:
        for child in studio.inputs.assets.values():
            if (child.source_id == a.source_id and child.kind == "shot" and
                    a.start_frame <= child.start_frame and child.end_frame <= a.end_frame):
                copies.extend((child.profile or {}).get("copies", []))
    proxy = remix.ClipAsset(source_id=a.source_id, start_frame=v.start, end_frame=v.end, profile={"copies": copies})
    whole = match.View(proxy)
    keys = set(origins(whole, movie)) | candidate.identities | {"whole/" + str(candidate.duplicate_of or candidate.key)}
    length = round(row.replacement.duration_ms*studio.scale/1000)
    overlap_ratio, _overlap_ms, shot_durations = framework_overlap_stats(whole, movie, main, studio.copies)
    overlap = round(length * overlap_ratio)
    visual = visual_id(entry, candidate.key)
    if candidate.duplicate_of:
        visual = studio.footage.aliases.get((str(entry.start), visual), visual)
        if not visual:
            overlap = length
            overlap_ratio = 1.0
    vg_key = str((a.profile or {}).get("visual_group_id") or "") or None
    return Pick(
        row, visual, frozenset(keys), overlap, pinned,
        whole=True, visual_key=vg_key,
        shot_durations=shot_durations, overlap_ratio=overlap_ratio,
    )


def integrate(studio):
    """Use a single decision for a whole insert or enter its local subplan."""
    from app.services.clip_studio import allowed_in_whole
    entries = [e for e in studio.nodes.values() if e.kind in remix.clip_library.WHOLE_NAMES
               and allowed_in_whole(getattr(studio,"protected",()), e.start, e.end, e.kind)]
    if not entries:
        return
    retained, candidates = collect(studio.inputs, entries, studio.footage)
    for entry in sorted(entries, key=lambda e: e.start):
        i = next((n for n, g in enumerate(studio.groups) if g[0].row.start_frame == entry.start), None)
        if i is None:
            continue
        group = studio.groups[i]
        target = retained[entry.start]
        # Older exports can contain a visually unchanged replacement. Resolve
        # it even under a lock, before counting this user's occupied pictures.
        for c in candidates:
            if c.kind == entry.kind and c.duplicate_of:
                key = str(entry.start), visual_id(entry, c.key)
                studio.footage.aliases[key] = ("" if c.duplicate_of == target.key
                                               else visual_id(entry, c.duplicate_of))
        if group[0].row.replacement and group[0].row.replacement.custom_id:
            continue
        if any(
            ca < entry.end and cb > entry.start
            for ca, cb in (
                (int(k.split("-")[0]), int(k.split("-")[1]))
                for k in getattr(studio, "custom_replacements", {})
            )
        ):
            continue
        if group[0].whole:
            # A locked whole is already the only branch.
            saved = next((c for c in candidates if c.asset.id == group[0].row.replacement.asset_id), None)
            if not saved:
                raise ValueError(remix.STALE)
            group[0] = make_pick(studio, entry, saved, True)
            group[0].whole = False
            continue
        for pick in group:
            pick.origins = pick.origins.union(target.identities)
        if any(lock["frames"][0] < entry.end and entry.start < lock["frames"][-1]
               for lock in studio.locks.values()):
            continue
        options = {}
        for c in candidates:
            recording = c.duplicate_of or c.key
            if (FW_COMPAT_MODE == "same_class" and c.kind != entry.kind) or recording[0] == studio.main.source.id or recording in options:
                continue
            try:
                files = studio.inputs.resolve(match.View(c.asset))
                if compatible(studio.main, entry, c, files):
                    pick = make_pick(studio, entry, c)
                    # Hard gate: reject whole-framework candidates with >= 50% visual overlap against the entire original
                    if pick.overlap_ratio >= WHOLE_OVERLAP_REJECT_RATIO:
                        continue
                    # Another publication can still be usable when the first
                    # copy of this recording has no audio or incompatible speech.
                    options[recording] = pick
            except (OSError, ValueError, clip_engine.ClipEngineError):
                continue
        length = studio.main.times[entry.end] - studio.main.times[entry.start]
        group[:0] = sorted(options.values(), key=lambda p: (
            p.repeat, p.overlap_ratio, abs(length-p.row.replacement.duration_ms),
            studio.inputs.assets[p.row.replacement.asset_id].usage_count))
