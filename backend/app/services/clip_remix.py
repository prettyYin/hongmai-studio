"""Plan the entire target archive. Candidate IDs never stand in for timeline positions."""
from __future__ import annotations

import hashlib
import json
from dataclasses import dataclass
from functools import cached_property

from sqlalchemy import select

from app.models import Brand, BrandSpu, ClipAsset, ClipAssetGroup, ClipJob, ClipLibraryMedia, ClipRevision, ClipSource
from app.schemas.clip_lab import ClipPortraitUnit
from app.schemas.clip_remix import Position, RemixPlan, Replacement
from app.services import clip_candidates as match, clip_engine, clip_library
from app.services import clip_library_media as media, clip_originals
from app.services.clip_lab_storage import media_path as _media_path
from types import SimpleNamespace
clip_actions = SimpleNamespace(examples_path=lambda b, s: _media_path(f"ActionExamples/{b}/{s}/examples.json"))
clip_portraits = SimpleNamespace(choices=lambda *_a, **_k: SimpleNamespace(same_origin=[], alternatives=[]))
from app.services.clip_lab_storage import media_path

STALE = "原片、文稿或候选素材已变化，请重新匹配"
SUBTITLES = "候选带原字幕，无法确认文字、角标与原声一致"
UNAVAILABLE = "候选文件缺失、过期或区间不完整"
DURATION = "没有时长在原位 0.8～1.2 倍内的完整动作"


def digest(value):
    return hashlib.sha256(json.dumps(value, sort_keys=True, separators=(",", ":")).encode()).hexdigest()


def speech_owner(line, partition):
    """One-based physical shot, with the earlier shot winning equal overlaps."""
    a, b = line["start_ms"], line["end_ms"]
    return max(range(1, len(partition)),
               key=lambda i: min(round(partition[i]), b) - max(round(partition[i-1]), a))


@dataclass
class Movie:
    source: ClipSource
    revision: ClipRevision
    ranges: list
    lines: list
    archive_stamp: str
    provisional: bool = False

    @cached_property
    def times(self):
        info = clip_engine._load_index(media_path(self.source.work_key))
        times = media.clock(info)
        bounds = [0, *self.revision.cuts, self.source.stream_info["frame_count"]]
        if (len(times) != bounds[-1] + 1 or info["has_audio"] != self.source.stream_info["has_audio"]
                or any(a >= b for a, b in zip(bounds, bounds[1:]))
                or any(a >= b for a, b in zip(times, times[1:]))):
            raise ValueError(STALE)
        return times

    @cached_property
    def shot_times(self):
        return [self.times[n] for n in [0, *self.revision.cuts, len(self.times) - 1]]

    def speech(self, start, end, *, display=False):
        return self.speech_between([self.times[start], self.times[end]], display=display,
                                   partition=self.shot_times)

    def speech_between(self, bounds, *, display=True, partition=None):
        words = []
        for line in self.lines:
            if line.get("origin") == "screen" or line.get("is_speech") is False:
                continue
            a, b = line["start_ms"], line["end_ms"]
            if b <= bounds[0] or a >= bounds[-1] or a >= b:
                continue
            if partition is not None:
                # Same single owner as shotScript.indexScript. Keep the earlier shot on ties.
                i = speech_owner(line, partition)
                if not bounds[0] <= partition[i-1] < bounds[-1] or partition[i] <= a or partition[i-1] >= b:
                    continue
            if partition is not None or any(min(y, b) - max(x, a) >= min(160, (b-a)/5, (y-x)/5)
                                            for x, y in zip(bounds, bounds[1:])):
                words.append(line["edit"] if line.get("edit") is not None else line["text"])
        if display:
            return "".join(("，" if i and not words[i-1].endswith(tuple("，。！？、…,.!?~～")) else "") + text
                           for i, text in enumerate(words))
        return " ".join(words)

    @cached_property
    def identity(self):
        s = self.source
        return digest([s.id, s.brand_id, s.spu_id, s.version, s.original_name, s.content_sha256,
                       s.storage_key, self.archive_stamp, s.work_key,
                       media.stamp(media_path(s.work_key) / "index.json"), self.revision.id, self.revision.cuts,
                       [r.model_dump() for r in self.ranges], self.lines])


