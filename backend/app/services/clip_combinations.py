"""Count feasible timelines without constructing their Cartesian product."""
from collections import Counter, deque
from dataclasses import dataclass
from functools import lru_cache

from app.schemas.clip_remix import Position, output_duration


@dataclass
class Pick:
    row: Position
    visual: str
    origins: frozenset
    repeat: int
    pinned: bool = False
    slot: str | None = None
    whole: bool = False
    blocked: bool = False
    slot_ms: float | None = None
    visual_key: str | None = None
    shot_durations: tuple[tuple[object, int], ...] = ()
    overlap_ratio: float = 0.0
    exempt: bool = False

    @property
    def at(self):
        return self.slot or str(self.row.start_frame)

    @property
    def footage(self):
        # Reusing a donor (or another cut/duration of the same mother shot) reuses its footage.
        if self.visual_key:
            return ("vg", self.visual_key)
        v = self.row.replacement
        return (v.source_id, v.start_frame, v.end_frame) if v else self.at


def picture(picks):
    # Retained shots are implicit. Splitting a retained group cannot bypass history.
    return {p.at: p.visual for p in picks if p.row.replacement and p.visual}


def recipe(picks):
    return {p.at: [p.row.replacement.asset_id, p.row.replacement.segment]
            for p in picks if p.row.replacement}


def durations(
    picks,
    *,
    fixed_ats: frozenset[str] | set[str] | None = None,
    exempt_positions: frozenset[str] | set[str] | None = None,
):
    # Pinned/fixed/exempt constant positions never contribute to inter-output overlap so
    # diversity is measured strictly across variable replaceable footage.
    result = Counter()
    for p in picks:
        if (
            p.pinned
            or p.exempt
            or (fixed_ats is not None and p.at in fixed_ats)
            or (exempt_positions is not None and p.at in exempt_positions)
        ):
            continue
        if p.shot_durations:
            for key, ms in p.shot_durations:
                if ms > 0:
                    result[key] += int(ms)
        else:
            result[p.footage] += round(1000 * (p.slot_ms or output_duration(p.row)))
    return result


def encode_footage(times: Counter) -> list[list]:
    """Serialize durations() Counter into compact JSON-safe [[key, ms], ...]."""
    out = []
    for key, ms in times.items():
        if ms <= 0:
            continue
        if isinstance(key, tuple) and len(key) == 2 and key[0] == "vg":
            enc = f"vg:{key[1]}"
        elif isinstance(key, tuple) and len(key) == 3:
            enc = f"f:{int(key[0])}:{int(key[1])}:{int(key[2])}"
        else:
            enc = f"p:{key}"
        out.append([enc, int(ms)])
    return out


def decode_footage(raw) -> Counter:
    """Restore a durations() Counter from encode_footage() output."""
    result = Counter()
    if not isinstance(raw, list):
        return result
    for entry in raw:
        if not isinstance(entry, (list, tuple)) or len(entry) != 2:
            continue
        enc, ms = entry
        if not isinstance(enc, str) or not isinstance(ms, (int, float)) or ms <= 0:
            continue
        if enc.startswith("vg:"):
            key = ("vg", enc[3:])
        elif enc.startswith("f:"):
            parts = enc.split(":")
            if len(parts) != 4:
                continue
            try:
                key = (int(parts[1]), int(parts[2]), int(parts[3]))
            except ValueError:
                continue
        elif enc.startswith("p:"):
            key = enc[2:]
        else:
            key = enc
        result[key] += int(ms)
    return result


def _pick_usage(p, usage):
    if p.shot_durations:
        total_ms = sum(ms for _, ms in p.shot_durations)
        if total_ms > 0:
            return sum(usage[k] * ms for k, ms in p.shot_durations) / total_ms
    return usage[p.footage]


def overlap(left, right):
    common = sum(min(ms, right[k]) for k, ms in left.items() if k in right)
    return 2 * common / max(1, left.total() + right.total())


_EXACT_MAX_GROUPS = 10
_EXACT_MAX_CALLS = 2000
_EXACT_MAX_KEYS = 256
_APPROX_CAP_PER_LEVEL = 50_000
INTER_OUTPUT_MAX_OVERLAP = 0.40
MAX_EFFECTIVE_PACK = 50


