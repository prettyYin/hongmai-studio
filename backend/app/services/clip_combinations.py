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


def durations(picks):
    # Pinned parents are constant across the batch. Their editable children
    # contribute only their own retimed interval, never the entire parent.
    result = Counter()
    for p in picks:
        if not p.pinned:
            if p.shot_durations:
                for key, ms in p.shot_durations:
                    if ms > 0:
                        result[key] += int(ms)
            else:
                result[p.footage] += round(1000 * (p.slot_ms or output_duration(p.row)))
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


class _BudgetExceeded(Exception):
    pass


class Space:
    """State retains only sources that can affect a later decision.

    An existing over-limit original or explicit lock may be kept. As soon as a
    new placement uses that source, the hard two-placement limit applies.
    Falls back cleanly to fast bounded mask sampling when the exact DP exceeds
    CPU/memory budgets (e.g. 25+ replaceable slots with many shared candidates).
    """
    def __init__(self, groups, history, *, allow_original=False):
        # A whole option at the first shot jumps past every child. Even a
        # single-option child is conditional, so it cannot enter the fixed sum.
        self._ready = False
        self._approx = False
        self._masks = {}
        self._raw_capacity = Counter()
        self.fixed, self.groups = [], []
        covered = -1
        for group in groups:
            if len(group) == 1 and not group[0].whole and group[0].row.start_frame >= covered:
                self.fixed.append(group[0])
            else:
                self.groups.append(group)
            if group[0].whole:
                covered = group[0].row.end_frame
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
        for old in history:
            key = tuple(sorted(old.items()))
            if key in self.banned:
                continue
            self.banned.add(key)
            picks = self.resolve(old, visual=True)
            if picks:
                us = sum(p.repeat for p in picks)
                if us in self.capacity:
                    self.capacity[us] -= 1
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

    def alternatives(self, levels, usage, seen):
        # Round-robin across the explicitly allowed repeat levels. A large
        # first level must not hide every other level in the search window.
        streams = deque(self.generate(level, usage=usage) for level in levels)
        while streams:
            stream = streams.popleft()
            picks = next(stream, None)
            if picks is not None:
                streams.append(stream)
                key = tuple(sorted(picture(picks).items()))
                if key not in seen:
                    yield key, picks

    def batch(self, first, levels, count):
        """Keep the preview, then minimize the worst overlap with any earlier pick."""
        yield first
        if count <= 1:
            return
        seen = {tuple(sorted(picture(first).items()))}
        selected = [durations(first)]
        usage = Counter(selected[0].keys())
        pool = {}
        # Small spaces are scored exhaustively. In a large space, revisit
        # least-used branches first without materializing the Cartesian product.
        exhaustive = sum(self.capacity[u] for u in levels) <= 1024
        for i in range(count-1):
            if not exhaustive or i == 0:
                pool.clear()
                for key, picks in self.alternatives(levels, usage, seen):
                    times = durations(picks)
                    scores = [overlap(times, old) for old in selected]
                    pool[key] = (max(scores), sum(scores), times, picks)
                    if not exhaustive and len(pool) >= 128:
                        break
            if not pool:
                return
            best = min(pool, key=lambda k: pool[k][:2])
            _, _, times, picks = pool.pop(best)
            yield picks
            if i == count-2:
                return
            seen.add(best)
            selected.append(times)
            usage.update(times.keys())
            if exhaustive:
                for key, (worst, total, other, candidate) in pool.items():
                    score = overlap(other, times)
                    pool[key] = max(worst, score), total+score, other, candidate

    def generate(self, us, preferred=None, *, usage=None):
        ordered = self.groups
        if usage:
            ordered = [sorted(g, key=lambda p: _pick_usage(p, usage)) for g in ordered]
        elif preferred:
            ordered = [sorted(g, key=lambda p: recipe([p]).get(p.at) != preferred.get(p.at)) for g in ordered]

        if self._approx:
            masks_list = self._masks.get(us, [])
            if not masks_list:
                return

            def walk_mask(pos, state, changed, picks, mask):
                if pos == len(mask):
                    if changed and sum(p.repeat for p in picks) == us and not self.taken(picks):
                        yield picks
                    return
                idx, is_repl, is_whole = mask[pos]
                cands = [
                    p for p in ordered[idx]
                    if bool(p.row.replacement) == is_repl and p.whole == is_whole and not p.blocked
                ]
                for p in cands:
                    step = self.advance(idx, state, changed, p)
                    if step is None:
                        continue
                    yield from walk_mask(pos + 1, step[1], step[2], picks + [p], mask)

            waiting = []
            for mask in masks_list:
                variants = walk_mask(0, self.start, self.changed, self.fixed, mask)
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
