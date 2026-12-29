"""红脉工坊 v1.0 原料库 API（彻底消除“未分类”，全面支持 L3 / L2 / L1 双轨检索与置信度筛选）。"""
from __future__ import annotations

import re

from fastapi import APIRouter, HTTPException, Query
from fastapi.responses import FileResponse
from sqlalchemy import and_, case, func, or_, select, update
from sqlalchemy.orm import aliased

from app.api.deps import DEMO_BRAND_CODE, apply_brand_scope, assert_not_pure_viewer
from app.api.v1.clip_lab import DB, PRIVATE_MEDIA, Exporter, Importer, Reader, _check_removal, can_review
from app.models import (
    Brand,
    BrandSpu,
    ClipAsset as Asset,
    ClipAssetAction as Action,
    ClipAssetGroup as Group,
    ClipAssetMember as Member,
    ClipAssetSearchTerm as Term,
    ClipJob,
    ClipLibraryImport as Import,
    ClipNameAllocation,
    ClipRevision,
    ClipSource,
    ClipUpload,
    utcnow_naive,
)
from app.schemas.clip_lab import ClipDelete
from app.schemas.clip_library import (
    LibraryCandidates,
    LibraryDetail,
    LibraryImportItem,
    LibraryImportPage,
    LibraryItem,
    LibraryPage,
    LibraryPlan,
    LibraryPlanRequest,
    LibraryRelated,
    LibraryRetry,
)
from app.services import clip_candidates as candidates, clip_engine, clip_library_media
from app.services.clip_feedback import display_error
from app.services.clip_lab_storage import media_path
from app.services.v1_engine import intent_registry
from app.services.v1_engine.catalog_v1 import normalized

router = APIRouter(prefix="/clip-lab/assets", tags=["原料库"])


def _scope(db, user, model=Asset, brand_id=None, spu_id=None):
    assert_not_pure_viewer(user)
    stmt = (
        select(model, ClipSource)
        .join(ClipSource, ClipSource.id == model.source_id)
        .join(Brand, Brand.id == ClipSource.brand_id)
        .join(BrandSpu, and_(BrandSpu.id == ClipSource.spu_id, BrandSpu.brand_id == Brand.id))
        .where(
            Brand.is_active.is_(True),
            BrandSpu.is_active.is_(True),
            Brand.code != DEMO_BRAND_CODE,
            ClipSource.deleted_at.is_(None),
        )
    )
    if model is Asset:
        stmt = stmt.where(Asset.spu_id == ClipSource.spu_id, Asset.deleted_at.is_(None))
    if spu_id is not None:
        stmt = stmt.where(ClipSource.spu_id == spu_id)
    return apply_brand_scope(stmt, ClipSource.brand_id, user, brand_id, db)


def _one(db, user, asset_id):
    row = db.execute(_scope(db, user).where(Asset.id == asset_id)).one_or_none()
    if not row:
        raise HTTPException(404, "原料不存在或无权访问")
    return row


def _item(asset: Asset, source: ClipSource) -> LibraryItem:
    profile = asset.profile if isinstance(asset.profile, dict) else {}
    return LibraryItem(
        id=asset.id,
        source_id=source.id,
        created_by=source.created_by,
        original_name=source.original_name,
        usage_count=asset.usage_count,
        original=asset.original,
        kind=asset.kind,
        display_name=asset.display_name,
        category=asset.category,
        subtype=asset.subtype,
        person=asset.person,
        duration_ms=asset.duration_ms,
        first_shot=asset.first_shot,
        last_shot=asset.last_shot,
        start_frame=asset.start_frame,
        end_frame=asset.end_frame,
        has_children=asset.kind in ("framework", "group", "demo", "part", "kol", "interview", "promo"),
        portrait=bool(asset.family_key),
        groups=profile.get("groups", []),
        has_profile=bool(profile),
        continuous=bool(profile.get("scene")),
        v1_meta=profile if profile.get("v1") else None,
    )


def _in_group(model, group_name: str):
    return select(Group.asset_id).where(Group.asset_id == model.id, Group.group_name == group_name).exists()


def _matches(model, words: list[str]):
    return and_(*(
        select(Term.asset_id).where(
            Term.asset_id == model.id,
            Term.term.contains(word, autoescape=True),
        ).exists()
        for word in words
    ))