def _is_clean_v1(asset) -> bool:
    return bool((asset.profile or {}).get("v1") and (asset.profile or {}).get("clean_edition"))


def _whole_kind(asset) -> str | None:
    if asset.kind in clip_library.WHOLE_NAMES:
        return asset.kind
    prof = asset.profile or {}
    if asset.kind == "framework" and prof.get("v1"):
        return clip_library.FW_TO_SECTION.get(prof.get("fw_class"))
    return None


def _load_v1_lines(db, source, rev) -> list[dict]:
    from app.services.v1_engine import catalog_v1, speech_cues

    work_dir = media_path(source.work_key)
    cues = speech_cues.load_speech_cues(work_dir)
    raw_lines: list[dict] = []
    if cues:
        for c in cues:
            if not isinstance(c, dict) or c.get("suppressed_bgm"):
                continue
            text = str(c.get("text") or "").strip()
            if not text:
                continue
            start_ms = max(0.0, float(c.get("start_sec") or 0.0) * 1000.0)
            end_ms = max(start_ms + 50.0, float(c.get("end_sec") or 0.0) * 1000.0)
            raw_lines.append({
                "start_ms": round(start_ms, 2),
                "end_ms": round(end_ms, 2),
                "text": text,
                "origin": str(c.get("origin") or "speech"),
                "is_speech": True,
                "speaker": str(c.get("speaker") or ""),
            })
    else:
        payload = catalog_v1.latest_v1_payload(db, source.id, rev.id)
        if isinstance(payload, dict):
            fps = float(payload.get("fps") or (source.stream_info or {}).get("fps") or 30.0)
            for s in payload.get("shots") or []:
                if not isinstance(s, dict):
                    continue
                vo = str(s.get("vo_text") or "").strip()
                if not vo:
                    continue
                a_f = int(s.get("start_frame") or 0)
                b_f = int(s.get("end_frame") or a_f + 1)
                start_ms = max(0.0, a_f * 1000.0 / max(1.0, fps))
                end_ms = max(start_ms + 50.0, b_f * 1000.0 / max(1.0, fps))
                raw_lines.append({
                    "start_ms": round(start_ms, 2),
                    "end_ms": round(end_ms, 2),
                    "text": vo,
                    "origin": "speech",
                    "is_speech": True,
                    "speaker": "",
                })
    raw_lines.sort(key=lambda l: (l["start_ms"], l["end_ms"]))
    # Clamp slight boundary overlaps so clip_dub.window() never rejects adjacent cues.
    clamped: list[dict] = []
    for item in raw_lines:
        if clamped and item["start_ms"] < clamped[-1]["end_ms"]:
            mid = round((item["start_ms"] + clamped[-1]["end_ms"]) / 2.0, 2)
            if mid > clamped[-1]["start_ms"] + 20.0:
                clamped[-1]["end_ms"] = mid
                item["start_ms"] = mid
            else:
                item["start_ms"] = clamped[-1]["end_ms"]
            if item["end_ms"] <= item["start_ms"]:
                item["end_ms"] = item["start_ms"] + 50.0
        clamped.append(item)
    return clamped


def movie(db, source):
    rev = db.scalar(select(ClipRevision).filter_by(source_id=source.id, version=source.version))
    if not rev or not source.stream_info or not source.work_key or source.deleted_at:
        raise ValueError(STALE)
    script = db.scalar(select(ClipJob).filter_by(source_id=source.id, kind="script")
                       .order_by(ClipJob.id.desc()).limit(1))
    lines = script.result.get("lines", []) if script and script.status == "ready" and script.result else []
    if not lines:
        lines = _load_v1_lines(db, source, rev)
    return Movie(source, rev, clip_originals.ranges(db, source, rev), lines,
                 media.stamp(media_path(source.storage_key)))


