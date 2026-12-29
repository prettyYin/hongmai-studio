"""Read aligned evidence and optionally enqueue missing inputs for the framework editor."""
from __future__ import annotations

import json
from bisect import bisect_left
from dataclasses import dataclass, field

from fastapi import HTTPException
from sqlalchemy import insert, literal, select

from app.config import settings
from app.models import ClipGroupLabel, ClipJob, ClipRevision, ClipSource
from app.services.clip_dialogue import spoken, words
from app.services.clip_framework_groups import Candidate, resolve
from app.services.clip_lab_storage import media_path, read_times
from app.services.clip_recognition import VERSION as GROUP_ENGINE

SHORT_DEMO_MS = 8000


@dataclass
class Evidence:
    bounds: list[int]
    times: list[float]
    groups: list[dict]
    cues: list[dict]
    anchors: list[dict]
    notes: list[str]
    flashes: set[tuple[int, int]] = field(default_factory=set)
    rejected_takes: set[tuple[int, int]] = field(default_factory=set)
    excluded: set[tuple[int, int]] = field(default_factory=set)
    storage_key: str | None = None
    group_inputs: tuple[Candidate, ...] = ()

    def crossing(self, frame):
        return next((g for g in self.groups if g["start"] < frame < g["end"]), None)

    def take_span(self, a, b):
        return (self.bounds.index(b) == self.bounds.index(a) + 1
                or any(g.get("continuous") and (a, b) == (g["start"], g["end"]) for g in self.groups))


def _actions(source, revision, bounds, visual, notes, anchors, cues, overlays):
    # material_groups() can publish a new cache. Read only an exact version match here.
    rows = []
    try:
        path = media_path(source.work_key) / f"action-v1-{revision.version}.json"
        data = json.loads(path.read_bytes())
        identity = data["identity"]
        if all(identity[k] == v for k, v in dict(
            source_id=source.id, brand_id=source.brand_id, spu_id=source.spu_id,
            source_sha256=source.content_sha256, version=revision.version, bounds=bounds
        ).items()):
            rows = [(u["start_frame"], u["end_frame"], u.get("display_name") or u["name"])
                    for u in data["units"]]
            for unit in data["units"]:
                for child in unit.get("children", []):
                    if "start_frame" in child and "end_frame" in child and child.get("name"):
                        rows.append((child["start_frame"], child["end_frame"],
                                     child.get("display_name") or child["name"]))
        else:
            notes.append("动作索引与切点版本不符，未沿用旧组")
    except (OSError, ValueError, TypeError, KeyError):
        notes.append("缺少可用动作索引，请核对连续演示")
    candidates = [Candidate(a,b,name,"action") for a,b,name in rows]
    if visual.get("cuts") == revision.cuts:
        from app.services.clip_recognition import runs
        from app.services.clip_framework_analysis import RULES
        import re

        edges = {r[key] for r in anchors for key in ("start", "end")}
        jumps = set(visual.get("jumps", [])) - edges
        linked = list(runs(bounds, jumps))
        # Keep nested jump cuts even if a longer scene was recognized around them.
        for a, b in [*visual.get("groups", []), *linked]:
            if any(a < f < b for f in edges):
                continue
            text = "".join(c["text"] for c in cues if a <= (c["start"] + c["end"])/2 < b)
            name = "连续跳剪" if (a, b) in linked else "连续画面"
            if re.search(RULES["compare"], text):
                name = "对比展示"
            elif re.search(RULES["howto"], text):
                name = "连续演示"
            candidates.append(Candidate(a,b,name,"jump" if (a,b) in linked else "scene"))
    edges = {r[key] for r in anchors for key in ("start", "end")}
    for a, b in overlays:
        if not any(a < edge < b for edge in edges):
            candidates.append(Candidate(a,b,"连续画面 · 短暂遮挡","overlay"))
    # Keep every candidate for the on-demand motion pass. Only the structural
    # groups constrain draft edits, including pre-existing manual boundaries.
    groups = [dict(start=c.start,end=c.end,name=c.name) for c in resolve(candidates,bounds)]
    return groups, tuple(candidates)


def _cues(lines, times):
    def nearest(ms):
        n = bisect_left(times, ms)
        if n and (n == len(times) or ms - times[n-1] < times[n] - ms):
            n -= 1
        return n

    result = []
    for line in lines:
        a, b = line["start_ms"], line["end_ms"]
        if a >= b or a >= times[-1] or b <= 0 or not words(line):
            continue
        start = min(nearest(a), len(times) - 2)
        result.append(dict(start=start, end=max(start + 1, nearest(b)), text=words(line),
                           speech=spoken(line), speaker=line.get("speaker") or "",
                           matched=line.get("origin") == "matched" and line.get("edit") is None,
                           start_ms=max(0, a), end_ms=min(b, times[-1])))
    return sorted(result, key=lambda row: row["start"])