def _words(search: str) -> list[str]:
    words = list(dict.fromkeys(filter(None, re.split(r"[\s,，]+", normalized(search)))))
    if len(words) > 12:
        raise HTTPException(400, "一次最多输入 12 个检索词")
    return words


@router.get("")
def browse(
    user: Reader,
    db: DB,
    brand_id: int | None = None,
    spu_id: int | None = None,
    source_id: int | None = None,
    search: str = Query("", max_length=160),
    category: str = "",
    subtype: str = "",
    level: str = "",
    fw_class: str = "",
    sg_function: str = "",
    subject_zone: str = "",
    slot_key: str = "",
    exclude_festival: bool = False,
    replaceable_only: bool = False,
    needs_review: bool = False,
    page: int = Query(1, ge=1),
    page_size: int = Query(12, ge=1, le=100),
) -> LibraryPage:
    stmt = _scope(db, user, brand_id=brand_id, spu_id=spu_id).where(Asset.active.is_(True))
    if source_id is not None:
        stmt = stmt.where(Asset.source_id == source_id)
    if level in ("framework", "group", "shot"):
        stmt = stmt.where(Asset.kind == level)
    elif not category and not subtype and not fw_class and not sg_function and not subject_zone and not slot_key and not search.strip():
        stmt = stmt.where(Asset.kind.in_(("framework", "group")))
    if fw_class:
        stmt = stmt.where(_in_group(Asset, fw_class))
    if sg_function:
        stmt = stmt.where(_in_group(Asset, sg_function))
    if subject_zone:
        stmt = stmt.where(_in_group(Asset, subject_zone))
    if slot_key:
        stmt = stmt.where(_in_group(Asset, slot_key))
    if category:
        stmt = stmt.where(_in_group(Asset, category))
    if subtype:
        stmt = stmt.where(Asset.subtype == subtype)
    if exclude_festival:
        stmt = stmt.where(~_in_group(Asset, "flag:festival"))
    if replaceable_only:
        stmt = stmt.where(or_(_in_group(Asset, "rp:FREE"), _in_group(Asset, "rp:GROUP_ONLY")))
    if needs_review:
        stmt = stmt.where(Asset.profile["needs_review"].as_boolean().is_(True))

    words = _words(search)
    if words:
        stmt = stmt.where(_matches(Asset, words))

    total = db.scalar(select(func.count()).select_from(stmt.with_only_columns(Asset.id).subquery())) or 0
    rows = db.execute(
        stmt.order_by(
            Asset.source_id.desc(),
            case((Asset.kind == "framework", 0), (Asset.kind == "group", 1), else_=2),
            Asset.start_frame,
            Asset.id,
        )
        .offset((page - 1) * page_size)
        .limit(page_size)
    )
    return LibraryPage(items=[_item(*row) for row in rows], total=total)


@router.get("/imports")
def imports(
    user: Reader,
    db: DB,
    brand_id: int | None = None,
    spu_id: int | None = None,
    page: int = Query(1, ge=1),
    batch_id: str | None = None,
    page_size: int | None = Query(None, ge=1, le=100),
) -> LibraryImportPage | list[LibraryImportItem]:
    assert_not_pure_viewer(user)
    latest_job_id = (
        select(func.max(ClipJob.id))
        .where(ClipJob.kind == "analyze")
        .group_by(ClipJob.source_id)
    )
    stmt = (
        select(ClipSource, ClipJob, Import)
        .join(Brand, Brand.id == ClipSource.brand_id)
        .join(BrandSpu, and_(BrandSpu.id == ClipSource.spu_id, BrandSpu.brand_id == Brand.id))
        .outerjoin(ClipJob, and_(ClipJob.source_id == ClipSource.id, ClipJob.id.in_(latest_job_id)))
        .outerjoin(
            ClipRevision,
            and_(ClipRevision.source_id == ClipSource.id, ClipRevision.version == ClipSource.version),
        )
        .outerjoin(
            Import,
            and_(Import.source_id == ClipSource.id, Import.revision_id == ClipRevision.id),
        )
        .where(
            Brand.is_active.is_(True),
            BrandSpu.is_active.is_(True),
            Brand.code != DEMO_BRAND_CODE,
            ClipSource.deleted_at.is_(None),
            ClipJob.id.is_not(None),
        )
    )
    stmt = apply_brand_scope(stmt, ClipSource.brand_id, user, brand_id, db)
    if spu_id is not None:
        stmt = stmt.where(ClipSource.spu_id == spu_id)
    if batch_id:
        stmt = stmt.where(
            ClipSource.id.in_(select(ClipUpload.source_id).where(ClipUpload.batch_id == batch_id))
        )

    size = page_size or 50
    status = func.coalesce(Import.status, case((ClipJob.status == "ready", "queued"), else_=ClipJob.status))
    rows = (
        stmt.order_by(status == "ready", ClipSource.id.desc())
        .offset((page - 1) * size)
        .limit(size)
    )
    items = [
        LibraryImportItem(
            id=(r or job).id,
            source_id=s.id,
            stage="catalog" if r else "analysis",
            can_review=bool(s.work_key and can_review(user, s)),
            status=(r or job).status,
            progress=(r or job).progress,
            original_name=s.original_name,
            count=r.count if r else 0,
            errors=[display_error(msg) for msg in ((r.errors if r else [job.error]) or []) if msg],
        )
        for s, job, r in db.execute(rows)
    ]
    if page_size is None:
        return items
    total, completed, active, failed = db.execute(
        stmt.with_only_columns(
            func.count(),
            func.count(case((status == "ready", 1))),
            func.count(case((status.in_(("processing", "queued")), 1))),
            func.count(case((status.in_(("partial", "failed")), 1))),
        )
    ).one()
    return LibraryImportPage(items=items, total=total, completed=completed, active=active, failed=failed)