def timeline(main):
    """Fold only complete actions. Preserve KOL inserts, out-of-library shots and both ends."""
    entries = clip_library.entries(main.source, main.revision, main.ranges, {}, [], {}, [], timeline=True)
    direct = {e.first: e for r in entries if r.kind == "kol" for e in r.children}
    starts = {}
    for e in entries:
        if e.kind == "kol" or e.first in direct:
            continue
        # Do not occupy a whole review shot with a partial combo (e.g. lip makeup).
        if e.children and e.end != e.children[-1].end:
            continue
        if e.kind in clip_library.WHOLE_NAMES or e.first not in starts or starts[e.first].last < e.last:
            starts[e.first] = e
    starts.update(direct)
    rows, n, frame = [], 1, 0
    while n <= len(main.revision.cuts) + 1:
        entry = starts.get(n)
        if not entry or entry.start != frame or entry.end <= frame:
            raise ValueError("原片分组未连续覆盖切点，请核对标注")
        rows.append(entry)
        n, frame = entry.last + 1, entry.end
    if frame != len(main.times) - 1:
        raise ValueError("原片时间线不完整")
    return rows


def _portrait(a, source):
    return ClipPortraitUnit(
        source_id=source.id, brand_id=source.brand_id, spu_id=source.spu_id, version=source.version,
        name=a.name, subtype=a.subtype, family_key=a.family_key, origin_key=a.origin_key,
        origin_candidates=a.origin_candidates or [], duration_ms=a.duration_ms,
        first_shot=a.first_shot, last_shot=a.last_shot, start_frame=a.start_frame, end_frame=a.end_frame)


def _conflict(left, right):
    a, b = left.asset, right.asset
    return match.overlap(left, right) or bool(a.family_key and b.family_key and (
        a.family_key == b.family_key or a.origin_key == b.origin_key))


def _asset_identity(a):
    if a.kind in clip_library.WHOLE_NAMES:
        return digest([a.source_id, a.revision_id, a.kind, a.person, a.start_frame, a.end_frame, a.slices])
    return digest([a.source_id, a.spu_id, a.revision_id, a.original, a.kind, a.name, a.display_name,
                   a.first_shot, a.last_shot, a.start_frame, a.end_frame, a.profile, a.slices,
                   a.family_key, a.origin_key, a.origin_candidates, a.subtype])


