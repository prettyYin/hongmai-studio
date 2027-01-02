"""Scope every read to the original product. Never accept client-supplied media paths."""
from datetime import datetime
from pathlib import Path
from tempfile import NamedTemporaryFile, TemporaryDirectory
from uuid import uuid4
from typing import Literal
from zipfile import ZipFile
import shutil

from fastapi import APIRouter, File, Form, HTTPException, Query, UploadFile
from fastapi.responses import FileResponse, Response, StreamingResponse
from pydantic import BaseModel, ConfigDict, Field, StrictInt
from sqlalchemy import select, update
from sqlalchemy.exc import IntegrityError
from starlette.background import BackgroundTask

from app.api.v1.clip_lab import DB, Exporter, PRIVATE_MEDIA, Reader, _one, _sources
from app.api.v1.clip_remix import _checked, _file, _job, _require_script
from app.config import settings
from app.core.rbac import is_admin_or_super, user_has_permissions
from app.services import clip_custom_replace, clip_dialogue, clip_download, clip_dub
from app.models.clip_studio import ClipSpeechDraft
from app.models import ClipJob, ClipSource, utcnow_naive
from app.models.clip_studio import ClipLocks, ClipOutput
from app.schemas.clip_remix import RemixPlan
from app.services import clip_engine, clip_library, clip_media_cleanup, clip_outputs as outputs, clip_remix as remix
from app.services.clip_candidates import View
from app.services.clip_combinations import recipe
from app.services.clip_feedback import display_error
from app.services.clip_lab_storage import media_path
from app.services.clip_studio import REVIEW, Studio, donor_children, shot_tree, snapshot, with_opening

router = APIRouter(prefix="/clip-lab/studio", tags=["智能裂变"])


class Request(BaseModel):
    model_config = ConfigDict(extra="forbid")
    parent: int | None = None
    trial: bool = False
    target: StrictInt | None = None
    selection: dict[str, tuple[int, int | None]] | None = None
    toggle: int | str | None = None
    editor: bool = False
    reuse: Literal["parent", "original"] | None = None
    prefer: dict[str, tuple[int, int | None]] | None = None


class Batch(Request):
    version: StrictInt
    confirm_pins: bool = False
    confirm_speech: bool = False
    draft_version: StrictInt | None = None
    token: str
    count: StrictInt = Field(gt=0)
    # The endpoints of a wider range are always explicit and independently verified.
    interval: tuple[StrictInt, StrictInt] | None = None


class Change(BaseModel):
    model_config = ConfigDict(extra="forbid")
    key: str = Field(max_length=90)
    token: str = Field(max_length=64)
    text: str | None = Field(max_length=500)
    reference: StrictInt | None = None


class Draft(BaseModel):
    model_config = ConfigDict(extra="forbid")
    parent: StrictInt | None = None
    version: StrictInt = Field(ge=0)
    reset: Literal["initial", "original"] | None = None
    changes: list[Change] = Field(default_factory=list, max_length=2000)


class Listen(BaseModel):
    model_config = ConfigDict(extra="forbid")
    parent: StrictInt | None = None
    version: StrictInt
    key: str
    token: str
    mode: Literal["original", "voice", "context"]


class Pin(BaseModel):
    model_config = ConfigDict(extra="forbid")
    version: StrictInt
    key: str | None = None
    remove: bool = False
    job: int | None = None
    confirm: bool = False


class Items(BaseModel):
    ids: list[StrictInt] = Field(min_length=1)


class CustomReplaceSave(BaseModel):
    model_config = ConfigDict(extra="forbid")
    audio_mode: Literal["original", "donor"]
    has_subtitles: bool = False
    trim_start_ms: StrictInt = Field(default=0, ge=0)
    trim_end_ms: StrictInt | None = Field(default=None, gt=0)
    override_children: bool = False
    apply_staged: bool = True


def _commit(db):
    try:
        db.commit()
    except IntegrityError:
        db.rollback()
        raise HTTPException(409, "固定镜头或可生成数量已变化，请刷新后重试") from None


def _locks(db, user, source_id):
    return db.get(ClipLocks, (user.id, source_id))


def _editor_script(inputs, parent):
    if parent:
        return
    if not inputs.main.lines:
        job = inputs.db.scalar(select(ClipJob).filter_by(source_id=inputs.main.source.id, kind="script")
                               .order_by(ClipJob.id.desc()).limit(1))
        if job and job.status == "processing" and (job.result or {}).get("provisional"):
            inputs.main.lines = job.result["lines"]
            inputs.main.provisional = True


