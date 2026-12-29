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

    @property
    def at(self):
        return self.slot or str(self.row.start_frame)

    @property
    def footage(self):
        # Reusing a donor at a different position still reuses its footage.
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
            result[p.footage] += round(1000 * (p.slot_ms or output_duration(p.row)))
    return result


def overlap(left, right):
    common = sum(min(ms, right[k]) for k, ms in left.items() if k in right)
    return 2 * common / max(1, left.total() + right.total())


class Space:
    """State retains only sources that can affect a later decision.

    An existing over-limit original or explicit lock may be kept. As soon as a
    new placement uses that source, the hard two-placement limit applies.
    """
    def __init__(self, groups, history, *, allow_original=False):
        # A whole option at the first shot jumps past every child. Even a
        # single-option child is conditional, so it cannot enter the fixed sum.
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
                    if isinstance(k, str) and k.startswith(("person/", "whole/"))}
        if any(base[k] > 1 for k in replaced):
            raise ValueError("已固定的整段画面与其他推荐人或素材重复，请先解除固定")
        self.excess = any(n > 2 for n in base.values())
        self.start = tuple(sorted((k, min(n, 3), k in replaced) for k, n in base.items() if k in self.future[0]))

        @lru_cache(None)
        def counts(n, state, changed):
            if n == len(self.groups):
                return Counter({0: 1}) if changed else Counter()
            result = Counter()
            for p in self.groups[n]:
                step = self.advance(n, state, changed, p)
                if step:
                    for us, amount in counts(*step).items():
                        result[us+p.repeat] += amount
            return result

        self.counts = counts
        self.capacity = {us+self.offset: count for us, count in counts(0, self.start, self.changed).items()}
        self.banned = set()
        for old in history:
            key = tuple(sorted(old.items()))
            if key in self.banned:
                continue
            self.banned.add(key)
            picks = self.resolve(old, visual=True)
            if picks:
                us = sum(p.repeat for p in picks)
                self.capacity[us] -= 1
        self.capacity = {u: c for u, c in sorted(self.capacity.items()) if c}
        if any(p.blocked for p in self.fixed):
            self.capacity.clear()

    def advance(self, n, state, changed, pick):
        if pick.blocked:
            return None
        used = {k: (count, added) for k, count, added in state}
        new = bool(pick.row.replacement)
        for k in pick.origins:
            count, added = used.get(k, (0, False))
            limit = 1 if isinstance(k, str) and k.startswith(("person/", "whole/")) else 2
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
            return picks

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
            ordered = [sorted(g, key=lambda p: usage[p.footage]) for g in ordered]
        elif preferred:
            ordered = [sorted(g, key=lambda p: recipe([p]).get(p.at) != preferred.get(p.at)) for g in ordered]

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