class Inputs:
    """Scope all reads to the already authorised source product, including worker rechecks."""
    def __init__(self, db, source, asset_ids=None):
        if source.destination == "material":
            raise ValueError("请从原片库选择对标视频")
        self.db = db
        self.main = movie(db, source)
        self.movies = {source.id: self.main}
        stmt = (select(ClipAsset, ClipSource).join(ClipSource, ClipSource.id == ClipAsset.source_id)
                .join(ClipRevision, ClipRevision.id == ClipAsset.revision_id)
                .where(ClipAsset.spu_id == source.spu_id, ClipSource.spu_id == source.spu_id,
                       ClipSource.brand_id == source.brand_id, ClipSource.deleted_at.is_(None),
                       ClipSource.removed_at.is_(None),
                       ((ClipSource.id == source.id) | (
                           (ClipSource.destination == "material")
                           & (ClipSource.content_sha256 != source.content_sha256)
                       )),
                       ClipRevision.source_id == ClipSource.id, ClipRevision.version == ClipSource.version,
                       ClipAsset.active.is_(True), ClipAsset.deleted_at.is_(None),
                       ClipAsset.kind.in_(("shot", "group", "framework", "demo", "part", *clip_library.WHOLE_NAMES))))
        if asset_ids is not None:
            stmt = stmt.where(ClipAsset.id.in_(asset_ids))
        rows = db.execute(stmt.order_by(ClipAsset.id)).all()
        self.assets = {a.id: a for a, _ in rows}
        self.sources = {s.id: s for _, s in rows}
        # Also include clean active SG_HOOK (爆款吸睛) material assets across SPUs (viral pool).
        if asset_ids is None:
            viral_stmt = (
                select(ClipAsset, ClipSource)
                .join(ClipSource, ClipSource.id == ClipAsset.source_id)
                .join(ClipRevision, ClipRevision.id == ClipAsset.revision_id)
                .join(ClipAssetGroup, ClipAssetGroup.asset_id == ClipAsset.id)
                .where(
                    ClipAsset.spu_id != source.spu_id,
                    ClipAssetGroup.group_name == "SG_HOOK",
                    ClipSource.destination == "material",
                    ClipSource.deleted_at.is_(None),
                    ClipSource.removed_at.is_(None),
                    ClipSource.content_sha256 != source.content_sha256,
                    ClipRevision.source_id == ClipSource.id,
                    ClipRevision.version == ClipSource.version,
                    ClipAsset.active.is_(True),
                    ClipAsset.deleted_at.is_(None),
                    ClipAsset.kind.in_(("shot", "group")),
                )
                .order_by(ClipAsset.id)
            )
            for a, s in db.execute(viral_stmt).all():
                if a.id not in self.assets and bool((a.profile or {}).get("clean_edition")):
                    self.assets[a.id] = a
                    self.sources[s.id] = s
        mids = {mid for a in self.assets.values() for mid, _, _ in a.slices}
        self.files = {m.id: m for m in db.scalars(select(ClipLibraryMedia).where(
            ClipLibraryMedia.id.in_(mids), ClipLibraryMedia.source_id.in_(self.sources)))}
        self.resolved = {}

    def donor(self, view):
        sid = view.asset.source_id
        if sid not in self.movies:
            self.movies[sid] = movie(self.db, self.sources[sid])
        return self.movies[sid]

    def resolve(self, view):
        """Bind a complete view to published local file intervals, without exposing their keys."""
        key = (view.asset.id, view.segment)
        if key in self.resolved:
            return self.resolved[key]
        donor, a = self.donor(view), view.asset
        pos, pieces = view.start, []
        if not 0 <= pos < view.end < len(donor.times):
            raise ValueError(UNAVAILABLE)
        for mid, x, y in view.media().slices:
            file = self.files.get(mid)
            if (not file or file.source_id != a.source_id or x != pos
                    or not file.start_frame <= x < y <= file.end_frame or y > view.end):
                raise ValueError(UNAVAILABLE)
            path = media_path(file.storage_key)
            if media.stamp(path) != file.stamp:
                raise ValueError(UNAVAILABLE)
            prof = a.profile or {}
            if prof.get("v1") and a.kind in ("framework", "group", "shot"):
                if a.kind == "framework":
                    if file.storage_key != donor.source.storage_key:
                        raise ValueError(UNAVAILABLE)
                else:
                    if not prof.get("clean_edition") and a.original:
                        # Uncleaned original slice is only allowed during trial preview
                        pass
            elif a.original:
                whole = a.kind in clip_library.WHOLE_NAMES
                if file.job_id or not any(
                        (r.kind == a.kind if whole else r.kind == "kol")
                        and (not whole or (x, y) == (a.start_frame, a.end_frame) == (r.start_frame, r.end_frame))
                        and (r.start_frame, r.end_frame) == (file.start_frame, file.end_frame)
                        and clip_originals.asset_path(donor.source, r) == path for r in donor.ranges):
                    raise ValueError(UNAVAILABLE)
            else:
                job = self.db.get(ClipJob, file.job_id) if file.job_id else None
                bounds = [0, *donor.revision.cuts, len(donor.times)-1]
                if job and job.kind == media.SHOT_JOB:
                    edition = media.shot_edition(job, donor.source, donor.revision, bounds)
                    if (edition != "silent" or job.result["start"] != file.start_frame
                            or job.result.get("stamp") != file.stamp
                            or any(r.kind != "kol" and r.start_frame < y and x < r.end_frame
                                   for r in donor.ranges)):
                        raise ValueError(UNAVAILABLE)
                elif (not job or job.kind not in media.SAVED_ENGINES or job.status != "ready" or job.source_id != a.source_id
                      or job.revision_id != a.revision_id or any(
                          r.start_frame < y and x < r.end_frame for r in donor.ranges)):
                    raise ValueError(UNAVAILABLE)
                root = media.clean_root(job, donor.source, donor.revision)
                shot = bounds.index(file.start_frame) + 1
                single = job.result.get("shot")
                expected = "clean.mp4" if single == shot else f"clips/clip_{shot:08d}.mp4"
                if (single not in (None, shot) or file.end_frame != bounds[shot]
                        or path != media_path(root) / expected):
                    raise ValueError(UNAVAILABLE)
            pieces.append(dict(key=file.storage_key, stamp=file.stamp, media_id=mid, job_id=file.job_id,
                               base=file.start_frame, start=x, end=y,
                               offset_ms=donor.times[x] - donor.times[view.start]))
            pos = y
        if pos != view.end:
            raise ValueError(UNAVAILABLE)
        self.resolved[key] = pieces
        return pieces

    def freeze(self, plan):
        used = {self.main.source.id}
        clips = []
        for row in plan.positions:
            item = row.replacement
            if not item:
                continue
            if item.custom_id:
                if not item.custom_storage_key or not item.custom_storage_key.startswith("Cache/custom-slots/"):
                    raise ValueError(STALE)
                path = media_path(item.custom_storage_key)
                if not path.is_file():
                    raise ValueError(STALE)
                file_stamp = media.stamp(path)
                idx = media._published_index(path, file_stamp)
                if not 0 <= item.start_frame < item.end_frame <= int(idx["frame_count"]):
                    raise ValueError(STALE)
                if item.custom_audio_mode == "donor" and not idx.get("has_audio"):
                    raise ValueError("替换素材缺少可用音轨")
                clips.append(dict(
                    at=row.start_frame,
                    asset=digest(["custom", item.custom_id, item.custom_storage_key, item.custom_audio_mode,
                                  item.custom_has_subtitles, item.start_frame, item.end_frame, file_stamp]),
                    custom=True,
                    files=[dict(
                        key=item.custom_storage_key,
                        stamp=file_stamp,
                        media_id=0,
                        job_id=None,
                        base=0,
                        start=item.start_frame,
                        end=item.end_frame,
                        offset_ms=0.0,
                        custom=True,
                    )],
                ))
                continue
            asset = self.assets.get(item.asset_id)
            if not asset or (asset.original and not _is_clean_v1(asset) and not (plan.trial or item.whole)):
                raise ValueError(STALE)
            wk = _whole_kind(asset)
            if item.whole or wk:
                if (not wk or wk != item.whole or item.edits or item.segment is not None
                        or item.speed != 1 or not any(r.kind == item.whole and
                        (r.start_frame, r.end_frame) == (row.start_frame, row.end_frame) for r in self.main.ranges)):
                    raise ValueError(STALE)
                if not (asset.original or (asset.kind == "framework" and (asset.profile or {}).get("v1"))):
                    raise ValueError(STALE)
            view = match.View(asset, item.segment)
            if (asset.source_id, view.start, view.end) != (item.source_id, item.start_frame, item.end_frame):
                raise ValueError(STALE)
            used.add(asset.source_id)
            clips.append(dict(at=row.start_frame, asset=_asset_identity(asset), files=self.resolve(view)))
            if item.edits:
                raise ValueError(STALE)
        examples = clip_actions.examples_path(self.main.source.brand_id, self.main.source.spu_id)
        return dict(movies={str(sid): self.movies[sid].identity for sid in used}, clips=clips,
                    catalog=media.stamp(examples) if examples.is_file() else None)