def _current(db, user, source, data, *, result=None):
    if data.trial and not settings.CLIP_LAB_DEV:
        raise HTTPException(403, "开发对照已关闭")
    locks = _locks(db, user, source.id)
    parent = None
    prior_rows = list(db.execute(
        select(ClipOutput.user_id, ClipOutput.details).where(
            ClipOutput.source_id == source.id,
            ClipOutput.deleted_at.is_(None),
            ClipOutput.reservation.is_not(None),
        )
    ).all())
    prior = [d for _, d in prior_rows]
    if data.parent:
        parent = _job(db, user, data.parent)
        out = db.get(ClipOutput, parent.id)
        if not out or parent.status != "ready" or parent.source_id != source.id:
            raise HTTPException(409, "上版成片不可用")
        # A visible parent can belong to a colleague. Only the current user's
        # reservations above occupy generation slots for this original.
        with _checked():
            remix.validate(db, parent, for_iteration=True)
    if data.reuse and (not data.editor or data.reuse == "parent" and not parent):
        raise HTTPException(422, "请在编辑页选择需要沿用的版本")
    if data.editor and not user_has_permissions(user, ("clip_lab:export",)):
        raise HTTPException(403, "无权编辑个人口播稿")
    with _checked():
        try:
            inputs = remix.Inputs(db, source)
            if not (result or data.trial):
                _editor_script(inputs, parent)
            pins = locks.items if locks else []
            custom_rows = (
                []
                if result
                else clip_custom_replace.list_active_custom_replacements(db, user.id, source.id)
            )
            dialogue = (
                clip_dialogue.Dialogue(inputs, user, parent, pins, custom_replacements=custom_rows)
                if data.editor
                else None
            )
            if dialogue:
                # Normal matching excludes every used visual. Explicit reuse checks the
                # exact script as well. Never relax deduplication for unrelated pictures.
                prior = [d for d in prior if d.get("speech", "") == dialogue.signature or
                         (d["pictures"] and data.reuse != "parent")]
            hist_footage = [d["footage_ms"] for d in prior if d.get("footage_ms")]
            studio = Studio(
                inputs,
                pins,
                [d["pictures"] for d in prior],
                data.trial,
                parent,
                opening_unlocked=bool(locks and locks.opening_unlocked),
                dialogue=dialogue,
                history_footage=hist_footage,
                max_inter_overlap=None if data.reuse else 0.40,
                custom_replacements=custom_rows,
            )
            studio.parent = parent
            if data.reuse:
                fixed = recipe(studio.space.fixed)
                requested = studio.base if data.reuse == "parent" else fixed
                picks = studio.space.resolve(requested)
                if not picks or any(p.blocked for p in picks):
                    raise HTTPException(409, "该画面与改稿或当前固定不兼容，请核对后重试")
                studio.explicit = picks
                studio.space.capacity = {} if studio.space.taken(picks) or not dialogue.edits else {
                    sum(p.repeat for p in picks): 1}
        except ValueError as exc:
            if str(exc) == REVIEW:
                raise HTTPException(409, REVIEW) from None
            raise
    return studio, locks.version if locks else 0


def _first_non_conflicting(space, levels, preferred=None, *, max_probes_per_level: int = 64):
    fallback = None
    for lvl in levels:
        gen = space.generate(lvl, preferred)
        for _ in range(max_probes_per_level):
            picks = next(gen, None)
            if picks is None:
                break
            if fallback is None:
                fallback = picks
            if not space.conflicts_history(picks):
                return picks
    return fallback


def _select(studio, data):
    space = studio.space
    if data.reuse:
        return studio.explicit
    if data.prefer is not None and data.selection is None:
        preferred = {k: list(v) for k, v in data.prefer.items()}
        picks = space.resolve(preferred)
        if picks and not space.conflicts_history(picks) and (any(p.row.replacement for p in picks)
                                                or studio.dialogue and studio.dialogue.edits):
            return picks
        if space.capacity:
            lvl_order = sorted(space.capacity, key=lambda x: abs(x - (data.target or 0)))
            chosen = _first_non_conflicting(space, lvl_order, preferred)
            if chosen is not None:
                return chosen
    if data.selection is not None:
        wanted = {k: list(v) for k, v in data.selection.items()}
        if data.toggle is not None:
            group = next((g for g in studio.groups if g[0].at == str(data.toggle)), [])
            if len(group) < 2:
                raise HTTPException(409, "此位置已固定或没有可用候选")
            key = str(data.toggle)
            if key in wanted:
                del wanted[key]
            else:
                for p in group[:-1]:
                    choice = space.resolve({**wanted, **recipe([p])})
                    if choice:
                        return choice
                raise HTTPException(409, "同源已达上限，请调整其他位置")
        picks = space.resolve(wanted)
        if not picks:
            raise HTTPException(409, remix.STALE)
        return picks
    if data.target is None and space.capacity:
        ordered = sorted(space.capacity)
        if data.parent:
            base = {**studio.base, **recipe(space.fixed)}
            for p in space.fixed:
                if not p.row.replacement:
                    base.pop(p.at, None)
            if selected := space.resolve(base):
                t = sum(p.repeat for p in selected)
                ordered = sorted(space.capacity, key=lambda u: abs(u - t))
        chosen = _first_non_conflicting(space, ordered, studio.base)
        if chosen is not None:
            return chosen
    elif data.target is not None:
        if data.target in space.capacity or any(x <= data.target for x in space.capacity):
            allowed = sorted((x for x in space.capacity if x <= data.target), key=lambda x: abs(x - data.target))
            chosen = _first_non_conflicting(space, allowed, studio.base)
            if chosen is not None:
                return chosen
        raise HTTPException(409, "这一档已没有可用组合，请刷新后重选")
    return [group[-1] for group in studio.groups]


