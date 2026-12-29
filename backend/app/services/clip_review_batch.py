"""Keep a developer-selected material batch out of circulation during cut review."""
from sqlalchemy import select, update

from app.models import ClipAsset, ClipLibraryImport as Import, ClipRevision, ClipSource, ClipUpload

HELD = "awaiting_review"


def held_sources():
    return select(Import.source_id).where(Import.status == HELD)


def _current():
    return (select(ClipSource, ClipRevision, Import)
            .join(ClipRevision, (ClipRevision.source_id == ClipSource.id)
                  & (ClipRevision.version == ClipSource.version))
            .join(Import, (Import.source_id == ClipSource.id) & (Import.revision_id == ClipRevision.id))
            .where(ClipSource.destination == "material", ClipSource.deleted_at.is_(None))
            .order_by(ClipSource.id))


def hold(db, source_ids):
    """Stop pending publication without deleting revisions or reusable render files."""
    ids = set(source_ids)
    rows = db.execute(_current().where(ClipSource.id.in_(ids)).with_for_update()).all()
    if not ids or {s.id for s, _, _ in rows} != ids:
        raise ValueError("部分视频尚未完成切镜或不属于原料导入")
    db.execute(update(Import).where(Import.source_id.in_(ids), Import.status.in_(("queued", "processing")))
               .values(status="superseded", lease_until=None))
    db.execute(update(Import).where(Import.id.in_([r.id for _, _, r in rows]))
               .values(status=HELD, lease_until=None, progress=0, count=0, errors=[]))
    db.execute(update(ClipAsset).where(ClipAsset.source_id.in_(ids), ClipAsset.active.is_(True))
               .values(active=False))


def members(db, source, *, lock=False):
    """A duplicate upload must never join the original to a different review batch."""
    if source.destination != "material":
        return []
    upload = select(ClipUpload).where(
        ClipUpload.created_by == source.created_by, ClipUpload.brand_id == source.brand_id,
        ClipUpload.spu_id == source.spu_id, ClipUpload.destination == "material",
        ClipUpload.duplicate.is_(False))
    batch = upload.with_only_columns(ClipUpload.batch_id).where(ClipUpload.source_id == source.id)
    ids = upload.with_only_columns(ClipUpload.source_id).where(ClipUpload.batch_id.in_(batch))
    stmt = _current().where(Import.status == HELD, ClipSource.created_by == source.created_by,
                            ClipSource.brand_id == source.brand_id, ClipSource.spu_id == source.spu_id,
                            ClipSource.id.in_(ids))
    rows = db.execute(stmt.with_for_update() if lock else stmt).all()
    return rows if any(s.id == source.id for s, _, _ in rows) else []


def release(db, source, versions):
    rows = members(db, source, lock=True)
    if not rows or {s.id: r.version for s, r, _ in rows} != versions:
        raise ValueError("本批视频或切点版本已变化，请刷新后核对")
    if any(r.kind != "confirmed" for _, r, _ in rows):
        raise ValueError("请先确认本批所有视频的切点")
    changed = db.execute(update(Import).where(Import.id.in_([i.id for _, _, i in rows]), Import.status == HELD)
                         .values(status="queued", fingerprint="pending", progress=0))
    if changed.rowcount != len(rows):
        raise ValueError("本批入库状态已变化，请刷新后核对")
    return len(rows)