def _target(main, e):
    data = e.data
    # Transient object only. Matching shares View's exact interval and copy rules with the library.
    return ClipAsset(source_id=main.source.id, spu_id=main.source.spu_id, first_shot=e.first, last_shot=e.last,
                     start_frame=e.start, end_frame=e.end, kind=e.kind, profile=data.get("profile"),
                     duration_ms=round(main.times[e.end] - main.times[e.start]), name=data["name"],
                     family_key=data.get("family_key"), origin_key=data.get("origin_key"),
                     origin_candidates=data.get("origin_candidates"), subtype=(data["category"] + [None])[1])


def _eligible(inputs, target, options, trial):
    if not options.choices:
        return options
    times = inputs.main.times
    duration = times[target.end_frame] - times[target.start_frame]
    ranked, rejected = [], {}
    for v in options.choices:
        try:
            clock = inputs.donor(v).times
            length = clock[v.end] - clock[v.start]
            if not 0.8 - 1e-9 <= length / duration <= 1.2 + 1e-9:
                rejected[DURATION] = None
                continue
            inputs.resolve(v)
            if v.asset.original and not _is_clean_v1(v.asset) and not trial:
                rejected[SUBTITLES] = None
                continue
            ranked.append((round(abs(length - duration), 6), v))
        except (OSError, TypeError, ValueError, KeyError, IndexError, clip_engine.ClipEngineError):
            rejected[UNAVAILABLE] = None
    if ranked:
        return match.Matches([v for _, v in sorted(ranked, key=lambda pair: pair[0])])
    return match.Matches([], "；".join(k for k in rejected if k != DURATION) or DURATION)


