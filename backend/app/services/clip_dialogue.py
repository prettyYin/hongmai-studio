"""Server-owned cue references, personal overrides and source-clock placement."""
from __future__ import annotations

import re
import unicodedata

from fastapi import HTTPException
from sqlalchemy import select, update

from app.models import ClipJob
from app.models.clip_studio import ClipSpeechDraft
from app.services import clip_remix as remix
from app.services.clip_candidates import View


def spoken(line):
    return line.get("origin") != "screen" and line.get("is_speech") is not False


def words(line):
    return line["text"] if line.get("edit") is None else line["edit"]


def reading(text):
    # Preserve decimal points and meaningful units. Formatting never earns another slot.
    text = unicodedata.normalize("NFKC", text).lower()
    return re.sub(r"(?<!\d)\.|\.(?!\d)|[\s,，。!?:、;…“”‘’\"'()【】~]+", "", text)


def intersects(line, start, end):
    a, b = line["start_ms"], line["end_ms"]
    return b > a and end > start and min(b, end)-max(a, start) >= min(160, (b-a)/5, (end-start)/5)


def walk(entries):
    for e in entries:
        yield e
        yield from walk(e.children)


def cue_token(cue):
    return remix.digest([cue[k] for k in ("source", "job", "revision", "index", "start_ms", "end_ms", "original", "place")])


def draft_key(user, source, parent):
    return user.id, source.id, parent or 0


def persist(db, key, version, edits):
    if not version:
        db.add(ClipSpeechDraft(user_id=key[0], source_id=key[1], parent=key[2], version=1, edits=edits))
    else:
        result = db.execute(update(ClipSpeechDraft).filter_by(
            user_id=key[0], source_id=key[1], parent=key[2], version=version
        ).values(version=version+1, edits=edits))
        if not result.rowcount:
            raise HTTPException(409, "其他窗口已更新草稿，请对比后再保存")


def boundaries(movie):
    return [movie.times[i] for i in [0, *movie.revision.cuts, len(movie.times)-1]]


# Only change constraints that the rewritten words actually changed. A general
# sales pitch must not acquire a requirement just because the picture shows it.
TERMS = {
    "眼下": r"眼下|黑眼圈|泪沟|眼袋", "鼻翼": r"鼻翼|鼻子两侧", "下巴": r"下巴", "额头": r"额头",
    "脸颊": r"脸颊", "刷头": r"刷头|小刷子", "手指": r"手指|指腹|用手", "粉扑": r"粉扑",
    "三文鱼色": r"三文鱼色", "橘色": r"橘色|橘黄", "黄色": r"黄色|橘黄", "防蹭": r"防蹭|蹭不掉",
    "防水": r"防水|遇水|沾水|泼水", "防汗": r"防汗|出汗", "按压": r"按压", "做表情": r"做表情",
    "上料": r"点涂|上料", "开盖": r"开盖|打开盖", "旋转": r"旋转", "出料": r"出料",
}
FAMILIES = ({"鼻翼", "眼下", "下巴", "脸颊", "额头"}, {"手指", "粉扑", "刷头"}, {"防水", "防蹭", "防汗"})


def terms(text):
    excluded, required = set(), set()
    for name, pattern in TERMS.items():
        for match in re.finditer(pattern, text):
            before = text[max(0, match.start()-4):match.start()]
            (excluded if re.search(r"(别用?|不要用?|不用?|无需用?|不需要|不是|避免)$", before) else required).add(name)
    return required, excluded