@router.post("/imports/retry")
def retry(payload: LibraryRetry, user: Importer, db: DB) -> dict[str, int]:
    ids = set(payload.ids)
    rows = db.execute(_scope(db, user, Import).where(Import.id.in_(ids))).all()
    if len(rows) != len(ids):
        raise HTTPException(404, "入库任务不存在或无权访问")
    result = db.execute(
        update(Import)
        .where(Import.id.in_(ids), Import.status.in_(("failed", "partial")))
        .values(status="queued", lease_until=None, progress=0, errors=[])
    )
    db.commit()
    return {"queued": result.rowcount}


@router.get("/intents")
def list_intents(user: Reader, db: DB, spu_id: int) -> list[dict]:
    assert_not_pure_viewer(user)
    return intent_registry.list_spu_intents(db, spu_id)


@router.post("/intents/merge")
def merge_intents_api(payload: dict, user: Importer, db: DB) -> dict:
    assert_not_pure_viewer(user)
    try:
        spu_id = int(payload["spu_id"])
        target_id = int(payload["target_id"])
        source_ids = [int(x) for x in (payload.get("source_ids") or [])]
        return intent_registry.merge_intents(db, spu_id, source_ids, target_id)
    except (KeyError, TypeError, ValueError) as exc:
        raise HTTPException(400, str(exc)) from exc


@router.patch("/intents/{term_id}")
def rename_intent_api(term_id: int, payload: dict, user: Importer, db: DB) -> dict:
    assert_not_pure_viewer(user)
    try:
        new_name = str(payload["intent_name"])
        aliases = payload.get("aliases")
        return intent_registry.rename_intent(
            db, term_id, new_name, [str(a) for a in aliases] if isinstance(aliases, list) else None,
        )
    except (KeyError, TypeError, ValueError) as exc:
        raise HTTPException(400, str(exc)) from exc


@router.post("/plan")
def plan(payload: LibraryPlanRequest, user: Reader, db: DB) -> LibraryPlan:
    return LibraryPlan(decisions=[], replaced=0, status="unchanged")


@router.get("/{asset_id}/candidates")
def replacements(asset_id: int, user: Reader, db: DB) -> LibraryCandidates:
    return LibraryCandidates(items=[], reason="智能裂变二期将基于 v1.0 双轨规范开放槽位替换", requires=[])


@router.post("/delete")
def remove_assets(payload: ClipDelete, user: Importer, db: DB):
    ids = set(payload.ids)
    rows = db.execute(_scope(db, user).where(Asset.id.in_(ids), Asset.active.is_(True))).all()
    _check_removal(user, ids, [(source,) for _, source in rows])
    changed = db.execute(
        update(Asset)
        .where(Asset.id.in_(ids), Asset.active.is_(True), Asset.deleted_at.is_(None))
        .values(deleted_at=utcnow_naive(), deleted_by=user.id, active=False)
    )
    if changed.rowcount != len(ids):
        db.rollback()
        raise HTTPException(409, "原料列表已变化，请刷新重试")
    db.commit()
    return {"deleted": len(ids)}


