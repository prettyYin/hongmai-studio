"""Build the lock tree and the eligible picture combinations for one original."""
from collections import Counter, defaultdict

from app.schemas.clip_remix import Position, RemixPlan, Replacement
from app.services import clip_dialogue as speech
from types import SimpleNamespace
class _VisualDeduper:
    """Visual-group-backed duplicate & self-replacement detector (0-token)."""

    def __init__(self, inputs):
        self.inputs = inputs
        self.aliases = {}
        self.copies = {}

    def _tokens_for_pick(self, pick):
        if pick is None:
            return set()
        tokens = {k[5:] for k in pick.origins if isinstance(k, str) and k.startswith("copy/")}
        if getattr(pick, "visual_key", None):
            tokens.add(pick.visual_key)
        return tokens

    def same(self, left, right):
        return bool(left and right and left == right)

    def frames(self, *_x, **_y):
        return None

    def unchanged(self, pick, _main, span):
        a, b = span
        cand_tokens = self._tokens_for_pick(pick)
        if not cand_tokens:
            return False
        for tok in cand_tokens:
            for x, y in self.copies.get(tok, ()):
                if x < b and y > a:
                    return True
        return False

    def distinct(self, picks):
        seen = set()
        out = []
        for p in picks:
            key = getattr(p, "visual_key", None)
            if not key:
                toks = sorted(k for k in (getattr(p, "origins", None) or ()) if isinstance(k, str) and k.startswith("copy/"))
                key = "|".join(toks) if toks else None
            if key:
                if key in seen:
                    continue
                seen.add(key)
            out.append(p)
        return out

    def normalize(self, item):
        return item

    def clip(self, *_x, **_y):
        return None


clip_visual = SimpleNamespace(Footage=_VisualDeduper)
def assemble(*args, **kwargs):
    raise ValueError("旧版子镜重组已停用，请使用 v1.0 双轨框架")
def intervals(*args, **kwargs):
    return []
from app.services import clip_candidates as match, clip_custom_replace, clip_remix as remix
from app.services.clip_combinations import INTER_OUTPUT_MAX_OVERLAP, Pick, Space, picture, recipe

REVIEW = "固定画面、切点或素材已变化，请复核固定项"
LIMIT = "同源画面已达上限，保留原画面"
PROTECTED = {"promo", "interview", "one_take", "drama"}


def whole_spans(main):
    return {(r.start_frame, r.end_frame, r.kind) for r in main.ranges if r.kind in PROTECTED}


def allowed_in_whole(spans, start, end, kind=None):
    return all(b <= start or a >= end or (a, b, expected) == (start, end, kind)
               for a,b,expected in spans)


def code(e):
    return f"{e.start}-{e.end}"


def walk(entries):
    for e in entries:
        yield e
        yield from walk(e.children)


def identity(v, copies):
    # Group other edits by confirmed footage, never by a visual similarity label.
    # One common reel can hold independent, disjoint scenes. Collapse other
    # edits of the same scene without collapsing the entire reel.
    tokens = tuple(dict.fromkeys((t, min([a] + [x for x, y in copies[t] if x < b and y > a]))
                                 for t, a, b in v.copies()))
    if tokens:
        return ["copies", *tokens]
    a = v.asset
    return [a.source_id, a.start_frame, a.end_frame]


def origins(v, movie):
    if v.asset.origin_key:
        return frozenset(["portrait/" + v.asset.origin_key])
    tokens = {"copy/" + t for t, _, _ in v.copies()}
    # An unlabelled shot shared by a group and a standalone cut is one physical source.
    bounds = [0, *movie.revision.cuts, len(movie.times)-1]
    tokens.update(f"{movie.source.id}/{a}" for a, b in zip(bounds, bounds[1:])
                  if v.start < b and v.end > a)
    return frozenset(tokens)