def _jobs(source, revision, kind):
    kinds = {"recommend": ("recommend", "framework_group"),
             "script": ("script", "framework_script")}.get(kind, (kind,))
    query = select(ClipJob).where(ClipJob.source_id == source.id, ClipJob.kind.in_(kinds))
    if kind != "script":
        query = query.join(ClipRevision, ClipRevision.id == ClipJob.revision_id).where(
            ClipRevision.source_id == source.id, ClipRevision.cuts == revision.cuts)
    return query.order_by(ClipJob.id.desc())


def dependencies(db, source, revision, *, requester=None, retry=False):
    """Read-only by default. Supplement missing inputs using isolated jobs, never re-import."""
    stages = [("recommend", "镜头组", "framework_group", settings.CLIP_RECOMMENDATIONS)]
    if source.stream_info.get("has_audio"):
        stages.append(("script", "口播", "framework_script", settings.CLIP_SCRIPTS))
    tasks = []
    for kind, label, fallback, enabled in stages:
        query = _jobs(source, revision, kind)
        job = db.scalar(query.limit(1))
        status = job.status if job else "missing"
        if status == "ready":
            data = job.result or {}
            key = "lines" if kind == "script" else "groups"
            if data.get("provisional") or not isinstance(data.get(key), list):
                status = "failed"
            elif kind == "recommend" and (data.get("engine") != GROUP_ENGINE
                    or (data.get("visual") or {}).get("cuts") != revision.cuts):
                # Older recognizers could misclassify background shots as standalone takes.
                status = "missing" if job.kind == "recommend" else "failed"
        if status in ("missing", "failed", "cancelled"):
            if not enabled:
                status = "disabled"
            elif requester is not None and (status == "missing" or retry):
                # Compare and insert in one statement so two tabs cannot queue the same retry.
                head = query.with_only_columns(ClipJob.id).limit(1).scalar_subquery()
                values = select(ClipSource.id, literal(requester), literal(fallback),
                                literal("queued"), literal(revision.id)).where(
                    ClipSource.id == source.id, ClipSource.version == revision.version,
                    ClipSource.deleted_at.is_(None), ClipSource.removed_at.is_(None),
                    head == job.id if job else head.is_(None))
                db.execute(insert(ClipJob.__table__).from_select(
                    ["source_id", "created_by", "kind", "status", "revision_id"], values))
                job = db.scalar(query.limit(1))
                if not job:
                    raise HTTPException(409, "原片已更新，请重新加载")
                status = job.status
        tasks.append(dict(label=label, status=status, progress=job.progress if job else 0,
                          job_id=job.id if job else None))
    return tasks


def evidence(db, source, revision):
    bounds = [0, *revision.cuts, source.stream_info["frame_count"]]
    try:
        times = read_times(source.work_key) + [source.stream_info["duration_ms"]]
        if len(times) != bounds[-1] + 1 or any(a >= b for a, b in zip(times, times[1:])):
            raise ValueError
    except (KeyError, TypeError, ValueError, OSError) as exc:
        raise HTTPException(409, "帧索引不完整，请先核对原片") from exc

    def result(kind):
        query = _jobs(source, revision, kind).where(ClipJob.status == "ready")
        job = db.scalar(query.limit(1))
        return job.result or {} if job else {}

    notes = []
    rec = result("recommend")
    visual = rec.get("visual") or source.stream_info.get("recognition") or {}
    cues = _cues(result("script").get("lines", []), times)
    if not any(c["speech"] for c in cues):
        notes.append("没有可用口播，无法判断旁白和语意，请手工校对")
    labels = {(r.start_frame, r.end_frame): r for r in db.scalars(
        select(ClipGroupLabel).where(ClipGroupLabel.source_id == source.id))}
    candidates = {(g["start_frame"], g["end_frame"]): g for g in rec.get("groups", [])}
    aligned = {k: "kol" for k in candidates}
    for g in rec.get("specials", []):
        aligned[g["start_frame"], g["end_frame"]] = g["kind"]
    # An earlier originals snapshot can still be rendering while fresh recognition is ready.
    if not rec.get("visual"):
        for g in result("originals").get("segments", []):
            aligned.setdefault((g["start_frame"], g["end_frame"]), g["kind"])
    manual = {}
    for span, label in labels.items():
        if label.category in ("celebrity", "creator", "person", "one_take"):
            manual[span] = "one_take" if label.category == "one_take" else "kol"
        elif label.category == "exclude" or (label.category == "not_take" and aligned.get(span) == "one_take"):
            aligned.pop(span, None)
    anchors = []
    for (a, b), kind in [*manual.items(), *aligned.items()]:
        if a not in bounds or b not in bounds or a >= b or kind not in ("interview", "promo", "kol", "one_take"):
            continue
        if any(g["start"] < b and a < g["end"] for g in anchors):
            continue
        reasons = [c.replace("达人介绍", "推荐引入") for c in candidates.get((a, b), {}).get("cues", [])]
        anchor = dict(start=a, end=b, kind=kind, manual=(a, b) in manual, reasons=reasons)
        if kind == "kol" and not anchor["manual"] and (closing := candidates.get((a, b), {}).get("closing")):
            anchor["closing"] = closing
        anchors.append(anchor)
    from app.services.clip_framework_visual import effects
    links, flashes = effects(media_path(source.work_key), bounds, times)
    groups, group_inputs = _actions(source, revision, bounds, visual, notes, anchors, cues, links)
    rejected = {span for span, label in labels.items() if label.category in ("not_take", "exclude")}
    if visual.get("cuts") == revision.cuts:
        from app.services.clip_recognition import runs
        continuous = {tuple(span) for span in visual.get("groups", [])}
        continuous.update(runs(bounds, set(visual.get("jumps", []))))
        for g in groups:
            a, b = g["start"], g["end"]
            if ((a, b) in continuous and times[b] - times[a] >= SHORT_DEMO_MS
                    and not any(a < y and x < b for x, y in flashes | rejected)):
                g["continuous"] = True
    excluded = {span for span, label in labels.items() if label.category == "exclude"}
    return Evidence(bounds, times, groups, cues, sorted(anchors, key=lambda r: r["start"]), notes,
                    flashes, rejected, excluded, source.storage_key, group_inputs)