def retarget(dialogue, target):
    if not dialogue:
        return None
    times = dialogue.inputs.main.times
    changes = dialogue.on(times[target.start_frame], times[target.end_frame])
    needed, removed, forbidden = set(), set(), set()
    for key, edit in changes:
        if not intersects(edit, times[target.start_frame], times[target.end_frame]):
            continue
        old, denied = terms(edit["original"])
        new, avoid = terms(edit["text"])
        needed.update(new-old)
        removed.update(old-new)
        forbidden.update(avoid-denied)
        if re.search(r"痘印|法令纹|毛孔|斑点|浮粉|遮痘", edit["text"]) and not new:
            dialogue.checks[key] = "缺少对应特征标注，请检查画面"
    if not needed and not removed and not forbidden:
        return None
    current = View(target)
    requires = (current.field("requires")-removed-forbidden) | needed
    uses = current.field("uses")
    for family in FAMILIES:
        if family & needed:
            requires -= family-needed
    if needed:
        for v in dialogue.inputs.assets.values():
            if needed.issubset(View(v).field("features")):
                uses.update(View(v).field("uses"))
    if removed & FAMILIES[0] and not needed & FAMILIES[0]:
        uses.update(["面部遮瑕", "眼下完整遮瑕", "遮瑕演示"])
    if target.profile:
        target.profile = dict(target.profile, requires=sorted(requires), uses=sorted(uses))
    return [(k, e) for k, e in changes if intersects(e, times[target.start_frame], times[target.end_frame])], needed, forbidden


def picture_check(dialogue, rules, features, locked):
    if not rules:
        return True
    changes, needed, forbidden = rules
    if needed <= features and not features & forbidden:
        return True
    certain = bool(features & forbidden or any(features & g and (needed-features) & g for g in FAMILIES)
                   or features and (needed-features) & {"上料", "防水", "防蹭", "防汗", "刷头", "手指", "开盖"})
    for key, edit in changes:
        if certain and locked:
            dialogue.errors[key] = "固定画面与改稿冲突，请修改口播或解除固定"
        elif not certain:
            dialogue.checks[key] = "画面缺少对应标注，请核对新口播"
    return not certain