class _BudgetExceeded(Exception):
    pass


class Space:
    """State retains only sources that can affect a later decision.

    An existing over-limit original or explicit lock may be kept. As soon as a
    new placement uses that source, the hard two-placement limit applies.
    Falls back cleanly to fast bounded mask sampling when the exact DP exceeds
    CPU/memory budgets (e.g. 25+ replaceable slots with many shared candidates).
    """
    def __init__(
        self,
        groups,
        history,
        *,
        allow_original=False,
        history_footage=None,
        max_inter_overlap: float | None = INTER_OUTPUT_MAX_OVERLAP,
    ):
        # A whole option at the first shot jumps past every child. Even a
        # single-option child is conditional, so it cannot enter the fixed sum.
        self._ready = False
        self._approx = False
        self._masks = {}
        self._mask_meta_cache = {}
        self._raw_capacity = Counter()
        self.max_inter_overlap = max_inter_overlap
        self.fixed, self.groups = [], []
        covered = -1
        for group in groups:
            if len(group) == 1 and not group[0].whole and group[0].row.start_frame >= covered:
                self.fixed.append(group[0])
            else:
                self.groups.append(group)
            if group[0].whole:
                covered = group[0].row.end_frame
        self.fixed_ats = frozenset(p.at for p in self.fixed)
        self.exempt_positions = (
            frozenset(p.at for p in self.fixed if p.exempt)
            | frozenset(p.at for g in self.groups for p in g if p.exempt)
        )
        self.after = {}
        for i, group in enumerate(self.groups):
            if group[0].whole:
                end = group[0].row.end_frame
                self.after[i] = next((j for j in range(i+1, len(self.groups))
                                      if self.groups[j][0].row.start_frame >= end), len(self.groups))
        self.offset = sum(p.repeat for p in self.fixed)
        self.changed = allow_original or bool(picture(self.fixed))
        self.future = [set() for _ in range(len(self.groups)+1)]
        for n in reversed(range(len(self.groups))):
            self.future[n] = self.future[n+1].union(*(p.origins for p in self.groups[n]))
        base = Counter(k for p in self.fixed for k in p.origins)
        replaced = {k for p in self.fixed if p.row.replacement for k in p.origins
                    if isinstance(k, str) and k.startswith(("person/", "whole/", "copy/"))}
        if any(base[k] > 1 for k in replaced):
            raise ValueError("已固定的画面存在同源重复或与其他推荐人重复，请先解除固定")
        self.excess = any(n > 2 for n in base.values())
        self.start = tuple(sorted((k, min(n, 3), k in replaced) for k, n in base.items() if k in self.future[0]))

        exact_ok = len(self.groups) <= _EXACT_MAX_GROUPS
        if exact_ok:
            call_count = 0

            @lru_cache(None)
            def counts(n, state, changed):
                nonlocal call_count
                call_count += 1
                if call_count > _EXACT_MAX_CALLS:
                    raise _BudgetExceeded()
                if n == len(self.groups):
                    return Counter({0: 1}) if changed else Counter()
                result = Counter()
                for p in self.groups[n]:
                    step = self.advance(n, state, changed, p)
                    if step:
                        for us, amount in counts(*step).items():
                            result[us+p.repeat] += amount
                            if len(result) > _EXACT_MAX_KEYS:
                                raise _BudgetExceeded()
                return result

            try:
                self.counts = counts
                self.capacity = {us+self.offset: count for us, count in counts(0, self.start, self.changed).items()}
            except _BudgetExceeded:
                counts.cache_clear()
                exact_ok = False

        if not exact_ok:
            self._build_approx()

        self.banned = set()
        self.history_durations: list[Counter] = []
        raw_history_footage = list(history_footage or ())
        for idx, encoded in enumerate(raw_history_footage):
            decoded = decode_footage(encoded)
            if decoded:
                self.history_durations.append(decoded)
        for idx, old in enumerate(history):
            key = tuple(sorted(old.items()))
            if key in self.banned:
                continue
            self.banned.add(key)
            has_saved_fp = idx < len(raw_history_footage) and bool(raw_history_footage[idx])
            picks = self.resolve(old, visual=True)
            if picks:
                us = sum(p.repeat for p in picks)
                if us in self.capacity:
                    self.capacity[us] -= 1
                if not has_saved_fp:
                    t = durations(picks, fixed_ats=self.fixed_ats, exempt_positions=self.exempt_positions)
                    if t:
                        self.history_durations.append(t)
        self.capacity = {u: c for u, c in sorted(self.capacity.items()) if c > 0}
        if any(p.blocked for p in self.fixed):
            self.capacity.clear()
        self._raw_capacity = Counter(self.capacity)
        self._ready = True

    def _greedy_mask_timeline(self, replace_set, *, prefer_whole=False):
        picks = self.fixed.copy()
        mask = []
        n, state, changed = 0, self.start, self.changed
        while n < len(self.groups):
            group = self.groups[n]
            chosen = None
            step = None
            if n in replace_set:
                cands = [p for p in group if p.row.replacement and not p.blocked]
                if prefer_whole:
                    cands.sort(key=lambda p: (not p.whole, p.repeat))
                else:
                    cands.sort(key=lambda p: (p.whole, p.repeat))
                for p in cands:
                    st = self.advance(n, state, changed, p)
                    if st is not None:
                        chosen, step = p, st
                        break
            if chosen is None:
                fallbacks = [p for p in group if not p.row.replacement and not p.blocked]
                if not fallbacks:
                    fallbacks = [p for p in group if not p.blocked]
                for p in fallbacks:
                    st = self.advance(n, state, changed, p)
                    if st is not None:
                        chosen, step = p, st
                        break
            if chosen is None:
                return None
            mask.append((n, bool(chosen.row.replacement), chosen.whole))
            picks.append(chosen)
            n, state, changed = step
        if not changed:
            return None
        return picks, tuple(mask)

    def _estimate_mask_capacity(self, mask):
        cap = 1
        for i, is_repl, is_whole in mask:
            if not is_repl:
                continue
            group = self.groups[i]
            n_opts = sum(1 for p in group if p.row.replacement and not p.blocked and p.whole == is_whole)
            if n_opts > 1:
                cap *= n_opts
                if cap >= _APPROX_CAP_PER_LEVEL:
                    return _APPROX_CAP_PER_LEVEL
        return max(1, cap)

    def _build_approx(self):
        self._approx = True
        self._masks = {}
        self.capacity = {}
        replaceable = []
        whole_indices = []
        for i, group in enumerate(self.groups):
            repls = [p for p in group if p.row.replacement and not p.blocked]
            if not repls:
                continue
            keep = next((p for p in group if not p.row.replacement), group[-1])
            min_rep = min(p.repeat for p in repls)
            saving = keep.repeat - min_rep
            replaceable.append((saving, i))
            if any(p.whole for p in repls):
                whole_indices.append(i)

        by_desc = [i for _, i in sorted(replaceable, key=lambda row: (-row[0], row[1]))]
        by_asc = [i for _, i in sorted(replaceable, key=lambda row: (row[0], row[1]))]

        candidates = []
        total_r = len(by_desc)
        if total_r:
            desc_steps = sorted({max(1, round(total_r * k / min(total_r, 30))) for k in range(1, min(total_r, 30) + 1)}, reverse=True)
            for k in desc_steps:
                candidates.append((set(by_desc[:k]), False))
            asc_steps = sorted({max(1, round(total_r * k / min(total_r, 15))) for k in range(1, min(total_r, 15) + 1)})
            for k in asc_steps:
                candidates.append((set(by_asc[:k]), False))
            stride = max(1, total_r // 12)
            for idx in by_desc[::stride][:12]:
                candidates.append(({idx}, False))
        if whole_indices:
            candidates.append((set(by_desc), True))
            candidates.append((set(whole_indices), True))
            for wi in whole_indices[:6]:
                candidates.append(({wi}, True))
        if self.changed and not candidates:
            candidates.append((set(), False))

        seen_masks = set()
        for rset, pref_whole in candidates:
            res = self._greedy_mask_timeline(rset, prefer_whole=pref_whole)
            if not res:
                continue
            picks, mask = res
            if mask in seen_masks:
                continue
            seen_masks.add(mask)
            us = sum(p.repeat for p in picks)
            self._masks.setdefault(us, []).append(mask)
            self.capacity[us] = min(_APPROX_CAP_PER_LEVEL, self.capacity.get(us, 0) + self._estimate_mask_capacity(mask))

        self.counts = lambda n, state, changed: self._raw_capacity if self.capacity else Counter()

    def advance(self, n, state, changed, pick):
        if pick.blocked:
            return None
        used = {k: (count, added) for k, count, added in state}
        new = bool(pick.row.replacement)
        for k in pick.origins:
            count, added = used.get(k, (0, False))
            limit = 1 if isinstance(k, str) and k.startswith(("person/", "whole/", "copy/")) else 2
            if count >= limit and (added or new):
                return None
            used[k] = min(count+1, 3), added or new
        following = self.after[n] if pick.whole else n+1
        return (following, tuple(sorted((k, *v) for k, v in used.items() if k in self.future[following])),
                changed or (new and bool(pick.visual)))

    def resolve(self, wanted, *, visual=False):
        picks = self.fixed.copy()
        n, state, changed = 0, self.start, self.changed
        identify = picture if visual else recipe
        while n < len(self.groups):
            group = self.groups[n]
            pick = next((p for p in group if identify([p]).get(p.at) == wanted.get(p.at)), None)
            if not pick or not (step := self.advance(n, state, changed, pick)):
                return None
            n, state, changed = step
            picks.append(pick)
        if identify(picks) == wanted and (changed or not visual):
            if self._ready and self._approx and not visual and not self.taken(picks):
                us = sum(p.repeat for p in picks)
                mask = tuple(
                    (self._group_idx(p), bool(p.row.replacement), p.whole)
                    for p in picks[len(self.fixed):]
                )
                if mask not in self._masks.get(us, ()):
                    self._masks.setdefault(us, []).append(mask)
                if us not in self.capacity:
                    self.capacity[us] = 1
                    self.capacity = dict(sorted(self.capacity.items()))
            return picks

    def _group_idx(self, pick):
        for i, group in enumerate(self.groups):
            if any(p is pick for p in group):
                return i
        return -1

    def taken(self, picks):
        return tuple(sorted(picture(picks).items())) in self.banned

    def conflicts_history(self, picks, *, max_overlap: float | None = None) -> bool:
        if self.taken(picks):
            return True
        limit = self.max_inter_overlap if max_overlap is None else max_overlap
        if limit is not None and self.history_durations:
            times = durations(picks, fixed_ats=self.fixed_ats, exempt_positions=self.exempt_positions)
            if times and any(overlap(times, old_t) > limit for old_t in self.history_durations):
                return True
        return False

    def alternatives(self, levels, usage, seen, *, max_nodes=2500):
        # Round-robin across the explicitly allowed repeat levels. A large
        # first level must not hide every other level in the search window.
        streams = deque(self.generate(level, usage=usage, max_nodes=max_nodes) for level in levels)
        while streams:
            stream = streams.popleft()
            picks = next(stream, None)
            if picks is not None:
                streams.append(stream)
                key = tuple(sorted(picture(picks).items()))
                if key not in seen:
                    yield key, picks

    def _get_mask_meta(self, mask):
        cached = self._mask_meta_cache.get(mask)
        if cached is not None:
            return cached
        mask_cands = []
        for idx, is_repl, is_whole in mask:
            cands = []
            for p in self.groups[idx]:
                if bool(p.row.replacement) == is_repl and p.whole == is_whole and not p.blocked:
                    limits = tuple(
                        (k, 1 if isinstance(k, str) and k.startswith(("person/", "whole/", "copy/")) else 2)
                        for k in p.origins
                    )
                    if p.shot_durations:
                        fkeys = tuple(k for k, ms in p.shot_durations if ms > 0)
                    else:
                        fkeys = (p.footage,)
                    cands.append((p, p.repeat, bool(p.row.replacement), limits, fkeys))
            if not cands:
                self._mask_meta_cache[mask] = False
                return None
            mask_cands.append((idx, cands))
        m = len(mask_cands)
        min_rem = [0] * (m + 1)
        for pos in range(m - 1, -1, -1):
            min_rem[pos] = min_rem[pos + 1] + min(item[1] for item in mask_cands[pos][1])
        meta = (mask_cands, min_rem)
        self._mask_meta_cache[mask] = meta
        return meta

    def _greedy_diverse_pick(self, mask, max_repeat, selected, usage, seen, *, jitter: int = 0):
        """Single forward pass (zero backtracking) picking unused footage under max_repeat."""
        if not mask:
            return None
        meta = self._get_mask_meta(mask)
        if not meta:
            return None
        mask_cands, min_rem = meta

        cur_repeat = self.offset
        if cur_repeat + min_rem[0] > max_repeat:
            return None

        picks = self.fixed.copy()
        used = {k: (count, added) for k, count, added in self.start}
        changed = self.changed
        for pos, (_idx, cands) in enumerate(mask_cands):
            rem_min = min_rem[pos + 1]
            span = len(cands)
            best = None
            best_rank = None
            for cand_idx, (p, p_rep, is_new, limits, fkeys) in enumerate(cands):
                next_rep = cur_repeat + p_rep
                if next_rep + rem_min > max_repeat:
                    continue
                hits = 1 if any(usage.get(k, 0) > 0 for k in fkeys) else 0
                if best_rank is not None and hits > best_rank[0]:
                    continue
                u_score = _pick_usage(p, usage) if hits else 0
                rank = (hits, u_score, p_rep, (cand_idx + jitter * 7 + pos * 3) % span)
                if best_rank is not None and rank >= best_rank:
                    continue
                ok = True
                for k, lim in limits:
                    entry = used.get(k)
                    if entry is not None and entry[0] >= lim and (entry[1] or is_new):
                        ok = False
                        break
                if not ok:
                    continue
                best_rank = rank
                best = (p, is_new, limits, next_rep)
            if best is None:
                return None
            p, is_new, limits, cur_repeat = best
            for k, _ in limits:
                entry = used.get(k)
                if entry is None:
                    used[k] = (1, is_new)
                else:
                    used[k] = (min(entry[0] + 1, 3), entry[1] or is_new)
            changed = changed or (is_new and bool(p.visual))
            picks.append(p)

        if not changed or cur_repeat > max_repeat or self.taken(picks):
            return None
        key = tuple(sorted(picture(picks).items()))
        if key in seen:
            return None
        times = durations(picks, fixed_ats=self.fixed_ats, exempt_positions=self.exempt_positions)
        return key, picks, times

    def _sample_masks(self, levels, *, max_masks: int = 8):
        if not levels:
            return []
        asc = sorted({lv for lv in levels if lv in self._masks and self._masks[lv]})
        if not asc:
            return []
        if len(asc) <= max_masks:
            chosen_levels = asc
        else:
            idxs = sorted({round(i * (len(asc) - 1) / (max_masks - 1)) for i in range(max_masks)})
            chosen_levels = [asc[i] for i in idxs]
        # Prefer endpoints (lowest repeat & max_repeat) and spread across middle.
        iterators = [iter(self._masks[lv]) for lv in chosen_levels]
        masks = []
        seen_masks = set()
        while iterators and len(masks) < max_masks:
            next_iters = []
            for it in iterators:
                mask = next(it, None)
                if mask is None:
                    continue
                if mask not in seen_masks:
                    seen_masks.add(mask)
                    masks.append(mask)
                    if len(masks) >= max_masks:
                        break
                next_iters.append(it)
            iterators = next_iters
        return masks

    def _find_next_diverse(self, levels, selected, usage, seen, *, limit, max_repeat):
        """Return (key, picks, times) with max overlap <= limit, or None."""
        if not self._approx and sum(self.capacity.get(u, 0) for u in levels) <= 512:
            best = None
            best_score = None
            for key, picks in self.alternatives(levels, usage, seen):
                times = durations(picks, fixed_ats=self.fixed_ats, exempt_positions=self.exempt_positions)
                scores = [overlap(times, old) for old in selected] if selected else [0.0]
                worst = max(scores)
                if limit is None or worst <= limit:
                    score = (worst, sum(scores))
                    if best_score is None or score < best_score:
                        best_score = score
                        best = (key, picks, times)
            return best

        if self._approx:
            best = None
            best_score = None
            best_seen_local = set()
            masks = self._sample_masks(levels, max_masks=8)
            for mask in masks:
                for jitter in (0, 1, 2):
                    res = self._greedy_diverse_pick(mask, max_repeat, selected, usage, seen, jitter=jitter)
                    if res is None:
                        continue
                    key, picks, times = res
                    if key in best_seen_local:
                        continue
                    best_seen_local.add(key)
                    scores = [overlap(times, old) for old in selected] if selected else [0.0]
                    worst = max(scores)
                    if limit is None or worst <= limit:
                        score = (worst, sum(scores))
                        if best_score is None or score < best_score:
                            best_score = score
                            best = (key, picks, times)
                        if worst <= 0.05:
                            return best
            if best is not None:
                return best

            scanned = 0
            for key, picks in self.alternatives(levels[:4], usage, seen, max_nodes=400):
                scanned += 1
                times = durations(picks, fixed_ats=self.fixed_ats, exempt_positions=self.exempt_positions)
                scores = [overlap(times, old) for old in selected] if selected else [0.0]
                worst = max(scores)
                if limit is None or worst <= limit:
                    score = (worst, sum(scores))
                    if best_score is None or score < best_score:
                        best_score = score
                        best = (key, picks, times)
                if scanned >= 48:
                    break
            return best

        # Non-approx exact space with > 512 capacity: bounded scan.
        best = None
        best_score = None
        eligible = 0
        scanned = 0
        for key, picks in self.alternatives(levels, usage, seen):
            scanned += 1
            times = durations(picks, fixed_ats=self.fixed_ats, exempt_positions=self.exempt_positions)
            scores = [overlap(times, old) for old in selected] if selected else [0.0]
            worst = max(scores)
            if limit is None or worst <= limit:
                eligible += 1
                score = (worst, sum(scores))
                if best_score is None or score < best_score:
                    best_score = score
                    best = (key, picks, times)
            if eligible >= 128 or scanned >= 640:
                break
        return best

    def batch(self, first, levels, count, *, max_overlap: float | None = None):
        """Keep the preview, then greedily pick timelines with pairwise overlap <= max_overlap."""
        limit = self.max_inter_overlap if max_overlap is None else max_overlap
        yield first
        if count <= 1:
            return
        max_repeat = max(levels) if levels else 0
        seen = {tuple(sorted(picture(first).items()))}
        selected = list(self.history_durations)
        usage = Counter()
        for old_t in self.history_durations:
            usage.update(old_t.keys())
        first_times = durations(first, fixed_ats=self.fixed_ats, exempt_positions=self.exempt_positions)
        selected.append(first_times)
        usage.update(first_times.keys())
        for i in range(count - 1):
            found = self._find_next_diverse(
                levels,
                selected,
                usage,
                seen,
                limit=limit,
                max_repeat=max_repeat,
            )
            if found is None:
                return
            best_key, picks, times = found
            yield picks
            if i == count - 2:
                return
            seen.add(best_key)
            selected.append(times)
            usage.update(times.keys())

    def effective_capacities(
        self,
        *,
        first=None,
        target: int | None = None,
        max_overlap: float | None = None,
        max_pack: int = MAX_EFFECTIVE_PACK,
    ) -> list[tuple[int, int]]:
        """Constructive, monotonically non-decreasing (repeat_ceiling, count) under <= max_overlap."""
        raw_levels = sorted(self.capacity)
        if not raw_levels:
            return []
        limit = self.max_inter_overlap if max_overlap is None else max_overlap
        selected = list(self.history_durations)
        seen = set(self.banned)
        usage = Counter()
        for old_t in self.history_durations:
            usage.update(old_t.keys())
        packed = 0
        cap_map: dict[int, int] = {}
        for u in raw_levels:
            if packed >= max_pack:
                cap_map[u] = max_pack
                continue
            allowed_levels = [u, *(x for x in raw_levels if x < u)]
            while packed < max_pack:
                found = self._find_next_diverse(
                    allowed_levels,
                    selected,
                    usage,
                    seen,
                    limit=limit,
                    max_repeat=u,
                )
                if found is None:
                    break
                best_key, _, best_times = found
                seen.add(best_key)
                selected.append(best_times)
                usage.update(best_times.keys())
                packed += 1
            cap_map[u] = packed

        if first is not None and target is not None and target in cap_map:
            if not self.conflicts_history(first, max_overlap=max_overlap):
                first_levels = [target, *(x for x in raw_levels if x < target)]
                first_count = len(list(self.batch(first, first_levels, max_pack, max_overlap=max_overlap)))
                cap_map[target] = first_count
                for u in raw_levels:
                    if u > target and cap_map[u] < first_count:
                        cap_map[u] = first_count
                    elif u < target and cap_map[u] > first_count:
                        cap_map[u] = first_count
        return [(u, cap_map[u]) for u in raw_levels]

    def generate(self, us, preferred=None, *, usage=None, max_nodes=2500):
        ordered = self.groups
        if usage:
            ordered = [sorted(g, key=lambda p: _pick_usage(p, usage)) for g in ordered]
        elif preferred:
            ordered = [sorted(g, key=lambda p: recipe([p]).get(p.at) != preferred.get(p.at)) for g in ordered]

        if self._approx:
            masks_list = self._masks.get(us, [])
            if not masks_list:
                return

            def walk_mask_stream(mask):
                mask_cands = []
                for idx, is_repl, is_whole in mask:
                    cands = [
                        p for p in ordered[idx]
                        if bool(p.row.replacement) == is_repl and p.whole == is_whole and not p.blocked
                    ]
                    if not cands:
                        return
                    mask_cands.append((idx, cands))
                m = len(mask_cands)
                min_rem = [0] * (m + 1)
                max_rem = [0] * (m + 1)
                for pos in range(m - 1, -1, -1):
                    reps = [p.repeat for p in mask_cands[pos][1]]
                    min_rem[pos] = min_rem[pos + 1] + min(reps)
                    max_rem[pos] = max_rem[pos + 1] + max(reps)
                nodes = [0]

                def walk_mask(pos, state, changed, picks, cur_repeat):
                    nodes[0] += 1
                    if nodes[0] > max_nodes:
                        return
                    if cur_repeat + min_rem[pos] > us or cur_repeat + max_rem[pos] < us:
                        return
                    if pos == m:
                        if changed and cur_repeat == us and not self.taken(picks):
                            yield picks
                        return
                    idx, cands = mask_cands[pos]
                    rem_min = min_rem[pos + 1]
                    rem_max = max_rem[pos + 1]
                    for p in cands:
                        next_rep = cur_repeat + p.repeat
                        if next_rep + rem_min > us or next_rep + rem_max < us:
                            continue
                        step = self.advance(idx, state, changed, p)
                        if step is None:
                            continue
                        yield from walk_mask(pos + 1, step[1], step[2], picks + [p], next_rep)

                yield from walk_mask(0, self.start, self.changed, self.fixed, self.offset)

            waiting = []
            for mask in masks_list:
                variants = walk_mask_stream(mask)
                if (first := next(variants, None)) is not None:
                    yield first
                    waiting.append(variants)
            while waiting:
                more = []
                for variants in waiting:
                    if (picks := next(variants, None)) is not None:
                        yield picks
                        more.append(variants)
                waiting = more
            return

        def steps(n, state, changed, left, group):
            for p in group:
                step = self.advance(n, state, changed, p)
                if step and self.counts(*step).get(left-p.repeat):
                    yield p, (*step[1:], left-p.repeat)

        # Enumerate feasible sets of changed positions before a second edit at any set.
        # Equivalent prefixes with the same remaining constraints only need one visit.
        def masks(n, states, groups):
            if n == len(ordered):
                yield groups
                return
            split = {}
            for pick in ordered[n]:
                split.setdefault((bool(pick.row.replacement), pick.whole), []).append(pick)
            for group in split.values():
                later = {step for state in states for _, step in steps(n, *state, group)}
                if later:
                    following = self.after[n] if group[0].whole else n+1
                    yield from masks(following, later, groups+[(n, group)])

        def walk(n, state, changed, left, picks, groups):
            if n == len(groups):
                if changed and not left and not self.taken(picks):
                    yield picks
                return
            i, group = groups[n]
            for p, step in steps(i, state, changed, left, group):
                yield from walk(n+1, *step, picks+[p], groups)

        start = self.start, self.changed, us-self.offset
        waiting = []
        for groups in masks(0, {start}, []):
            variants = walk(0, *start, self.fixed, groups)
            if (first := next(variants, None)) is not None:
                yield first
                waiting.append(variants)
        while waiting:
            more = []
            for variants in waiting:
                if (picks := next(variants, None)) is not None:
                    yield picks
                    more.append(variants)
            waiting = more