def _pins(items):
    return [dict(key=i["key"], name=i["name"], job=i["job"]) for i in items]


def _lock_state(db, user, source, items, version, unlocked, main=None, entries=None):
    if not unlocked:
        custom_rows = clip_custom_replace.list_active_custom_replacements(db, user.id, source.id)
        has_opening_custom = any(
            clip_custom_replace.parse_slot_key(cr.slot_key)[0] == 0 for cr in custom_rows
        )
        if not has_opening_custom:
            with _checked():
                main = main or remix.movie(db, source)
                items = with_opening(main, items, entries)
    return dict(version=version, pins=_pins(items), development=settings.CLIP_LAB_DEV)


@router.get("/{source_id}/locks")
def locks(source_id: int, user: Reader, db: DB):
    source = _one(db, user, source_id, ready=True)[0]
    row = _locks(db, user, source_id)
    return _lock_state(db, user, source, row.items if row else [], row.version if row else 0,
                       bool(row and row.opening_unlocked))


@router.post("/{source_id}/locks")
def pin(source_id: int, data: Pin, user: Reader, db: DB):
    source = _one(db, user, source_id, ready=True)[0]
    old = _locks(db, user, source_id)
    if (old.version if old else 0) != data.version:
        raise HTTPException(409, "固定状态已改变，请刷新后重试")
    items = [i for i in (old.items if old else []) if i["key"] != data.key]
    unlocked = bool(old and old.opening_unlocked)
    main = entries = None
    if data.remove and (not data.key or data.key.startswith("0-") and "/" not in data.key):
        unlocked = True
    if not data.key:
        if not data.remove or not data.confirm:
            raise HTTPException(409, "请确认全部解绑")
        items = []
    elif not data.remove:
        with _checked():
            root, _, sub = data.key.partition("/")
            job = _job(db, user, data.job) if data.job else None
            template = None
            if job:
                if job.status != "ready" or job.source_id != source_id:
                    raise HTTPException(409, "无法固定该版本")
                inputs, plan = remix.validate(db, job)
                main = inputs.main
                if sub and not any(c["key"] == data.key for row in plan.positions
                                   for c in donor_children(inputs, row)):
                    raise ValueError(REVIEW)
            elif sub:
                template = next((t for t in items if t["key"].startswith(root + "/")), None)
                if not template or not template["rows"]:
                    raise ValueError(REVIEW)
                saved = template["rows"][0]
                inputs = remix.Inputs(db, source, {saved["asset"]})
                main = inputs.main
                view = View(inputs.assets[saved["asset"]], saved["segment"])
                donor = inputs.donor(view)
                cuts = [view.start, *(c for c in donor.revision.cuts if view.start < c < view.end), view.end]
                if not any(sub == f"{a}-{b}" for a, b in zip(cuts, cuts[1:])):
                    raise ValueError(REVIEW)
            else:
                main = remix.movie(db, source)
            entries, nodes, _ = shot_tree(main)
            entry = nodes[root]
            if clip_custom_replace.has_overlapping_active(db, user.id, source_id, entry.start, entry.end):
                raise HTTPException(409, "该槽位已由自定义替换锁定，请先移除自定义替换")
            item = dict(template, key=data.key) if template else snapshot(main, entry, job, sub)
            if not data.confirm and old and any(
                    t["frames"][0] < entry.end and t["frames"][-1] > entry.start
                    and t["job"] != item["job"] for t in old.items):
                raise HTTPException(409, "此位置已固定其他版本，请确认覆盖")
            items.append(item)
    if old:
        saved = db.execute(update(ClipLocks).filter_by(user_id=user.id, source_id=source_id,
                           version=data.version).values(items=items, version=data.version+1, opening_unlocked=unlocked))
        if not saved.rowcount:
            raise HTTPException(409, "固定状态已改变，请刷新后重试")
    else:
        db.add(ClipLocks(user_id=user.id, source_id=source_id, items=items, version=1, opening_unlocked=unlocked))
    state = _lock_state(db, user, source, items, data.version + 1, unlocked, main, entries)
    _commit(db)
    return state