def repeated(v, movie, original, copies, length):
    if movie.source.id == original.source.id:
        return length
    spans = []
    for item in v.profile.get("copies", []):
        tok = item.get("token")
        if isinstance(tok, str) and tok.startswith("vg_"):
            if copies.get(tok):
                x, y = max(v.start, int(item["start"])), min(v.end, int(item["end"]))
                if x < y:
                    spans.append((x, y))
        else:
            delta = item["offset"] - item["start"]
            for a, b in copies.get(tok, []):
                x, y = max(v.start, item["start"], a-delta), min(v.end, item["end"], b-delta)
                if x < y:
                    spans.append((x, y))
    last, ms = v.start, 0
    for x, y in sorted(spans):
        if y > last:
            ms += movie.times[y] - movie.times[max(last, x)]
            last = y
    denom = max(1, movie.times[v.end] - movie.times[v.start])
    return round(length * ms / denom)


def bounds(main, e):
    return [e.start, *(f for f in main.revision.cuts if e.start < f < e.end), e.end]


def snapshot(main, e, job=None, sub=None):
    rows = []
    if job:
        for r in job.result["plan"]["positions"]:
            if r["start_frame"] >= e.end or r["end_frame"] <= e.start:
                continue
            if r["start_frame"] < e.start or r["end_frame"] > e.end:
                raise ValueError(REVIEW)
            if v := r["replacement"]:
                clip = next(c for c in job.result["inputs"]["clips"] if c["at"] == r["start_frame"])
                rows.append(dict(start=r["start_frame"], end=r["end_frame"], clip=clip,
                                 asset=v["asset_id"], segment=v["segment"], speed=v["speed"],
                                 edits=v.get("edits", {})))
    return dict(key=code(e) + (f"/{sub}" if sub else ""), name=e.data["name"], frames=bounds(main, e),
                rows=rows, job=job.id if job else None, trial=bool(job and job.result["plan"]["trial"]))


OPENING_WHOLE_LOCK_KINDS = frozenset({"one_take", "drama", "interview", "kol", "promo"})


def with_opening(main, items, entries=None):
    entries = entries or remix.timeline(main)
    first = next((r for r in main.ranges if r.start_frame == 0 and r.kind in OPENING_WHOLE_LOCK_KINDS), None)
    if first:
        label = remix.clip_library.WHOLE_NAMES.get(first.kind, first.kind)
        opener = remix.clip_library.Entry(
            first.kind, first.first_shot, first.last_shot, 0, first.end_frame,
            {"name": getattr(first, "title", "") or label}, True, [], [],
        )
    else:
        opener = entries[0]
    if any(i["frames"][0] < opener.end for i in items):
        return items
    pin = snapshot(main, opener)
    return [pin, *items]


def donor_children(inputs, row):
    v = row.replacement
    if not v or v.whole:
        return []
    # A sealed movie survives catalogue changes. Fall back to the saved
    # interval rather than expanding it against a different donor revision.
    asset = inputs.assets.get(v.asset_id)
    if not asset or asset.source_id != v.source_id or inputs.sources[asset.source_id].version != v.version:
        return []
    donor = inputs.donor(match.View(asset, v.segment))
    points = [v.start_frame, *(x for x in donor.revision.cuts if v.start_frame < x < v.end_frame), v.end_frame]
    if len(points) < 3:
        return []
    def time(f):
        return row.start_ms + (donor.times[f]-donor.times[v.start_frame]) / v.speed
    partition = [time(f) for f in points]
    return [dict(key=f"{row.start_frame}-{row.end_frame}/{a}-{b}", start_ms=time(a), end_ms=time(b),
                 slot=f"{row.start_frame}/{a}", first=1+sum(c <= a for c in donor.revision.cuts),
                 name=v.edits[a].name if a in v.edits else v.name, children=[],
                 speech=inputs.main.speech_between([time(a), time(b)], partition=partition))
            for a, b in zip(points, points[1:])]


def shot_tree(main):
    """Resolve lockable ranges without matching candidates or counting combinations."""
    entries = remix.timeline(main)
    nodes = {code(e): e for e in walk(entries)}
    ranges = [r for r in main.ranges if r.kind in remix.clip_library.WHOLE_NAMES]
    for r in ranges:
        children = [e for e in entries if r.start_frame <= e.start and e.end <= r.end_frame]
        name = remix.clip_library.WHOLE_NAMES.get(r.kind, r.kind)
        group = remix.clip_library.Entry(
            r.kind, r.first_shot, r.last_shot, r.start_frame, r.end_frame,
            {"name": getattr(r, "title", "") or name, "category": [name]}, True, [], children,
        )
        nodes[code(group)] = group
    return entries, nodes, ranges