def _options(inputs, targets, trial):
    source = inputs.main.source
    pool = match.Pool(inputs.assets.values())
    # Reserve confirmed repeats even when the retained footage has no library file yet.
    pool.copies.setdefault(source.id, []).extend(c for a in targets for c in match.View(a).copies())
    retained = [_portrait(a, source) for a in targets if a.family_key]
    portraits = {(a.source_id, a.start_frame, a.end_frame): a for a in inputs.assets.values() if a.family_key}
    library = [_portrait(a, inputs.sources[a.source_id]) for a in portraits.values()]
    for a in targets:
        if a.kind in clip_library.WHOLE_NAMES:
            yield match.Matches([], f"{clip_library.WHOLE_NAMES[a.kind]}保留完整音画，可在整段素材中替换")
        elif a.kind == "fragment":
            yield match.Matches([], "短残片随原片保留")
        elif a.family_key:
            unit = _portrait(a, source)
            related = clip_portraits.choices(unit, library, used=[u for u in retained if u != unit])
            views = [match.View(portraits[u.source_id, u.start_frame, u.end_frame])
                     for option in related.alternatives for u in [option.preferred, *option.other_edits]
                     if u.subtype == unit.subtype]
            yield _eligible(inputs, a, match.Matches(views, "暂无已确认不同源且片内未用的同类妆造"), trial)
        else:
            options = pool.find(match.View(a), local=bool((a.profile or {}).get("scene")), duration=1)
            yield _eligible(inputs, a, options, trial)


def position(inputs, a, v, reason):
    main = inputs.main
    start, end = a.start_frame, a.end_frame
    row = Position(first_shot=a.first_shot, last_shot=a.last_shot, start_frame=start, end_frame=end,
                   start_ms=main.times[start], end_ms=main.times[end], name=a.name,
                   speech=main.speech(start, end), requires=sorted(match.View(a).field("requires")),
                   reason=reason or ("已确认不同源的同类妆造" if a.family_key else "用途、动作与口播要求匹配"))
    if v:
        donor, b = inputs.donor(v), v.asset
        duration = donor.times[v.end] - donor.times[v.start]
        whole = _whole_kind(b)
        is_clean = _is_clean_v1(b)
        row.replacement = Replacement(
            whole=whole,
            asset_id=b.id, source_id=b.source_id, version=donor.revision.version,
            original_name=donor.source.original_name, name=v.span["name"] if v.span else b.display_name,
            original=False if is_clean else b.original, segment=v.segment, first_shot=b.first_shot, last_shot=b.last_shot,
            start_frame=v.start, end_frame=v.end, duration_ms=duration,
            speed=1 if whole else round(duration / (row.end_ms-row.start_ms), 8), speech=donor.speech(v.start, v.end))
    return row