def _book(db, user, source_id, parent_id):
    source = _one(db, user, source_id, ready=True)[0]
    parent = _job(db, user, parent_id) if parent_id else None
    if parent and (parent.source_id != source.id or parent.status != "ready" or not db.get(ClipOutput, parent.id)):
        raise HTTPException(409, "上版成片不可用")
    locks = _locks(db, user, source.id)
    custom_rows = clip_custom_replace.list_active_custom_replacements(db, user.id, source.id)
    with _checked():
        inputs = remix.Inputs(db, source)
        _editor_script(inputs, parent)
        return clip_dialogue.Dialogue(inputs, user, parent, locks.items if locks else [], custom_replacements=custom_rows)


@router.patch("/{source_id}/speech")
def save_speech(source_id: int, data: Draft, user: Exporter, db: DB):
    book = _book(db, user, source_id, data.parent)
    changes = book.change(data)
    clip_dialogue.persist(db, book.key, data.version, changes)
    try:
        db.commit()
    except IntegrityError:
        db.rollback()
        raise HTTPException(409, "其他窗口已更新草稿，请对比后保存") from None
    return dict(version=data.version+1)


@router.post("/{source_id}/speech/listen")
def listen(source_id: int, data: Listen, user: Exporter, db: DB):
    book = _book(db, user, source_id, data.parent)
    cue = book.cues.get(data.key)
    if book.version != data.version or not cue or cue["token"] != data.token:
        raise HTTPException(409, "口播已变化，请刷新后重试")
    if data.mode != "original" and (data.key not in book.edits or data.key in book.errors):
        raise HTTPException(409, "请先保存并核对该句改稿")
    movie = book.inputs.movies[cue["source"]]
    try:
        audio = clip_dub.audition(movie, cue if data.mode == "original" else book.edits[data.key],
                                  data.mode, book.edits.values(), bounds=book.bounds[cue["place"]])
    except (ValueError, remix.clip_engine.ClipEngineError) as exc:
        raise HTTPException(409, str(exc)) from None
    except (OSError, ImportError, RuntimeError):
        raise HTTPException(409, "配音暂时不可用，请稍后重试或联系管理员") from None
    return Response(audio, media_type="audio/wav", headers=PRIVATE_MEDIA)


@router.post("/{source_id}/plan")
def plan_source(source_id: int, data: Request, user: Reader, db: DB, result: int | None = None):
    source = _one(db, user, source_id, ready=True)[0]
    studio, version = _current(db, user, source, data, result=result)
    selected = _select(studio, data)
    with _checked():
        plan = studio.plan(selected)[0]
        view = None
        if result:
            job = _job(db, user, result)
            if job.source_id != source_id or job.status != "ready":
                raise HTTPException(404, "成片不可用")
            view = RemixPlan.model_validate(job.result["plan"])
            if lines := (job.result.get("speech_scripts") or {}).get(str(source_id)):
                edits = job.result.get("dialogue", {})
                studio.main.lines = [
                    dict(line, edit=edits[f"main:{i}"]["text"]) if f"main:{i}" in edits else line
                    for i, line in enumerate(lines)
                ]
        parent = RemixPlan.model_validate(studio.parent.result["plan"]) if studio.parent and data.editor else None
        tree = studio.tree(view, parent)
        speech = studio.dialogue.decorate(tree) if studio.dialogue and not view else None
    repeat = sum(p.repeat for p in selected)
    cap = (
        list(studio.space.capacity.items())
        if data.reuse
        else studio.space.effective_capacities(first=selected, target=repeat)
    )
    taken = studio.space.taken(selected) if data.reuse else studio.space.conflicts_history(selected)
    pending = False
    if not result and not data.parent and not data.trial:
        pending = db.scalar(select(ClipJob.status).filter_by(source_id=source.id, kind="recommend")
                            .order_by(ClipJob.id.desc()).limit(1)) in ("queued", "processing")
    custom_list = []
    if not result:
        for slot_key, cr in studio.custom_replacements.items():
            node = studio.nodes.get(slot_key)
            slot_ms = float(studio.main.times[node.end] - studio.main.times[node.start]) if node else None
            custom_list.append(clip_custom_replace.serialize_custom_replacement(cr, slot_ms))
    return dict(plan=plan, reuse=data.reuse, speech=speech, version=version, pins=_pins(studio.locks.values()), tree=tree,
                custom_replacements=custom_list,
                provisional=getattr(studio.main, "provisional", False), groups_pending=pending,
                conflict=studio.conflict,
                capacity=cap, repeat=repeat, total=studio.total, scale=studio.scale, limits=studio.limits(),
                estimate=outputs.estimate(source, plan), available=outputs.available(db),
                taken=taken, excess=studio.space.excess,
                pinned=[p.row.start_frame for p in selected if p.pinned and not p.slot],
                choices=[g[0].row.start_frame for g in studio.groups if len(g) > 1 and not g[0].slot],
                siblings=[g[0].slot for g in studio.groups if len(g) > 1 and g[0].slot])


