"""红脉工坊 v1.0 原料库 API（彻底消除“未分类”，全面支持 L3 / L2 / L1 双轨检索与置信度筛选）。"""
from __future__ import annotations

import re

from typing import Literal

from fastapi import APIRouter, File, HTTPException, Query, UploadFile
from fastapi.responses import FileResponse
from sqlalchemy import and_, case, func, or_, select, update
from sqlalchemy.orm import aliased

from app.api.deps import DEMO_BRAND_CODE, apply_brand_scope, assert_brand_access, assert_not_pure_viewer
from app.api.v1.clip_lab import DB, PRIVATE_MEDIA, Exporter, Importer, Reader, _check_removal, can_review
from app.core.rbac import is_super_admin, user_has_permissions
from app.models import (
    Brand,
    BrandSpu,
    ClipAsset as Asset,
    ClipAssetAction as Action,
    ClipAssetGroup as Group,
    ClipAssetMember as Member,
    ClipAssetSearchTerm as Term,
    ClipIntentTerm,
    ClipJob,
    ClipLibraryImport as Import,
    ClipNameAllocation,
    ClipPersona,
    ClipRevision,
    ClipSource,
    ClipUpload,
    User,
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
from app.services import clip_candidates as candidates, clip_engine, clip_library_media, clip_media_cleanup
from app.services.clip_feedback import display_error
from app.services.clip_lab_storage import media_path
from app.services.v1_engine import intent_registry, persona_registry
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
            ClipSource.removed_at.is_(None),
            ClipSource.destination == "material",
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


def _item(asset: Asset, source: ClipSource, spu_name: str | None = None) -> LibraryItem:
    profile = asset.profile if isinstance(asset.profile, dict) else {}
    return LibraryItem(
        id=asset.id,
        source_id=source.id,
        created_by=source.created_by,
        original_name=source.original_name,
        spu_name=spu_name,
        platform_code=(getattr(source, "platform_code", None) or "kuaishou"),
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
        visual_group_id=(str(profile.get("visual_group_id") or "") or None),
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
    platform_code: str | None = None,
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
    if platform_code and platform_code.strip():
        stmt = stmt.where(ClipSource.platform_code == platform_code.strip().lower())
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

    ordered_stmt = stmt.add_columns(BrandSpu.name).order_by(
        Asset.source_id.desc(),
        case((Asset.kind == "framework", 0), (Asset.kind == "group", 1), else_=2),
        Asset.start_frame,
        Asset.id,
    )
    if source_id is not None:
        total = db.scalar(select(func.count()).select_from(stmt.with_only_columns(Asset.id).subquery())) or 0
        rows = db.execute(ordered_stmt.offset((page - 1) * page_size).limit(page_size)).all()
        return LibraryPage(items=[_item(*row) for row in rows], total=total)

    all_rows = db.execute(ordered_stmt).all()

    def _primary_rank(pair):
        a = pair[0]
        prof = a.profile if isinstance(a.profile, dict) else {}
        return (bool(prof.get("clean_edition")), int(a.duration_ms or 0), -int(a.id or 0))

    # Fold active assets sharing (kind, visual_group_id) into 1 primary card
    grouped_buckets: dict[tuple[str, str], list[tuple[Asset, ClipSource, str]]] = {}
    first_pos: dict[tuple[str, str], int] = {}
    ungrouped: list[tuple[int, tuple[Asset, ClipSource, str]]] = []
    for pos, pair in enumerate(all_rows):
        a = pair[0]
        vg = str((a.profile or {}).get("visual_group_id") or "") if isinstance(a.profile, dict) else ""
        if vg and a.kind in ("shot", "group"):
            key = (a.kind, vg)
            if key not in first_pos:
                first_pos[key] = pos
                grouped_buckets[key] = []
            grouped_buckets[key].append(pair)
        else:
            ungrouped.append((pos, pair))

    folded_entries: list[tuple[int, LibraryItem]] = []
    for _pos, pair in ungrouped:
        folded_entries.append((_pos, _item(*pair)))
    for key, peers in grouped_buckets.items():
        winner = max(peers, key=_primary_rank)
        item = _item(*winner)
        item.variant_count = len(peers)
        item.variant_durations_ms = sorted(int(a.duration_ms or 0) for a, _, _ in peers)
        folded_entries.append((first_pos[key], item))

    folded_entries.sort(key=lambda t: t[0])
    total = len(folded_entries)
    start_idx = (page - 1) * page_size
    page_items = [it for _, it in folded_entries[start_idx : start_idx + page_size]]
    return LibraryPage(items=page_items, total=total)


def _can_manage_import_cancel(user: User, source: ClipSource) -> bool:
    if source.created_by == user.id:
        return True
    return is_super_admin(user) or user_has_permissions(user, ["rbac:update"])


@router.get("/imports")
def imports(
    user: Reader,
    db: DB,
    brand_id: int | None = None,
    spu_id: int | None = None,
    page: int = Query(1, ge=1),
    batch_id: str | None = None,
    status_filter: str | None = Query(None, pattern="^(active|pending|failed|ready)$"),
    page_size: int | None = Query(None, ge=1, le=100),
) -> LibraryImportPage | list[LibraryImportItem]:
    assert_not_pure_viewer(user)
    latest_job_id = (
        select(func.max(ClipJob.id))
        .where(ClipJob.kind == "analyze")
        .group_by(ClipJob.source_id)
    )
    stmt = (
        select(ClipSource, ClipJob, Import, User)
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
        .outerjoin(User, User.id == ClipSource.created_by)
        .where(
            Brand.is_active.is_(True),
            BrandSpu.is_active.is_(True),
            Brand.code != DEMO_BRAND_CODE,
            ClipSource.deleted_at.is_(None),
            ClipSource.removed_at.is_(None),
            ClipSource.destination == "material",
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

    is_migrated_pending = and_(
        Import.id.is_(None),
        ClipJob.status == "failed",
        func.coalesce(ClipJob.error, "").contains("已迁移原片"),
    )
    status = case(
        (is_migrated_pending, "pending"),
        else_=func.coalesce(Import.status, case((ClipJob.status == "ready", "queued"), else_=ClipJob.status)),
    )

    filtered_stmt = stmt
    if status_filter == "active":
        filtered_stmt = stmt.where(status.in_(("processing", "queued")))
    elif status_filter == "pending":
        filtered_stmt = stmt.where(status == "pending")
    elif status_filter == "failed":
        filtered_stmt = stmt.where(status.in_(("partial", "failed", "cancelled")))
    elif status_filter == "ready":
        filtered_stmt = stmt.where(status == "ready")

    size = page_size or 50
    order_rank = case(
        (status.in_(("processing", "queued")), 0),
        (status.in_(("partial", "failed", "cancelled")), 1),
        (status == "pending", 2),
        else_=3,
    )
    rows = (
        filtered_stmt.order_by(order_rank, ClipSource.id.desc())
        .offset((page - 1) * size)
        .limit(size)
    )
    has_import_perm = user_has_permissions(user, ["clip_lab:import"])
    items = []
    for s, job, r, creator in db.execute(rows):
        migrated = (r is None and job.status == "failed" and "已迁移原片" in str(job.error or ""))
        row_status = "pending" if migrated else (r or job).status
        row_errors = (
            ["历史迁移视频，点击自动拆解入库"]
            if migrated
            else [display_error(msg) for msg in ((r.errors if r else [job.error]) or []) if msg]
        )
        creator_name = (creator.display_name or creator.username) if creator else ""
        can_cancel_row = bool(row_status == "queued" and has_import_perm and _can_manage_import_cancel(user, s))
        can_delete_row = bool(row_status not in ("processing", "queued") and has_import_perm and _can_manage_import_cancel(user, s))
        items.append(LibraryImportItem(
            id=(r or job).id,
            source_id=s.id,
            stage="catalog" if r else "analysis",
            can_review=bool(s.work_key and can_review(user, s)),
            status=row_status,
            progress=(r or job).progress,
            original_name=s.original_name,
            count=r.count if r else 0,
            errors=row_errors,
            created_by=s.created_by,
            creator_name=creator_name,
            created_at=s.created_at,
            can_cancel=can_cancel_row,
            can_delete=can_delete_row,
        ))
    if page_size is None:
        return items
    all_total, completed, active, pending, failed = db.execute(
        stmt.with_only_columns(
            func.count(),
            func.count(case((status == "ready", 1))),
            func.count(case((status.in_(("processing", "queued")), 1))),
            func.count(case((status == "pending", 1))),
            func.count(case((status.in_(("partial", "failed", "cancelled")), 1))),
        )
    ).one()
    filtered_total = all_total if not status_filter else db.execute(
        filtered_stmt.with_only_columns(func.count())
    ).scalar()
    return LibraryImportPage(
        items=items,
        total=int(filtered_total or 0),
        all_total=int(all_total or 0),
        completed=int(completed or 0),
        active=int(active or 0),
        pending=int(pending or 0),
        failed=int(failed or 0),
    )


@router.post("/imports/{source_id}/cancel")
def cancel_import(source_id: int, user: Importer, db: DB) -> dict:
    src = db.scalar(
        apply_brand_scope(
            select(ClipSource).where(
                ClipSource.id == source_id,
                ClipSource.destination == "material",
                ClipSource.deleted_at.is_(None),
            ),
            ClipSource.brand_id,
            user,
            None,
            db,
        )
    )
    if not src:
        raise HTTPException(404, "入库记录不存在或无权操作")
    if not _can_manage_import_cancel(user, src):
        raise HTTPException(403, "仅上传人本人或管理员可取消排队中的入库任务")

    latest_rev = db.scalar(
        select(ClipRevision)
        .where(ClipRevision.source_id == src.id, ClipRevision.version == src.version)
        .limit(1)
    )
    imp = (
        db.scalar(
            select(Import)
            .where(Import.source_id == src.id, Import.revision_id == latest_rev.id)
            .limit(1)
        )
        if latest_rev is not None
        else None
    )
    if imp is not None and imp.status in ("queued", "processing"):
        if imp.status == "processing":
            raise HTTPException(409, "任务已开始处理，无法取消")
        updated = db.execute(
            update(Import)
            .where(Import.id == imp.id, Import.status == "queued")
            .values(status="cancelled", lease_until=None, progress=0, errors=[])
        )
        if not updated.rowcount:
            raise HTTPException(409, "任务已开始处理，无法取消")
        db.execute(
            update(ClipJob)
            .where(
                ClipJob.source_id == src.id,
                ClipJob.revision_id == imp.revision_id,
                ClipJob.kind == "catalog_v1",
                ClipJob.status == "queued",
            )
            .values(status="cancelled", lease_until=None, progress=0, error=None)
        )
        db.commit()
        return {"cancelled": True, "source_id": source_id}

    job = db.scalar(
        select(ClipJob)
        .where(ClipJob.source_id == src.id, ClipJob.kind == "analyze")
        .order_by(ClipJob.id.desc())
        .limit(1)
    )
    if job is None:
        raise HTTPException(404, "未找到可取消的入库任务")
    updated = db.execute(
        update(ClipJob)
        .where(ClipJob.id == job.id, ClipJob.status == "queued")
        .values(status="cancelled", lease_until=None, progress=0, error=None)
    )
    if not updated.rowcount:
        if job.status == "processing":
            raise HTTPException(409, "任务已开始处理，无法取消")
        raise HTTPException(409, "仅支持取消排队中的任务")
    db.commit()
    return {"cancelled": True, "source_id": source_id}


@router.delete("/imports/{source_id}")
def delete_import(source_id: int, user: Importer, db: DB) -> dict:
    src = db.scalar(
        apply_brand_scope(
            select(ClipSource).where(
                ClipSource.id == source_id,
                ClipSource.destination == "material",
                ClipSource.deleted_at.is_(None),
            ),
            ClipSource.brand_id,
            user,
            None,
            db,
        )
    )
    if not src:
        raise HTTPException(404, "入库记录不存在或无权删除")
    if not _can_manage_import_cancel(user, src):
        raise HTTPException(403, "仅上传人本人或管理员可删除入库视频")
    if source_id in clip_media_cleanup.has_active_processing_for_sources(db, {source_id}):
        raise HTTPException(409, "该入库视频正在分析或处理中，请等待完成后再删除")
    asset_ids = list(
        db.scalars(
            select(Asset.id)
            .where(Asset.source_id == source_id)
            .execution_options(include_deleted=True)
        )
    )
    now = utcnow_naive()
    src.deleted_at = now
    src.deleted_by = user.id
    src.work_key = None
    db.execute(
        update(Asset)
        .where(Asset.source_id == source_id, Asset.deleted_at.is_(None))
        .values(active=False, deleted_at=now, deleted_by=user.id)
    )
    db.execute(
        update(ClipJob)
        .where(ClipJob.source_id == source_id, ClipJob.status == "queued")
        .values(status="cancelled", lease_until=None, progress=0, error=None)
    )
    db.execute(
        update(Import)
        .where(Import.source_id == source_id, Import.status == "queued")
        .values(status="cancelled", lease_until=None, progress=0, errors=[])
    )
    db.commit()
    stats = clip_media_cleanup.purge_source_media(db, src, asset_ids=asset_ids)
    return {
        "deleted": True,
        "source_id": source_id,
        "assets_deleted": len(asset_ids),
        "bytes_freed": stats["bytes_freed"],
    }


def _assert_spu_brand(db, user, spu_id: int) -> BrandSpu:
    spu = db.get(BrandSpu, spu_id)
    if spu is None or getattr(spu, "deleted_at", None) is not None:
        raise HTTPException(404, "商品不存在或已删除")
    assert_brand_access(user, spu.brand_id)
    return spu


def _assert_persona_brand(db, user, persona_id: int) -> ClipPersona:
    persona = db.get(ClipPersona, persona_id)
    if persona is None:
        raise HTTPException(404, "人物档案不存在")
    assert_brand_access(user, persona.brand_id)
    return persona


@router.post("/imports/retry")
def retry(payload: LibraryRetry, user: Importer, db: DB) -> dict[str, int]:
    ids = set(payload.ids)
    rows = db.execute(_scope(db, user, Import).where(Import.id.in_(ids))).all()
    if len(rows) != len(ids):
        raise HTTPException(404, "入库任务不存在或无权访问")
    queued = 0
    for imp, _source in rows:
        if imp.status not in ("failed", "partial", "cancelled"):
            continue
        imp.status = "queued"
        imp.lease_until = None
        imp.progress = 0
        imp.errors = []
        existing = db.scalar(
            select(ClipJob.id).where(
                ClipJob.source_id == imp.source_id,
                ClipJob.revision_id == imp.revision_id,
                ClipJob.kind == "catalog_v1",
                ClipJob.status.in_(("queued", "processing")),
            ).limit(1)
        )
        if existing is None:
            db.add(ClipJob(
                source_id=imp.source_id,
                revision_id=imp.revision_id,
                created_by=user.id,
                kind="catalog_v1",
                status="queued",
                progress=0,
            ))
        queued += 1
    db.commit()
    return {"queued": queued}


@router.get("/intents")
def list_intents(user: Reader, db: DB, spu_id: int) -> list[dict]:
    assert_not_pure_viewer(user)
    _assert_spu_brand(db, user, spu_id)
    return intent_registry.list_spu_intents(db, spu_id)


@router.post("/intents/merge")
def merge_intents_api(payload: dict, user: Importer, db: DB) -> dict:
    assert_not_pure_viewer(user)
    try:
        spu_id = int(payload["spu_id"])
        target_id = int(payload["target_id"])
        source_ids = [int(x) for x in (payload.get("source_ids") or [])]
    except (KeyError, TypeError, ValueError) as exc:
        raise HTTPException(400, str(exc)) from exc
    _assert_spu_brand(db, user, spu_id)
    try:
        return intent_registry.merge_intents(db, spu_id, source_ids, target_id)
    except (KeyError, TypeError, ValueError) as exc:
        raise HTTPException(400, str(exc)) from exc


@router.patch("/intents/{term_id}")
def rename_intent_api(term_id: int, payload: dict, user: Importer, db: DB) -> dict:
    assert_not_pure_viewer(user)
    term = db.get(ClipIntentTerm, term_id)
    if term is None:
        raise HTTPException(404, "意图词条不存在")
    _assert_spu_brand(db, user, term.spu_id)
    try:
        new_name = str(payload["intent_name"])
        aliases = payload.get("aliases")
        return intent_registry.rename_intent(
            db, term_id, new_name, [str(a) for a in aliases] if isinstance(aliases, list) else None,
        )
    except (KeyError, TypeError, ValueError) as exc:
        raise HTTPException(400, str(exc)) from exc


@router.get("/personas")
def list_personas_api(user: Reader, db: DB, brand_id: int) -> list[dict]:
    assert_not_pure_viewer(user)
    assert_brand_access(user, brand_id)
    return persona_registry.list_personas(db, brand_id)


@router.post("/personas")
def create_persona_api(payload: dict, user: Importer, db: DB) -> dict:
    assert_not_pure_viewer(user)
    try:
        brand_id = int(payload["brand_id"])
        name = str(payload["name"])
        persona_role = str(payload.get("persona_role") or "KOC")
        status = str(payload.get("status") or "active")
    except (KeyError, TypeError, ValueError) as exc:
        raise HTTPException(400, str(exc)) from exc
    assert_brand_access(user, brand_id)
    try:
        source_path = None
        start_frame = None
        end_frame = None
        if payload.get("source_id") is not None:
            src = db.get(ClipSource, int(payload["source_id"]))
            if src is not None and src.deleted_at is None:
                assert_brand_access(user, src.brand_id)
                source_path = media_path(src.storage_key)
                brand_id = src.brand_id
                start_frame = int(payload.get("start_frame") or 0)
                fc = int((src.stream_info or {}).get("frame_count") or 0)
                end_frame = int(payload.get("end_frame") or fc)
        return persona_registry.create_or_enroll_persona(
            db,
            brand_id=brand_id,
            name=name,
            persona_role=persona_role,
            status=status,
            source_path=source_path,
            start_frame=start_frame,
            end_frame=end_frame,
        )
    except (KeyError, TypeError, ValueError) as exc:
        raise HTTPException(400, str(exc)) from exc


@router.patch("/personas/{persona_id}")
def update_persona_api(persona_id: int, payload: dict, user: Importer, db: DB) -> dict:
    assert_not_pure_viewer(user)
    _assert_persona_brand(db, user, persona_id)
    try:
        source_path = None
        start_frame = None
        end_frame = None
        if payload.get("source_id") is not None:
            src = db.get(ClipSource, int(payload["source_id"]))
            if src is not None and src.deleted_at is None:
                assert_brand_access(user, src.brand_id)
                source_path = media_path(src.storage_key)
                start_frame = int(payload.get("start_frame") or 0)
                fc = int((src.stream_info or {}).get("frame_count") or 0)
                end_frame = int(payload.get("end_frame") or fc)
        return persona_registry.update_persona(
            db,
            persona_id,
            name=str(payload["name"]) if "name" in payload else None,
            persona_role=str(payload["persona_role"]) if "persona_role" in payload else None,
            status=str(payload["status"]) if "status" in payload else None,
            source_path=source_path,
            start_frame=start_frame,
            end_frame=end_frame,
        )
    except (KeyError, TypeError, ValueError) as exc:
        raise HTTPException(400, str(exc)) from exc


@router.delete("/personas/{persona_id}")
def delete_persona_api(persona_id: int, user: Importer, db: DB) -> dict:
    assert_not_pure_viewer(user)
    _assert_persona_brand(db, user, persona_id)
    if not persona_registry.delete_persona(db, persona_id):
        raise HTTPException(404, "人物档案不存在")
    return {"deleted": True, "id": persona_id}


@router.post("/personas/check-portrait")
async def check_persona_portrait_api(user: Importer, file: UploadFile = File(...)) -> dict:
    assert_not_pure_viewer(user)
    raw = await file.read()
    res = persona_registry.extract_portrait_from_bytes(raw)
    res.pop("embedding", None)
    return res


@router.post("/personas/{persona_id}/portraits")
async def upload_persona_portraits_api(
    persona_id: int,
    user: Importer,
    db: DB,
    files: list[UploadFile] = File(...),
) -> dict:
    assert_not_pure_viewer(user)
    _assert_persona_brand(db, user, persona_id)
    images: list[tuple[str, bytes]] = []
    for f in files[:5]:
        raw = await f.read()
        images.append((f.filename or "portrait.jpg", raw))
    try:
        return persona_registry.upload_persona_portraits(db, persona_id, images)
    except ValueError as exc:
        raise HTTPException(400, str(exc)) from exc


@router.delete("/personas/{persona_id}/portraits")
def clear_persona_portraits_api(persona_id: int, user: Importer, db: DB) -> dict:
    assert_not_pure_viewer(user)
    _assert_persona_brand(db, user, persona_id)
    try:
        return persona_registry.clear_persona_portraits(db, persona_id)
    except ValueError as exc:
        raise HTTPException(400, str(exc)) from exc


@router.post("/personas/{persona_id}/voices")
async def upload_persona_voices_api(
    persona_id: int,
    user: Importer,
    db: DB,
    files: list[UploadFile] = File(...),
) -> dict:
    assert_not_pure_viewer(user)
    _assert_persona_brand(db, user, persona_id)
    clips: list[tuple[str, bytes]] = []
    for f in files[:3]:
        raw = await f.read()
        clips.append((f.filename or "sample.mp3", raw))
    try:
        return persona_registry.upload_persona_voices(db, persona_id, clips)
    except ValueError as exc:
        raise HTTPException(400, str(exc)) from exc


@router.delete("/personas/{persona_id}/voices")
def clear_persona_voices_api(persona_id: int, user: Importer, db: DB) -> dict:
    assert_not_pure_viewer(user)
    _assert_persona_brand(db, user, persona_id)
    try:
        return persona_registry.clear_persona_voices(db, persona_id)
    except ValueError as exc:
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
    affected_sources = {source.id: source for _, source in rows}
    now = utcnow_naive()
    changed = db.execute(
        update(Asset)
        .where(Asset.id.in_(ids), Asset.active.is_(True), Asset.deleted_at.is_(None))
        .values(deleted_at=now, deleted_by=user.id, active=False)
    )
    if changed.rowcount != len(ids):
        db.rollback()
        raise HTTPException(409, "原料列表已变化，请刷新重试")

    busy_sources = clip_media_cleanup.has_active_processing_for_sources(db, affected_sources.keys())
    sources_to_check = []
    for sid, src in affected_sources.items():
        remaining = db.scalar(
            select(Asset.id)
            .where(Asset.source_id == sid, Asset.active.is_(True), Asset.deleted_at.is_(None))
            .limit(1)
        )
        if remaining is None and sid not in busy_sources:
            if src.destination == "material":
                src.deleted_at = now
                src.deleted_by = user.id
                src.work_key = None
                db.execute(
                    update(ClipJob)
                    .where(ClipJob.source_id == sid, ClipJob.status == "queued")
                    .values(status="cancelled", lease_until=None, progress=0, error=None)
                )
                db.execute(
                    update(Import)
                    .where(Import.source_id == sid, Import.status == "queued")
                    .values(status="cancelled", lease_until=None, progress=0, errors=[])
                )
                sources_to_check.append(src)
            elif src.removed_at is not None or src.deleted_at is not None:
                src.work_key = None
                sources_to_check.append(src)

    db.commit()
    total_bytes_freed = 0
    for aid in ids:
        total_bytes_freed += clip_media_cleanup.purge_asset_cache(aid)["bytes_freed"]
    for src in sources_to_check:
        total_bytes_freed += clip_media_cleanup.purge_source_media(db, src)["bytes_freed"]
    return {"deleted": len(ids), "bytes_freed": total_bytes_freed}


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
        if not source.work_key:
            raise ValueError("missing work_key")
        times = clip_library_media.clock(clip_engine._load_index(media_path(source.work_key)))
        boundaries = [asset.start_frame, *(n for n in rev.cuts if asset.start_frame < n < asset.end_frame), asset.end_frame]
        clock = [times[n] for n in boundaries]
    except (OSError, IndexError, KeyError, TypeError, ValueError, clip_engine.ClipEngineError):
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
    my_vg = str((asset.profile or {}).get("visual_group_id") or "") if isinstance(asset.profile, dict) else ""
    visual_variants: list[LibraryItem] = []
    if my_vg and asset.kind in ("shot", "group"):
        v_rows = db.execute(
            _scope(db, user)
            .where(
                Asset.active.is_(True),
                Asset.id != asset.id,
                Asset.kind == asset.kind,
            )
            .order_by(Asset.duration_ms.asc(), Asset.id.asc())
        ).all()
        visual_variants = [
            _item(va, vs) for va, vs in v_rows
            if isinstance(va.profile, dict) and str(va.profile.get("visual_group_id") or "") == my_vg
        ]

    main_item = _item(asset, source)
    if visual_variants:
        main_item.variant_count = 1 + len(visual_variants)
        main_item.variant_durations_ms = sorted([asset.duration_ms, *(v.duration_ms for v in visual_variants)])

    return LibraryDetail(
        item=main_item,
        children=[_item(c, s) for c, s in children],
        segments=[],
        actions=actions,
        matched_children=matched,
        parent=_item(*parent) if parent else None,
        boundaries_ms=clock,
        visual_variants=visual_variants,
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


def _file(db, asset, source, mode, name=None, edition: str = "default"):
    try:
        file = clip_library_media.render(db, asset, source, mode, edition=edition)
    except (OSError, KeyError, ValueError, IndexError, clip_engine.ClipEngineError):
        raise HTTPException(409, "素材文件缺失或音画异常，请检查原片或重新分析") from None
    return FileResponse(
        file,
        media_type="image/jpeg" if mode == "cover" else "video/mp4",
        filename=name,
        headers=PRIVATE_MEDIA,
    )


@router.get("/{asset_id}/cover")
def cover(
    asset_id: int, user: Reader, db: DB, segment: int | None = None,
    edition: Literal["default", "original"] = "default",
) -> FileResponse:
    asset, source = _one(db, user, asset_id)
    return _file(db, asset, source, "cover", edition=edition)


@router.get("/{asset_id}/preview")
def preview(
    asset_id: int, user: Reader, db: DB, segment: int | None = None,
    edition: Literal["default", "original"] = "default",
) -> FileResponse:
    asset, source = _one(db, user, asset_id)
    return _file(db, asset, source, "preview", edition=edition)


@router.get("/{asset_id}/playback")
def playback(
    asset_id: int, user: Reader, db: DB, segment: int | None = None,
    edition: Literal["default", "original"] = "default",
) -> FileResponse:
    asset, source = _one(db, user, asset_id)
    return _file(db, asset, source, "preview", edition=edition)


@router.post("/{asset_id}/exports")
def export(
    asset_id: int, user: Exporter, db: DB, segment: int | None = None,
    edition: Literal["default", "original"] = "default",
) -> FileResponse:
    asset, source = _one(db, user, asset_id)
    number = db.get(ClipNameAllocation, (asset.id, asset.name_key))
    suffix = "_orig" if edition == "original" else ""
    filename = f"{number.prefix}_{number.serial:08d}{suffix}.mp4" if number else f"asset_{asset.id}{suffix}.mp4"
    return _file(db, asset, source, "export", filename, edition=edition)