class Studio:
    def __init__(
        self,
        inputs,
        locks,
        history,
        trial,
        parent=None,
        *,
        opening_unlocked=False,
        dialogue=None,
        history_footage=None,
        max_inter_overlap: float | None = INTER_OUTPUT_MAX_OVERLAP,
        custom_replacements=None,
    ):
        self.dialogue = dialogue
        self.inputs, self.main, self.trial = inputs, inputs.main, trial
        self.protected = whole_spans(self.main)
        self.footage = clip_visual.Footage(inputs)
        info = remix.clip_engine._load_index(remix.media_path(self.main.source.work_key))
        denominator = info["time_base"][1]
        self.scale = denominator * max(1, 1_000_000 // denominator)
        self.entries, self.nodes, self.ranges = shot_tree(self.main)
        self.custom_replacements = {}
        for cr in (custom_replacements or []):
            if not getattr(cr, "is_active", False) or getattr(cr, "deleted_at", None) is not None:
                continue
            if cr.slot_key not in self.nodes:
                continue
            try:
                if not remix.media_path(cr.storage_key).is_file():
                    continue
            except ValueError:
                continue
            self.custom_replacements[cr.slot_key] = cr
        custom_spans = [clip_custom_replace.parse_slot_key(k) for k in self.custom_replacements]
        if custom_spans:
            locks = [
                item for item in locks
                if not any(item["frames"][0] < cb and item["frames"][-1] > ca for ca, cb in custom_spans)
            ]
        has_opening_custom = any(ca == 0 for ca, _ in custom_spans)
        if not opening_unlocked and not has_opening_custom:
            locks = with_opening(self.main, locks, self.entries)
        self.locks = {item["key"]: item for item in locks}
        for key, item in self.locks.items():
            if "preview_revision" in item:
                # The selection was resolved against a preview, but the pinned
                # original frame interval stays valid independently of that run.
                frames = item["frames"]
                if (item["preview_revision"] != self.main.source.version or item["rows"]
                        or not 0 <= frames[0] < frames[-1] < len(self.main.times)
                        or key != f"{frames[0]}-{frames[-1]}"):
                    raise ValueError(REVIEW)
                continue
            e = self.nodes.get(key.split("/")[0])
            if not e or bounds(self.main, e) != item["frames"]:
                raise ValueError(REVIEW)
        self.copies = defaultdict(list)
        for e in walk(self.entries):
            for t, a, b in match.View(remix._target(self.main, e)).copies():
                self.copies[t].append((a, b))
        for a in inputs.assets.values():
            if a.source_id == self.main.source.id and a.kind in ("shot", "group", "framework"):
                for t, x, y in match.View(a).copies():
                    if (x, y) not in self.copies[t]:
                        self.copies[t].append((x, y))
        self.footage.copies = self.copies
        self.pool = match.Pool(inputs.assets.values())
        self.evidence = defaultdict(list)
        for view in self.pool.views:
            if view.segment is None:
                for t, a, b in view.copies():
                    self.evidence[t].append((a, b))
        self.portraits = [v for v in inputs.assets.values() if v.family_key and v.origin_key]
        self.base = {str(r["start_frame"]): [r["replacement"]["asset_id"], r["replacement"]["segment"]]
                     for r in parent.result["plan"]["positions"]
                     if r["replacement"] and not r["replacement"].get("custom_id")} if parent else {}
        if parent:
            for row in parent.result["plan"]["positions"]:
                for at, edit in (row["replacement"] or {}).get("edits", {}).items():
                    self.base[f"{row['start_frame']}/{at}"] = [edit["asset_id"], edit["segment"]]
        self.groups = []
        covered = -1
        for entry in self.entries:
            if entry.start < covered:
                continue
            custom_fw_key = next(
                (
                    f"{r.start_frame}-{r.end_frame}"
                    for r in self.ranges
                    if r.start_frame == entry.start
                    and r.kind in clip_custom_replace.WHOLE_FRAMEWORK_KINDS
                    and f"{r.start_frame}-{r.end_frame}" in self.custom_replacements
                ),
                None,
            )
            if custom_fw_key:
                root = self.nodes[custom_fw_key]
                cr = self.custom_replacements[custom_fw_key]
                pick = self._custom_pick(root, cr, is_framework=True)
                self.groups.append([pick])
                covered = root.end
                continue
            lock = next((item for item in locks if item["frames"][0] == entry.start
                         and len(item["rows"]) == 1 and (a := inputs.assets.get(item["rows"][0]["asset"]))
                         and remix._whole_kind(a) is not None), None)
            if lock:
                saved = lock["rows"][0]
                root = self.nodes[lock["key"]]
                view = match.View(inputs.assets[saved["asset"]])
                if (remix._whole_kind(view.asset) != root.kind or saved["clip"]["asset"] != remix._asset_identity(view.asset)
                        or self.inputs.resolve(view) != saved["clip"]["files"]):
                    raise ValueError(REVIEW)
                row = remix.position(inputs, remix._target(self.main, root), view, "已固定整段音画")
                self.groups.append([Pick(row, "", frozenset(), 0, True, whole=True)])
                covered = root.end
                continue
            self.add(entry)
        # Fixed pictures win. Reused origins are a fallback only when there is no fresh choice.
        occupied = Counter(k for group in self.groups for k in group[-1].origins)
        mandatory = Counter(k for group in self.groups if len(group) == 1 for k in group[0].origins)
        for group in self.groups:
            if len(group) == 1:
                continue
            kept = group[-1]
            options = [
                p for p in group[:-1]
                if all(
                    mandatory[k] < (1 if isinstance(k, str) and k.startswith(("copy/", "person/", "whole/")) else 2)
                    for k in p.origins
                )
            ]
            # Remove unchanged footage before choosing between fresh and
            # previously used origins, so an apparent swap cannot hide a fallback.
            if not kept.slot:
                options = [p for p in options if not self.footage.unchanged(
                    p, self.main, (kept.row.start_frame, kept.row.end_frame))]
            fresh = [p for p in options if not any(occupied[k] for k in p.origins)]
            valid = fresh or sorted(options, key=lambda p: p.repeat)
            if not valid:
                kept.row.reason = LIMIT
            # Consolidate confirmed edits before counting; retain the chosen parent's edit.
            valid.sort(key=lambda p: self.base.get(p.at) != recipe([p])[p.at])
            group[:] = [*self.footage.distinct(valid), kept]
        from app.services import clip_whole
        clip_whole.integrate(self)
        if dialogue and dialogue.edits:
            self.protect_speech()
        history = [self.footage.normalize(old) for old in history]
        self.space = Space(
            self.groups,
            history,
            allow_original=bool(dialogue and dialogue.edits),
            history_footage=history_footage,
            max_inter_overlap=max_inter_overlap,
        )
        if dialogue and dialogue.edits and (any(p.blocked for p in self.space.fixed)
                or not self.space.counts(0, self.space.start, self.space.changed)):
            for key, edit in dialogue.edits.items():
                dialogue.errors.setdefault(key, "没有符合改稿要求的可用画面，请调整文稿或固定项")
        self.conflict = False
        if parent:
            for p in self.space.fixed:
                if p.pinned and recipe([p]).get(p.at) != self.base.get(p.at):
                    self.conflict = True
            for row in parent.result["plan"]["positions"]:
                if row["replacement"] and any(
                        p.pinned and row["start_frame"] < p.row.start_frame < row["end_frame"]
                        for p in self.space.fixed):
                    self.conflict = True
        self.total = round(self.main.times[-1]*self.scale/1000)

    def _custom_pick(self, entry, cr, *, is_framework: bool = False):
        slot_ms = float(self.main.times[entry.end] - self.main.times[entry.start])
        _idx, file_stamp, start_f, end_f, use_ms, speed = clip_custom_replace.custom_slice(cr, slot_ms)
        whole_kind = entry.kind if is_framework else None
        reason = "自定义框架替换（使用素材原声）" if is_framework else (
            "自定义素材替换（使用素材原声）" if cr.audio_mode == "donor" else "自定义素材替换（沿用原片原声）"
        )
        row = Position(
            first_shot=entry.first,
            last_shot=entry.last,
            start_frame=entry.start,
            end_frame=entry.end,
            start_ms=self.main.times[entry.start],
            end_ms=self.main.times[entry.end],
            name=entry.data["name"],
            speech="" if cr.audio_mode == "donor" else self.main.speech(entry.start, entry.end),
            requires=[],
            reason=reason,
            replacement=Replacement(
                whole=whole_kind,
                asset_id=-int(cr.id),
                source_id=0,
                version=0,
                original_name=cr.original_name,
                name=cr.original_name,
                original=False,
                segment=None,
                first_shot=entry.first,
                last_shot=entry.last,
                start_frame=start_f,
                end_frame=end_f,
                duration_ms=use_ms,
                speed=1.0 if cr.audio_mode == "donor" else speed,
                speech="",
                custom_id=int(cr.id),
                custom_storage_key=cr.storage_key,
                custom_audio_mode=cr.audio_mode,
                custom_has_subtitles=bool(cr.has_subtitles),
                custom_trim_start_ms=int(cr.trim_start_ms or 0),
                custom_trim_end_ms=int(cr.trim_end_ms) if cr.trim_end_ms is not None else None,
            ),
        )
        visual = remix.digest(["custom", cr.id, cr.storage_key, file_stamp, cr.audio_mode, start_f, end_f])
        return Pick(row, visual, frozenset(), 0, pinned=True, whole=False, exempt=True)

    def protect_speech(self):
        # A whole pick skips the inner groups. Block only alternatives that remove
        # edited speech. Ordinary B-roll at those same frames remains eligible.
        for group in self.groups:
            for pick in group:
                r, v = pick.row, pick.row.replacement
                if v and v.custom_id:
                    continue
                if v and v.whole and self.dialogue.on(r.start_ms, r.end_ms):
                    pick.blocked = True
                for edit in self.dialogue.edits.values():
                    if edit["place"] == "main" or pick.slot:
                        continue
                    at, asset = map(int, edit["place"].split("/"))
                    if r.start_frame == at and (not v or v.asset_id != asset):
                        pick.blocked = True

    def add(self, e, local=False):
        slot_key = code(e)
        if slot_key in self.custom_replacements:
            cr = self.custom_replacements[slot_key]
            self.groups.append([self._custom_pick(e, cr, is_framework=False)])
            return
        has_custom_descendant = any(
            e.start <= ca and cb <= e.end and (ca, cb) != (e.start, e.end)
            for ca, cb in (clip_custom_replace.parse_slot_key(k) for k in self.custom_replacements)
        )
        if has_custom_descendant and e.children:
            for child in e.children:
                self.add(child, True)
            return
        containing = [item for item in self.locks.values()
                      if item["frames"][0] <= e.start and item["frames"][-1] >= e.end]
        lock = max(containing, key=lambda t: (len(t["frames"]), "/" not in t["key"]), default=None)
        fixed = next((v for v in lock["rows"] if v["start"] <= e.start < v["end"]), None) if lock else None
        split = (any(e.start <= t["frames"][0] and t["frames"][-1] <= e.end
                     for t in self.locks.values()) if not lock else
                 any(e.start <= r["start"] < e.end and (r["start"], r["end"]) != (e.start, e.end)
                     for r in lock["rows"]))
        # A recognized subshot may end inside a matching unit. Descend as far
        # as possible and never replace a unit containing pinned original frames.
        if not lock:
            overlap = next((t for t in self.locks.values() if "preview_revision" in t
                            and t["frames"][0] < e.end and e.start < t["frames"][-1]), None)
            if overlap:
                split = True
                lock = overlap
        protected = not allowed_in_whole(self.protected, e.start, e.end)
        if protected and fixed:
            raise ValueError(REVIEW)
        if e.children and split and not protected:
            for child in e.children:
                self.add(child, True)
            return
        target = remix._target(self.main, e)
        rules = speech.retarget(self.dialogue, target)
        view = match.View(target)
        duration = self.main.times[e.end]-self.main.times[e.start]
        length = round(duration*self.scale/1000)
        if fixed:
            a = self.inputs.assets.get(fixed["asset"])
            if not a or (a.original and not self.trial) or (fixed["start"], fixed["end"]) != (e.start, e.end):
                raise ValueError(REVIEW)
            v = match.View(a, fixed["segment"])
            if remix._asset_identity(a) != fixed["clip"]["asset"]:
                raise ValueError(REVIEW)
            partial = "/" in lock["key"]
            p = self.pick(target, v, length, "已固定子镜，其他画面须通过衔接检查" if partial else "已固定成片画面", True)
            if p.row.replacement.speed != fixed["speed"]:
                raise ValueError(REVIEW)
            clip = dict(files=self.inputs.resolve(v))
            original = p.row.replacement.model_copy(update={"edits": {
                int(at): Replacement.model_validate(edit) for at, edit in fixed.get("edits", {}).items()}})
            if original.edits:
                assemble(self.inputs, clip, original)
            elif not partial and self.footage.unchanged(p, self.main, (e.start, e.end)):
                p.visual, p.repeat = "", length
            if clip["files"] != fixed["clip"]["files"] or clip.get("edits") != fixed["clip"].get("edits"):
                raise ValueError(REVIEW)
            speech.picture_check(self.dialogue, rules, v.field("features"), True)
            self.groups.append([p])
            if partial or original.edits:
                self.siblings(e, target, v, original, partial)
            return
        if lock:
            options = match.Matches([], "已固定原画面")
        elif target.kind in remix.clip_library.WHOLE_NAMES:
            options = match.Matches([], remix.clip_library.WHOLE_NAMES[target.kind] + "保留完整音画")
        elif target.kind == "fragment":
            options = match.Matches([], "保留短残片")
        elif target.family_key:
            views = [match.View(a) for a in self.portraits
                     if target.origin_key and a.subtype == target.subtype and a.family_key != target.family_key
                     and not match.overlap(view, match.View(a))]
            options = match.Matches(views, "暂无来源已确认的同类妆造")
        else:
            slot_vo = self.main.speech(e.start, e.end, display=True)
            if self.dialogue:
                edited_changes = self.dialogue.on(self.main.times[e.start], self.main.times[e.end])
                if edited_changes:
                    slot_vo = " ".join(str(ed["text"]) for _, ed in edited_changes)
            options = self.pool.find(
                view, keep=False, local=local or bool(view.profile.get("scene")),
                duration=1, vo_text=slot_vo, trial=self.trial,
            )
        options = remix._eligible(self.inputs, target, options, self.trial)
        if protected and options.choices:
            options = match.Matches([], "保留完整音画及原字幕")
        options.choices.sort(key=lambda v: (abs(self.inputs.donor(v).times[v.end] -
                             self.inputs.donor(v).times[v.start] - duration), v.asset.usage_count))
        choices = [self.pick(target, v, length) for v in options.choices
                   if not rules or (rules[1] <= v.field("features") and not rules[2] & v.field("features"))]
        row = remix.position(self.inputs, target, None, options.reason or "保留原画面")
        compatible = speech.picture_check(self.dialogue, rules, view.field("features"), bool(lock))
        choices.append(Pick(row, "", origins(view, self.main), length, bool(lock), blocked=not compatible))
        self.groups.append(choices)

    def siblings(self, e, target, view, item, partial):
        # The child lock preserves its complete physical interval and inherited speed.
        # No local swaps can be inferred from a matching action alone.
        movie = self.inputs.donor(view)
        children = {(a.start_frame, a.end_frame): a for a in self.inputs.assets.values()
                    if a.source_id == item.source_id and a.kind == "shot"}
        for a, b in intervals(movie, item):
            child = children.get((a, b))
            at = f"{e.start}/{a}"
            pin = self.locks.get(f"{code(e)}/{a}-{b}")
            edit = item.edits.get(a)
            if pin:
                saved = pin["rows"][0]
                if (saved["asset"], saved["segment"], saved["speed"]) != (item.asset_id, item.segment, item.speed):
                    raise ValueError(REVIEW)
                stored = saved.get("edits", {}).get(str(a))
                edit = Replacement.model_validate(stored) if stored else None
            locked = bool(pin) or not partial
            if not child:
                if edit:
                    raise ValueError(REVIEW)
                continue
            length = round((movie.times[b]-movie.times[a]) / item.speed * self.scale/1000)
            base = repeated(match.View(child), movie, self.main, self.copies, length)
            opts = self.pool.find(match.View(child), keep=False, local=True, duration=1)
            variants = []
            for alt in opts.choices:
                if alt.asset.original and not self.trial:
                    continue
                donor = self.inputs.donor(alt)
                speed = (donor.times[alt.end]-donor.times[alt.start]) * item.speed/(movie.times[b]-movie.times[a])
                if not .8-1e-8 <= speed <= 1.2+1e-8 or match.overlap(match.View(target), alt):
                    continue
                try:
                    self.inputs.resolve(alt)
                except (KeyError, OSError, ValueError):
                    continue
                choice = self.pick(target, alt, length, "子镜衔接已核对", locked)
                choice.row.replacement.speed = round(speed, 8)
                choice.repeat -= base
                choice.slot = at
                variants.append(choice)
            if locked:
                if edit:
                    keep = next((p for p in variants if p.row.replacement == edit), None)
                    if not keep:
                        raise ValueError(REVIEW)
                    self.groups.append([keep])
            elif variants:
                variants.sort(key=lambda p: abs(p.row.replacement.speed-1))
                variants = [p for p in variants if not self.footage.unchanged(p, movie, (a, b))]
                if not variants:
                    continue
                variants.append(Pick(remix.position(self.inputs, target, None, "保持原有衔接"),
                                     "", frozenset(), 0, slot=at))
                for pick in variants:
                    pick.slot_ms = length * 1000 / self.scale
                self.groups.append(variants)

    def pick(self, target, v, length, reason=None, pinned=False):
        row = remix.position(self.inputs, target, v, reason)
        movie = self.inputs.donor(v)
        vg_key = str((v.profile or {}).get("visual_group_id") or "") or None
        return Pick(row, remix.digest([row.end_frame, identity(v, self.evidence)]), origins(v, movie),
                    repeated(v, movie, self.main, self.copies, length), pinned, visual_key=vg_key)

    def plan(self, picks):
        s = self.main.source
        rows = sorted((p.row.model_copy(deep=True) for p in picks if not p.slot), key=lambda r: r.start_frame)
        by_start = {r.start_frame: r for r in rows}
        for p in picks:
            if p.slot and p.row.replacement:
                start, child = map(int, p.slot.split("/"))
                by_start[start].replacement.edits[child] = p.row.replacement
        plan = RemixPlan(source_id=s.id, original_name=s.original_name, version=s.version,
                         has_audio=s.stream_info["has_audio"], trial=self.trial, positions=rows,
                         token="", replaced=0, status="unchanged")
        remix.summarize(plan)
        for row in rows:
            repl = row.replacement
            if repl and not repl.custom_id and not allowed_in_whole(self.protected, row.start_frame, row.end_frame, repl.whole):
                raise ValueError("完整段落只允许同类型整段替换")
        plan.has_audio = any(
            True if (r.replacement and r.replacement.custom_id and r.replacement.custom_audio_mode == "donor")
            else (
                self.inputs.movies[r.replacement.source_id].source
                if r.replacement and r.replacement.whole and not r.replacement.custom_id
                else s
            ).stream_info["has_audio"]
            for r in rows
        )
        frozen = self.inputs.freeze(plan)
        # Unrelated catalogue additions don't invalidate a frozen choice.
        frozen.pop("catalog")
        custom_basis = [
            [
                cr.id, cr.slot_key, cr.storage_key, cr.audio_mode,
                bool(cr.has_subtitles), int(cr.trim_start_ms or 0), cr.trim_end_ms,
            ]
            for cr in self.custom_replacements.values()
        ]
        basis = [frozen, picture(picks), recipe(picks), list(self.locks.values()), custom_basis]
        if self.dialogue:
            self.dialogue.apply(plan)
            basis.extend([self.dialogue.version, self.dialogue.edits])
        plan.token = remix.digest(basis)
        return plan, frozen

    def limits(self):
        # Attribute the minimum reachable timeline, not the user's current manual choices.
        space = self.space
        minimum = getattr(self, "explicit", None)
        if minimum is None:
            minimum = (next(space.generate(min(space.capacity))) if space.capacity
                       else [group[-1] for group in self.groups])
        amounts = Counter()
        for pick in minimum:
            amounts[pick.row.start_frame] += pick.repeat
        result = Counter()
        for pick in minimum:
            if pick.slot or not amounts[pick.row.start_frame]:
                continue
            reason = pick.row.reason
            if pick.pinned:
                key = "已固定"
            elif pick.row.replacement:
                key = "已确认重合"
            elif "口型" in reason or "一镜到底" in reason:
                key = "口型与一镜到底"
            elif "时长" in reason:
                key = "时长"
            elif "同源" in reason:
                key = "同源"
            elif any(term in reason for term in ("暂无", "待开发者", "候选", "缺失")):
                key = "无合格素材"
            else:
                key = "其他衔接与避重限制"
            result[key] += amounts[pick.row.start_frame]
        return result

    def tree(self, result=None, parent=None):
        saved = {(r.start_frame, r.end_frame): r for r in result.positions} if result else {}
        actual = {row.start_frame: row for row in result.positions if row.replacement} if result else {
            g[0].row.start_frame: g[0].row for g in self.groups
            if g[0].pinned and not g[0].slot and g[0].row.replacement}
        if parent and not result:
            for r in parent.positions:
                if r.replacement and r.replacement.whole and not any(
                        l["frames"][0] < r.end_frame and l["frames"][-1] > r.start_frame for l in self.locks.values()):
                    actual[r.start_frame] = r
        def node(e):
            info = dict(key=code(e), name=e.data["name"], first=e.first, last=e.last)
            if e.kind in remix.clip_library.WHOLE_NAMES:
                info["section"] = e.kind
            row = actual.get(e.start)
            if row and row.replacement.custom_id and row.end_frame == e.end:
                children = [node(c) for c in e.children]
                original = saved.get((e.start, e.end))
                return dict(info, start_ms=self.main.times[e.start], end_ms=self.main.times[e.end],
                            children=children,
                            speech="" if row.replacement.custom_audio_mode == "donor" else (
                                original.speech if original else self.main.speech(e.start, e.end, display=True)))
            if row and row.replacement.whole and row.end_frame == e.end:
                return dict(info, start_ms=row.start_ms, end_ms=row.end_ms, children=[], whole_asset=row.replacement.asset_id, speech=row.replacement.speech)
            if e.kind in ("promo",):
                children = [node(c) for c in e.children]
            elif (
                e.kind in remix.clip_library.WHOLE_NAMES
                and len(e.children) == 1
                and e.children[0].start == e.start
                and e.children[0].end == e.end
            ):
                only = e.children[0]
                if row and row.end_frame == e.end and not row.replacement.whole:
                    children = donor_children(self.inputs, row)
                elif only.children:
                    children = [node(c) for c in only.children]
                else:
                    children = []
            elif row and row.end_frame == e.end and e.kind not in remix.clip_library.WHOLE_NAMES:
                children = donor_children(self.inputs, row)
            else:
                children = [node(c) for c in e.children]
            original = saved.get((e.start, e.end))
            return dict(info, start_ms=self.main.times[e.start], end_ms=self.main.times[e.end], children=children,
                        speech=original.speech if original else self.main.speech(e.start, e.end, display=True))
        roots = {r.start_frame: self.nodes[f"{r.start_frame}-{r.end_frame}"] for r in self.ranges}
        return [node(roots.get(e.start, e)) for e in self.entries
                if not any(r.start_frame < e.start < r.end_frame for r in self.ranges)]