@router.post("/{source_id}/batches")
def submit(source_id: int, data: Batch, user: Exporter, db: DB):
    source, _, _, brand, _, product = _one(db, user, source_id, ready=True)[:6]
    if source.removed_at and not data.parent:
        raise HTTPException(409, "原片已从原片库删除")
    _require_script(db, source)
    studio, version = _current(db, user, source, data)
    if studio.conflict and not data.confirm_pins:
        raise HTTPException(409, "当前固定与上版画面冲突，请确认后生成")
    first = _select(studio, data)
    space = studio.space
    with _checked():
        plan = studio.plan(first)[0]
    book = studio.dialogue
    if book:
        book.decorate(studio.tree(parent=RemixPlan.model_validate(studio.parent.result["plan"])
                                  if studio.parent else None))
        if book.version != data.draft_version:
            raise HTTPException(409, "草稿已变化，请重新核对")
        if book.checks and not data.confirm_speech:
            raise HTTPException(409, "请先确认改稿与画面是否相符")
        book.check(plan)
    is_taken = space.taken(first) if data.reuse else space.conflicts_history(first)
    if (not plan.replaced and not (book and book.edits)) or version != data.version or plan.token != data.token or is_taken:
        raise HTTPException(409, "方案或固定状态已改变，或与历史已生成成片重合超过 40%，请重新匹配")
    target = sum(p.repeat for p in first)
    low, high = data.interval or (min(space.capacity), target)
    if not low <= target <= high or not any(low <= x <= high for x in space.capacity):
        raise HTTPException(409, "当前重复度上限暂无可生成的成片，请重新选择")
    levels = sorted((x for x in space.capacity if low <= x <= high), key=lambda x: abs(x - target))
    room = outputs.available(db) // outputs.estimate(source, plan)
    if room < data.count:
        raise HTTPException(409, f"可用磁盘空间最多支持 {room} 条，请减少数量或清理空间")
    selected = list(space.batch(first, levels, data.count))
    if len(selected) != data.count:
        raise HTTPException(
            409,
            f"当前重复度上限最多可生成 {len(selected)} 条不雷同成片（成片间可替换画面重合 ≤ 40%），请减少数量或调高重复度上限",
        )
    if book and book.edits:
        if data.trial:
            raise HTTPException(409, "改稿仅支持正式方案")
        studio.recordings = {}
        for key, edit in book.edits.items():
            try:
                movie = studio.inputs.movies[edit["source"]]
                stems = clip_dub.mix_stamp(movie)
                file, length = clip_dub.prepare(movie, edit)
                studio.recordings[key] = [file.name, remix.media.stamp(file), length, stems]
            except (ValueError, remix.clip_engine.ClipEngineError) as exc:
                raise HTTPException(409, f"第 {edit['shot']} 镜「{edit['text'][:24]}」{exc}") from None
            except (OSError, ImportError, RuntimeError):
                raise HTTPException(409, f"第 {edit['shot']} 镜配音暂时不可用，请稍后重试或联系管理员") from None
    batch = uuid4().hex
    submitted = datetime.now(outputs.BEIJING).replace(tzinfo=None)
    ids = []
    try:
        if book:
            filter_by = dict(user_id=user.id, source_id=source_id, parent=data.parent or 0)
            if book.version:
                saved = db.execute(update(ClipSpeechDraft).filter_by(**filter_by, version=book.version)
                                   .values(version=book.version))
                if not saved.rowcount:
                    raise HTTPException(409, "草稿已变化，请重新核对")
            elif db.scalar(select(ClipSpeechDraft.version).filter_by(**filter_by)) is not None:
                raise HTTPException(409, "草稿已变化，请重新核对")
        if version:
            # Serialize submission with simultaneous changes to this user's locks.
            locked = db.execute(update(ClipLocks).filter_by(user_id=user.id, source_id=source_id,
                                version=version).values(version=version))
            if not locked.rowcount:
                raise HTTPException(409, "固定状态已改变，请刷新后重试")
        for picks in selected:
            ids.append(outputs.add(db, user, studio, picks, batch, data.parent, submitted, brand, product))
        _commit(db)
    except IntegrityError:
        db.rollback()
        raise HTTPException(409, "相同画面的成片已提交，请重新匹配") from None
    return dict(batch=batch, ids=ids)