def validate_segments(segments, context, confirm=False):
    at = {frame: i for i, frame in enumerate(context.bounds)}
    prev = 0
    for index, s in enumerate(segments, 1):
        def fail(message):
            raise HTTPException(422, f"第 {index} 段（帧 {s.start}–{s.end}）{message}")

        def check_black(mark):
            if (mark.start not in at or mark.end not in at or mark.end <= mark.start
                    or context.crossing(mark.start) or context.crossing(mark.end)
                    or any(mark.start < g["end"] and g["start"] < mark.end
                           for g in [*context.groups, *context.anchors])
                    or any(mark.start < y and x < mark.end for x, y in context.excluded)
                    or any(mark.start <= (c["start"]+c["end"])/2 < mark.end for c in context.cues)):
                fail("非内容标记须对应独立空白画面，不能覆盖已有标注、内容或镜头组")

        transition = s.transition_before
        if lead := s.non_content_before:
            check_black(lead)
            if transition or lead.start != prev or lead.end != s.start:
                fail("段前非内容标记须与相邻画面连续，不能重复标记转场")
            prev = lead.end
        if transition:
            if (not prev or transition.start != prev or transition.end != s.start
                    or s.start not in at or s.start <= prev or context.crossing(s.start)):
                fail("转场必须完整连接前后两段，且不能拆开镜头组")
            if context.times[s.start] - context.times[prev] > 500:
                fail("转场超过 0.5 秒，请保留为独立内容校对")
        elif s.start != prev:
            fail(f"与前段重叠或遗漏，应从第 {prev} 帧开始")
        if s.end not in at or s.end <= s.start:
            fail("终点越界或不在已有切点上")
        if group := context.crossing(s.end):
            fail(f"拆开了「{group['name']}」组（帧 {group['start']}–{group['end']}）")
        if s.kind == "one_take" and not context.take_span(s.start, s.end):
            fail("一镜到底须对应完整单镜或完整的连续实拍组")
        last = s.start
        for mark in s.internal_transitions:
            if (not s.start < mark.start < mark.end < s.end or mark.start < last
                    or mark.start not in at or mark.end not in at
                    or context.times[mark.end] - context.times[mark.start] > 500):
                fail("段内转场应按切点顺序标记，须在段内且不超过 0.5 秒")
            last = mark.end
        if s.kind != "kol" and s.role:
            fail("仅推荐段可选择推荐者身份")
        if confirm and s.kind == "pending":
            fail("仍待确认，请先选择类型")
        if s.primary in s.secondary or len(set(s.secondary)) != len(s.secondary):
            fail("主次营销功能不能重复")
        for key, marks in (("功能", s.functions), ("说话人", s.voices)):
            last = s.start
            for mark in marks:
                if not last <= mark.start < mark.end <= s.end:
                    fail(f"{key}区间 [{mark.start}, {mark.end}) 越界、重叠或未按时间排序")
                last = mark.end
        prev = s.end
        if tail := s.non_content_after:
            check_black(tail)
            if index != len(segments) or tail.start != prev or tail.end != context.bounds[-1]:
                fail("片尾非内容标记须从末段结束处连续覆盖至片尾")
            prev = tail.end
    if prev != context.bounds[-1]:
        raise HTTPException(422, f"第 {prev} 帧之后遗漏，须覆盖至第 {context.bounds[-1]} 帧")