def build(inputs, trial, *, keep_opening=True):
    main = inputs.main
    targets = [_target(main, e) for e in timeline(main)]
    options = list(_options(inputs, targets, trial))
    if keep_opening:
        whole_lock_kinds = {"one_take", "drama", "interview", "kol", "promo"}
        stop = next((r.end_frame for r in main.ranges if r.kind in whole_lock_kinds and r.start_frame == 0),
                    targets[0].end_frame)
        for i, target in enumerate(targets):
            if target.start_frame < stop:
                options[i] = match.Matches([], "已固定原画面")
    choices = match.allocate(options, _conflict)
    rows = []
    for a, (v, reason) in zip(targets, choices):
        rows.append(position(inputs, a, v, reason))
    plan = RemixPlan(source_id=main.source.id, original_name=main.source.original_name,
                     version=main.source.version, has_audio=main.source.stream_info["has_audio"],
                     trial=trial, positions=rows, replaced=0, status="unchanged", token="")
    summarize(plan)
    plan.token = digest([plan.model_dump(), inputs.freeze(plan)])
    return plan


def summarize(plan):
    plan.replaced = sum(bool(row.replacement) for row in plan.positions)
    plan.status = ("ready" if plan.replaced == len(plan.positions) else "partial") if plan.replaced else "unchanged"


def validate(db, job, *, for_iteration=False):
    plan = RemixPlan.model_validate(job.result["plan"])
    source = db.scalar(select(ClipSource).join(Brand, Brand.id == ClipSource.brand_id)
                       .join(BrandSpu, BrandSpu.id == ClipSource.spu_id)
                       .where(ClipSource.id == job.source_id, ClipSource.deleted_at.is_(None),
                              BrandSpu.brand_id == Brand.id, Brand.is_active.is_(True), BrandSpu.is_active.is_(True)))
    if not source or plan.source_id != source.id or plan.version != source.version:
        raise ValueError(STALE)
    ids = {r.replacement.asset_id for r in plan.positions if r.replacement and not r.replacement.custom_id}
    ids.update(edit.asset_id for r in plan.positions if r.replacement for edit in r.replacement.edits.values()
               if not edit.custom_id)
    inputs = Inputs(db, source, ids)
    # Personal jobs own the exact transcripts used to plan their pictures,
    # including unedited captions. Reconstruct their original identity while
    # still checking the live frame grid, source stamps, assets and files.
    snapshots = job.result.get("speech_scripts") or {}
    if snapshots:
        for asset in inputs.assets.values():
            inputs.donor(match.View(asset))
        for sid, lines in snapshots.items():
            if int(sid) not in inputs.movies:
                raise ValueError(STALE)
            inputs.movies[int(sid)].lines = lines
    frozen = inputs.freeze(plan)
    if job.result.get("studio"):
        frozen.pop("catalog")
        if for_iteration and plan.trial and job.status == "ready":
            # Old trials may have used a KOL child before its silent edition
            # was linked. Only reuse the selection hint for the same frames.
            # A pin, export worker or retry must still match the sealed files.
            prior = {clip["at"]: clip for clip in job.result["inputs"]["clips"]}
            rows = {row.start_frame: row.replacement for row in plan.positions}
            for i, clip in enumerate(frozen["clips"]):
                item = rows[clip["at"]]
                asset = inputs.assets[item.asset_id]
                if (item.original and not asset.original and asset.kind == "shot"
                        and not item.edits and not item.whole and item.segment is None
                        and clip["at"] in prior):
                    frozen["clips"][i] = prior[clip["at"]]
    if inputs.main.revision.id != job.revision_id or frozen != job.result["inputs"]:
        raise ValueError(STALE)
    return inputs, plan