@router.get("/outputs")
def outputs_list(user: Reader, db: DB, mine: bool | None = None, batch: str | None = None,
                 brand_id: int | None = None, spu_id: int | None = None, source_id: int | None = None,
                 job_id: int | None = None, platform_code: str | None = None):
    admin = is_admin_or_super(user)
    scope = _sources(db, user, brand_id).with_only_columns(ClipSource.id, ClipSource.brand_id,
                                                           ClipSource.spu_id, ClipSource.platform_code).subquery()
    stmt = (select(ClipOutput, ClipJob.status, ClipJob.progress, ClipJob.error, scope.c.brand_id, scope.c.spu_id, scope.c.platform_code)
            .join(ClipJob, ClipJob.id == ClipOutput.job_id).join(scope, scope.c.id == ClipOutput.source_id)
            .where(ClipOutput.deleted_at.is_(None)).order_by(ClipOutput.job_id.desc()))
    if not settings.CLIP_LAB_DEV:
        stmt = stmt.where(ClipOutput.trial.is_(False))
    if mine is True or (mine is None and not admin):
        stmt = stmt.where(ClipOutput.user_id == user.id)
    if batch:
        stmt = stmt.where(ClipOutput.batch == batch)
    if source_id:
        stmt = stmt.where(ClipOutput.source_id == source_id)
    if spu_id:
        stmt = stmt.where(scope.c.spu_id == spu_id)
    if job_id:
        stmt = stmt.where(ClipOutput.job_id == job_id)
    if platform_code and platform_code.strip():
        stmt = stmt.where(scope.c.platform_code == platform_code.strip().lower())
    items = []
    free = shutil.disk_usage(settings.CLIP_MEDIA_ROOT).free
    rows = db.execute(stmt).all()
    parents = {out.parent_id for out, *_ in rows if out.parent_id}
    visible_parents = set(db.scalars(select(ClipOutput.job_id).where(
        ClipOutput.job_id.in_(parents), ClipOutput.deleted_at.is_(None),
        ClipOutput.trial.is_(False) if not settings.CLIP_LAB_DEV else True))) if parents else set()
    for out, status, progress, error, brand, product, p_code in rows:
        d = out.details
        items.append(dict(id=out.job_id, batch=out.batch, source=out.source_id, parent=out.parent_id,
                          trial=out.trial, name=d["name"], filename=out.filename, author=d["author"],
                          user_id=out.user_id, brand_id=brand, spu_id=product, brand=d["brand"], product=d["product"],
                          platform_code=p_code or "kuaishou",
                          time=out.submitted.isoformat(), repeat=d["repeat"]/d["total"],
                          seconds=d.get("seconds", d["total"]/d["scale"]), replaced=d["replaced"], status=status, progress=progress,
                          paused=status == "queued" and free < out.estimate, error=display_error(error),
                          parent_available=out.parent_id in visible_parents,
                          mine=out.user_id == user.id, manageable=admin or out.user_id == user.id))
    return dict(items=items, admin=admin)


def _owned(db, user, key):
    job = _job(db, user, key)
    out = db.get(ClipOutput, key)
    if not out or (not is_admin_or_super(user) and user.id != out.user_id):
        raise HTTPException(403, "无权管理该成片")
    return job, out


@router.get("/outputs/{key}/cover")
def cover(key: int, user: Reader, db: DB):
    video, _ = _file(db, user, key, "preview.mp4")
    dest = video.with_name("cover.jpg")
    db.commit()
    if not dest.exists():
        with TemporaryDirectory(dir=video.parent) as temp:
            jpg = Path(temp) / "cover.jpg"
            clip_engine._run([clip_engine._tool("ffmpeg"), "-v", "error", "-nostdin", "-i", str(video),
                              "-an", "-vf", "scale=360:360:force_original_aspect_ratio=decrease",
                              "-frames:v", "1", str(jpg)])
            if not dest.exists():
                jpg.replace(dest)
    return FileResponse(dest, media_type="image/jpeg", headers=PRIVATE_MEDIA)