class Dialogue:
    """One placement may have many shots. A cue occurs just once per placement."""

    def __init__(self, inputs, user, parent, locks, *, custom_replacements=None):
        self.inputs = inputs
        self.key = draft_key(user, inputs.main.source, parent.id if parent else None)
        saved = inputs.db.get(ClipSpeechDraft, self.key)
        self.version = saved.version if saved else 0
        self.base = (parent.result.get("dialogue") or {}) if parent else {}
        self.edits = dict(saved.edits if saved else self.base)
        self.cues, self.errors, self.checks, self.bounds = {}, {}, {}, {}
        self.add(inputs.main, "main", 0, len(inputs.main.times)-1)
        # Only the user's pinned whole or the selected parent can contribute another voice.
        refs = {}
        if parent:
            for r in parent.result["plan"]["positions"]:
                v = r["replacement"]
                if v and v.get("whole") and not v.get("custom_id"):
                    refs[r["start_frame"]] = v["asset_id"]
        for pin in locks:
            for r in pin["rows"]:
                asset = inputs.assets.get(r["asset"])
                if asset and asset.kind in remix.clip_library.WHOLE_NAMES:
                    refs[r["start"]] = asset.id
        self.refs = refs
        for at, aid in refs.items():
            asset = inputs.assets.get(aid)
            if asset:
                self.add(inputs.donor(View(asset)), f"{at}/{aid}", asset.start_frame, asset.end_frame)
        # Suppress main cues covered by custom replacements using donor audio (without deleting draft).
        donor_ms_spans = []
        for cr in (custom_replacements or []):
            if not getattr(cr, "is_active", False) or getattr(cr, "deleted_at", None) is not None:
                continue
            if getattr(cr, "audio_mode", None) != "donor":
                continue
            try:
                ca, cb = map(int, cr.slot_key.split("-"))
                if 0 <= ca < cb < len(inputs.main.times):
                    donor_ms_spans.append((inputs.main.times[ca], inputs.main.times[cb]))
            except (ValueError, IndexError):
                continue
        suppressed_keys = set()
        if donor_ms_spans:
            for key, cue in self.cues.items():
                if cue["place"] != "main":
                    continue
                if any(intersects(cue, da, db) for da, db in donor_ms_spans):
                    cue["blocked"] = "已改用替换素材原声，原片口播稿不生效"
                    suppressed_keys.add(key)
        for key in suppressed_keys:
            self.edits.pop(key, None)
        # A cue that straddles an inserted voice must be reviewed before editing.
        # Fully hidden original cues are handled separately by decorate().
        edges = [inputs.main.times[f] for r in inputs.main.ranges if r.start_frame in refs
                 for f in (r.start_frame, r.end_frame)]
        for cue in self.cues.values():
            if cue["place"] == "main" and any(cue["start_ms"]+1 < t < cue["end_ms"]-1 for t in edges):
                cue["blocked"] = "这句口播跨越了不同的音频片段，请先核对"
        for key, edit in self.edits.items():
            cue = self.cues.get(key)
            if not cue or any(cue[field] != edit[field] for field in
                              ("source", "job", "start_ms", "end_ms", "original")):
                self.errors[key] = "原口播内容或声音已变化，请确认是否保留本次修改"
            elif cue["blocked"]:
                self.errors[key] = cue["blocked"]
            else:
                cue["text"] = edit["text"]
                cue["reference"] = edit.get("reference")
                if edit["place"] != "main" and terms(edit["text"]) != terms(edit["original"]):
                    self.checks[key] = "完整换入段含新卖点，请核对实际画面"
        self.signature = remix.digest(sorted((k, reading(v["text"])) for k, v in self.edits.items())) if self.edits else ""

    def add(self, movie, place, start, end):
        sid = movie.source.id
        job = self.inputs.db.scalar(select(ClipJob).filter_by(source_id=sid, kind="script")
                                    .order_by(ClipJob.id.desc()).limit(1))
        provisional = place == "main" and getattr(movie, "provisional", False)
        v1_asr = (not job or job.status != "ready") and bool(movie.lines)
        if not v1_asr and (not job or (job.status != "ready" and not provisional)):
            return
        limits = self.bounds[place] = (movie.times[start], movie.times[end])
        cuts = boundaries(movie)
        lips = [] if v1_asr else [
            (movie.times[e.start], movie.times[e.end]) for e in walk(remix.timeline(movie))
            if (e.data.get("profile") or {}).get("speech") and not e.children
        ]
        cue_job_id = 0 if v1_asr else job.id
        cue_revision = movie.revision.version if v1_asr else job.result.get("revision", 0)
        for index, line in enumerate(movie.lines):
            if not spoken(line) or not intersects(line, *limits):
                continue
            a, b = line["start_ms"], line["end_ms"]
            key = f"{place}:{index}"
            reason = ""
            if a < limits[0]-1 or b > limits[1]+1:
                reason = "这句口播跨越了不同的音频片段，请先核对"
            if any(intersects(line, x, y) for x, y in lips):
                reason = "出镜讲话口型受保护"
            if not v1_asr and not job.result.get("separated", True):
                reason = "人声与背景音尚未分离，暂时无法修改口播"
            if not v1_asr and provisional:
                reason = "口播精校中"
            cue = dict(key=key, source=sid, place=place, job=cue_job_id, revision=cue_revision,
                       index=index, start_ms=a, end_ms=b, original=words(line), text=words(line),
                       initial=self.base.get(key, {}).get("text", words(line)), reference=None,
                       blocked=reason, shot=remix.speech_owner(line, cuts), name=movie.source.original_name)
            cue["token"] = cue_token(cue)
            self.cues[key] = cue

    def change(self, data):
        if data.version != self.version:
            raise HTTPException(409, "草稿已在其他窗口修改，请对比后保存")
        if data.reset:
            return {} if data.reset == "original" else self.base
        edits = self.edits.copy()
        for change in data.changes:
            key = change.key
            if change.text is None:
                edits.pop(key, None)
                continue
            cue = self.cues.get(key)
            if not cue or change.token != cue["token"]:
                raise HTTPException(409, "原口播内容或声音已变化，请重新核对")
            if cue["blocked"]:
                raise HTTPException(409, cue["blocked"])
            text = change.text.strip()
            if not reading(text):
                raise HTTPException(422, "口播不能留空")
            if reading(text) == reading(cue["original"]):
                edits.pop(key, None)
                continue
            if change.reference is not None:
                ref = self.cues.get(f"{cue['place']}:{change.reference}")
                if not ref:
                    raise HTTPException(422, "参考声源不在当前片段")
            edits[key] = {k: cue[k] for k in ("source", "place", "index", "job", "revision", "original",
                                                "start_ms", "end_ms", "shot")}
            edits[key].update(text=text, reference=change.reference)
        return edits

    def on(self, start, end, place="main"):
        return [(k, e) for k, e in self.edits.items() if e["place"] == place
                and e["start_ms"] < end and e["end_ms"] > start]

    def decorate(self, tree):
        seen = set()
        cuts = boundaries(self.inputs.main)
        owners = {}
        for key, cue in self.cues.items():
            if cue["place"] == "main":
                i = cue["shot"]
                # A replacement can subdivide the physical shot on the main clock.
                owners[key] = (max(cuts[i-1], cue["start_ms"]) + min(cuts[i], cue["end_ms"])) / 2

        def visit(n):
            if n.get("whole_asset"):
                place = f"{n['key'].split('-')[0]}/{n['whole_asset']}"
                if place not in self.bounds:
                    return []
                keys = [key for key, cue in self.cues.items() if cue["place"] == place]
                # A donor's cue times belong to its full source. Seek via the
                # original timeline, leaving the voice and audition times intact.
                lo, hi = self.bounds[place]
                scale = (n["end_ms"] - n["start_ms"]) / (hi - lo)
                for key in keys:
                    cue = self.cues[key]
                    cue["seek_ms"] = n["start_ms"] + max(0, cue["start_ms"] - lo) * scale
            elif n["children"]:
                keys = list(dict.fromkeys(k for child in n["children"] for k in visit(child)))
            else:
                keys = [k for k, time in owners.items() if n["start_ms"] <= time < n["end_ms"]]
            n["lines"] = keys
            if keys or owners:
                n["speech"] = "，".join(self.cues[k]["text"] for k in keys)
            seen.update(keys)
            return keys
        for node in tree:
            visit(node)
        for key in self.edits.keys() - seen:
            self.errors.setdefault(key, "当前选材已改变口播来源，请核对固定画面或恢复该句")
        return dict(version=self.version, has_initial=bool(self.base), cues={k: c for k, c in self.cues.items() if k in seen},
                    edits=self.edits, errors=self.errors, checks=self.checks)

    def apply(self, plan):
        # Keep the frozen media identity tied to the shared transcript. Only the
        # snapshot's display strings and the separate speech records change.
        cuts = boundaries(self.inputs.main)
        for row in plan.positions:
            v = row.replacement
            if v and v.whole:
                place = f"{row.start_frame}/{v.asset_id}"
                if any(e["place"] == place for e in self.edits.values()):
                    v.speech = " ".join(c["text"] for c in self.cues.values() if c["place"] == place)
            elif self.on(row.start_ms, row.end_ms):
                row.speech = " ".join(c["text"] for c in self.cues.values() if c["place"] == "main"
                                      and row.start_ms <= cuts[c["shot"]-1] < row.end_ms)

    def check(self, plan):
        if self.errors:
            raise HTTPException(409, next(iter(self.errors.values())))
        wholes = {f"{r.start_frame}/{r.replacement.asset_id}": r for r in plan.positions
                  if r.replacement and (r.replacement.whole or r.replacement.custom_audio_mode == "donor")}
        for e in self.edits.values():
            if e["place"] == "main":
                if any(e["start_ms"] < r.end_ms and e["end_ms"] > r.start_ms for r in wholes.values()):
                    raise HTTPException(409, "整段替换覆盖了改稿，请核对固定画面")
            elif e["place"] not in wholes:
                raise HTTPException(409, "当前方案已更换这句口播的原始声音，请重新核对")