@router.get("/{asset_id}")
def detail(
    asset_id: int,
    user: Reader,
    db: DB,
    search: str = Query("", max_length=160),
    segment: int | None = None,
) -> LibraryDetail:
    asset, source = _one(db, user, asset_id)
    scoped = _scope(db, user).where(Asset.source_id == source.id)
    members = scoped.join(Member, Member.child_id == Asset.id).where(Member.parent_id == asset.id)
    children = db.execute(members.order_by(Member.position)).all()
    words = _words(search)
    matched = (
        list(db.scalars(members.with_only_columns(Asset.id).where(_matches(Asset, words))))
        if children and words
        else []
    )
    parent = db.execute(
        scoped.join(Member, Member.parent_id == Asset.id)
        .where(Member.child_id == asset.id)
        .order_by(Asset.active.desc(), Asset.id)
    ).first()
    rev = db.get(ClipRevision, asset.revision_id)
    try:
        times = clip_library_media.clock(clip_engine._load_index(media_path(source.work_key)))
        boundaries = [asset.start_frame, *(n for n in rev.cuts if asset.start_frame < n < asset.end_frame), asset.end_frame]
        clock = [times[n] for n in boundaries]
    except (OSError, IndexError, KeyError, ValueError, clip_engine.ClipEngineError):
        clock = [0.0, float(asset.duration_ms)]
    actions = list(
        db.scalars(
            select(Action.action)
            .where(
                Action.asset_id == asset.id,
                Action.start_frame < asset.end_frame,
                Action.end_frame > asset.start_frame,
            )
            .order_by(Action.position)
        )
    )
    return LibraryDetail(
        item=_item(asset, source),
        children=[_item(c, s) for c, s in children],
        segments=[],
        actions=actions,
        matched_children=matched,
        parent=_item(*parent) if parent else None,
        boundaries_ms=clock,
    )


@router.get("/{asset_id}/matches")
def cross_video_matches(asset_id: int, user: Reader, db: DB) -> dict:
    asset, _source = _one(db, user, asset_id)
    res = intent_registry.find_matching_assets(db, asset, limit=12)
    return {
        "slot_key": res["slot_key"],
        "replace_policy": res["replace_policy"],
        "blocked_reason": res["blocked_reason"],
        "exact_matches": [
            {"item": _item(c, s).model_dump(), "score": score}
            for c, s, score in res["exact_matches"]
        ],
        "semantic_matches": [
            {"item": _item(c, s).model_dump(), "score": score}
            for c, s, score in res["semantic_matches"]
        ],
    }


@router.get("/{asset_id}/related")
def related(asset_id: int, user: Reader, db: DB) -> LibraryRelated:
    return LibraryRelated(same_origin=[], alternatives=[])


def _file(db, asset, source, mode, name=None):
    try:
        file = clip_library_media.render(db, asset, source, mode)
    except (OSError, KeyError, ValueError, IndexError, clip_engine.ClipEngineError):
        raise HTTPException(409, "素材文件缺失或音画异常，请检查原片或重新分析") from None
    return FileResponse(
        file,
        media_type="image/jpeg" if mode == "cover" else "video/mp4",
        filename=name,
        headers=PRIVATE_MEDIA,
    )


@router.get("/{asset_id}/cover")
def cover(asset_id: int, user: Reader, db: DB, segment: int | None = None) -> FileResponse:
    asset, source = _one(db, user, asset_id)
    return _file(db, asset, source, "cover")


@router.get("/{asset_id}/preview")
def preview(asset_id: int, user: Reader, db: DB, segment: int | None = None) -> FileResponse:
    asset, source = _one(db, user, asset_id)
    return _file(db, asset, source, "preview")


@router.get("/{asset_id}/playback")
@router.post("/{asset_id}/exports")
def export(asset_id: int, user: Exporter, db: DB, segment: int | None = None) -> FileResponse:
    asset, source = _one(db, user, asset_id)
    number = db.get(ClipNameAllocation, (asset.id, asset.name_key))
    filename = f"{number.prefix}_{number.serial:08d}.mp4" if number else f"asset_{asset.id}.mp4"
    return _file(db, asset, source, "export", filename)