@router.post("/outputs/{key}/cancel")
def cancel(key: int, user: Exporter, db: DB):
    job, out = _owned(db, user, key)
    if not db.execute(update(ClipJob).filter_by(id=job.id, status="queued").values(status="cancelled")).rowcount:
        raise HTTPException(409, "成片已开始生成，无法取消")
    out.reservation = None
    _commit(db)
    return dict(id=key)


@router.post("/outputs/{key}/retry")
def retry(key: int, user: Exporter, db: DB):
    job, out = _owned(db, user, key)
    with _checked():
        remix.validate(db, job)
    if not db.execute(update(ClipJob).filter_by(id=job.id, status="failed")
                      .values(status="queued", error=None, progress=0)).rowcount:
        raise HTTPException(409, "仅生成失败的成片可以重试")
    out.reservation = outputs.reserve(out.user_id, out.source_id, out.details["pictures"], out.details.get("speech", ""))
    _commit(db)
    return dict(id=key)


@router.post("/sources/{source_id}/custom-replace/upload")
def custom_replace_upload(
    source_id: int,
    user: Exporter,
    db: DB,
    file: UploadFile = File(...),
    slot_key: str = Form(...),
    level: Literal["framework", "group", "shot"] = Form(...),
):
    source = _one(db, user, source_id, ready=True)[0]
    return clip_custom_replace.upload_custom_media(db, user, source, file, slot_key, level)


@router.put("/sources/{source_id}/custom-replace/{slot_key}")
def custom_replace_save(
    source_id: int,
    slot_key: str,
    data: CustomReplaceSave,
    user: Exporter,
    db: DB,
):
    source = _one(db, user, source_id, ready=True)[0]
    return clip_custom_replace.save_custom_config(
        db,
        user,
        source,
        slot_key,
        audio_mode=data.audio_mode,
        has_subtitles=data.has_subtitles,
        trim_start_ms=data.trim_start_ms,
        trim_end_ms=data.trim_end_ms,
        override_children=data.override_children,
        apply_staged=data.apply_staged,
    )


@router.delete("/sources/{source_id}/custom-replace/{slot_key}")
def custom_replace_delete(
    source_id: int,
    slot_key: str,
    user: Exporter,
    db: DB,
    staged_only: bool = False,
):
    source = _one(db, user, source_id, ready=True)[0]
    return clip_custom_replace.delete_custom_replacement(db, user, source, slot_key, staged_only=staged_only)


@router.get("/sources/{source_id}/custom-replace/{slot_key}/media")
def custom_replace_media(
    source_id: int,
    slot_key: str,
    user: Reader,
    db: DB,
    kind: Literal["video", "cover"] = "video",
    staged: bool = False,
):
    source = _one(db, user, source_id, ready=True)[0]
    path, mime = clip_custom_replace.resolve_custom_media_path(
        db, user, source, slot_key, kind, staged=staged
    )
    return FileResponse(path, media_type=mime, headers=PRIVATE_MEDIA)


@router.post("/outputs/delete")
def delete(items: Items, user: Exporter, db: DB):
    targets: list[tuple[int, str | None]] = []
    custom_keys: list[str] = []
    for key in set(items.ids):
        job, out = _owned(db, user, key)
        if job.status not in ("ready", "failed", "cancelled"):
            raise HTTPException(409, "请先取消生成，或在生成完成后删除")
        folder: str | None = None
        if job.status == "ready" and isinstance(job.result, dict) and job.result.get("folder"):
            folder = job.result["folder"]
            for name in ("movie.mp4", "preview.mp4", "cover.jpg"):
                path = media_path(folder + "/" + name)
                if path.parent.parent != media_path(f"Remixes/{job.id}") or path.name != name:
                    raise HTTPException(409, "成片位置异常")
        for item in (out.details or {}).get("custom_replacements") or []:
            if isinstance(item, dict):
                for field in ("storage_key", "cover_key"):
                    val = item.get(field)
                    if isinstance(val, str) and val:
                        custom_keys.append(val)
        targets.append((job.id, folder))
        out.deleted_at, out.reservation = utcnow_naive(), None
    _commit(db)
    total_bytes_freed = 0
    for job_id, folder in targets:
        total_bytes_freed += clip_media_cleanup.purge_output_media(job_id, folder)["bytes_freed"]
    if custom_keys:
        total_bytes_freed += clip_media_cleanup.purge_custom_replacement_files(db, custom_keys)["bytes_freed"]
    return dict(deleted=len(set(items.ids)), bytes_freed=total_bytes_freed)


def _collect_zip_entries(db: DB, user: Exporter, ids: list[int]) -> list[tuple[str, Path, int]]:
    rows = []
    for key in dict.fromkeys(ids):
        path, _ = _file(db, user, key, "movie.mp4")
        out = db.get(ClipOutput, key)
        if not out:
            raise HTTPException(404, "找不到成片")
        rows.append((out, path))
    flat = len({(o.user_id, o.details["brand"], o.details["product"], o.submitted.date()) for o, _ in rows}) == 1
    raw_entries: list[tuple[str, Path]] = []
    for out, path in rows:
        d = out.details
        folder = "" if flat else "/".join(clip_library.prefix_for(x) for x in
                 [d["brand"], d["product"], d["author"], out.submitted.date().isoformat()]) + "/"
        raw_entries.append((folder + out.filename, path))
    return clip_download.dedup_arcnames(raw_entries)


@router.post("/outputs/zip")
def archive(items: Items, user: Exporter, db: DB):
    entries = _collect_zip_entries(db, user, items.ids)
    total_size = clip_download.compute_zip_size(entries)
    return StreamingResponse(
        clip_download.iter_zip_stored(entries),
        media_type="application/zip",
        headers={
            **PRIVATE_MEDIA,
            "Content-Length": str(total_size),
            "Content-Disposition": clip_download.content_disposition("裂变成片.zip", "clip_outputs.zip"),
        },
    )


@router.post("/outputs/zip/ticket")
def archive_ticket(items: Items, user: Exporter, db: DB):
    entries = _collect_zip_entries(db, user, items.ids)
    total_size = clip_download.compute_zip_size(entries)
    token = clip_download.issue_ticket({
        "kind": "zip",
        "user_id": user.id,
        "filename": "裂变成片.zip",
        "total_size": total_size,
        "entries": [(name, str(path), size) for name, path, size in entries],
    })
    return {
        "url": f"/api/v1/clip-lab/studio/outputs/zip/download?ticket={token}",
        "filename": "裂变成片.zip",
        "size_bytes": total_size,
        "count": len(entries),
    }


@router.post("/outputs/download-tickets")
def batch_download_tickets(items: Items, user: Exporter, db: DB):
    raw_entries: list[tuple[str, Path]] = []
    out_ids: list[int] = []
    for key in dict.fromkeys(items.ids):
        path, _ = _file(db, user, key, "movie.mp4")
        out = db.get(ClipOutput, key)
        if not out:
            raise HTTPException(404, "找不到成片")
        raw_entries.append((out.filename or f"成片_{out.job_id}.mp4", path))
        out_ids.append(out.job_id)
    deduped = clip_download.dedup_arcnames(raw_entries)
    result_items = []
    media_root = Path(settings.CLIP_MEDIA_ROOT).resolve()
    for out_id, (final_name, path, size) in zip(out_ids, deduped):
        resolved = path.resolve()
        file_ref = (
            {"rel_path": resolved.relative_to(media_root).as_posix()}
            if resolved.is_relative_to(media_root) and resolved != media_root
            else {"path": str(resolved)}
        )
        token = clip_download.issue_ticket(
            {
                "kind": "single",
                "user_id": user.id,
                **file_ref,
                "filename": final_name,
            },
            ttl_seconds=clip_download.DEFAULT_TICKET_TTL_SECONDS,
        )
        result_items.append({
            "id": out_id,
            "url": f"/api/v1/clip-lab/remixes/download?ticket={token}",
            "filename": final_name,
            "size_bytes": size,
        })
    return {"items": result_items, "count": len(result_items)}


@router.get("/outputs/zip/download")
def archive_download(ticket: str = Query(..., min_length=16)):
    data = clip_download.get_ticket(ticket)
    if not data or data.get("kind") != "zip":
        raise HTTPException(404, "下载链接已失效，请重新点击下载")
    entries: list[tuple[str, Path, int]] = []
    for name, raw_path, size in data.get("entries") or []:
        p = Path(raw_path)
        if not p.is_file():
            raise HTTPException(404, "部分成片文件已不存在，请刷新后重试")
        entries.append((name, p, int(size)))
    total_size = int(data.get("total_size") or clip_download.compute_zip_size(entries))
    filename = str(data.get("filename") or "裂变成片.zip")
    return StreamingResponse(
        clip_download.iter_zip_stored(entries),
        media_type="application/zip",
        headers={
            "Cache-Control": "private, no-cache",
            "Content-Length": str(total_size),
            "Content-Disposition": clip_download.content_disposition(filename, "clip_outputs.zip"),
        },
    )
