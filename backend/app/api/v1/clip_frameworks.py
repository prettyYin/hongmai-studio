"""红脉工坊 v1.0 框架校对 API。

- GET  /clip-lab/sources/{source_id}/frameworks          读取当前切点版本下的 v1.0 框架/镜头组/单镜
- POST /clip-lab/sources/{source_id}/frameworks          保存草稿或确认（确认时自动同步入库原料库并纳入 few-shot）
- POST /clip-lab/sources/{source_id}/frameworks/suggest  基于当前切点排队执行 Stage B 多模态重新建议
- POST /clip-lab/sources/{source_id}/frameworks/restore  恢复历史版本为草稿
"""
from __future__ import annotations

from fastapi import APIRouter, HTTPException
from sqlalchemy import select

from app.api.v1.clip_lab import DB, Reader, _one, can_review
from app.models import (
    Brand,
    BrandSpu,
    ClipFrameworkRevision as Review,
    ClipJob,
    ClipRevision,
    utcnow_naive,
)
from app.schemas.clip_frameworks import V1RestoreRequest, V1SaveRequest, V1SuggestRequest
from app.services.clip_lab_storage import media_path
from app.services.v1_engine import catalog_v1, persona_registry, visual_dedup
from app.services.v1_engine.taxonomy import (
    CONFIDENCE_AUTO_PASS_THRESHOLD,
    ENGINE_VERSION,
    V1AnalysisResult,
    public_taxonomy,
)

router = APIRouter(prefix="/clip-lab/sources/{source_id}/frameworks", tags=["框架校对"])


def _scope(db, user, source_id: int):
    source, _, revision = _one(db, user, source_id, ready=True)[:3]
    if not can_review(user, source):
        raise HTTPException(403, "无权校对该原片框架")
    if not revision or source.deleted_at is not None:
        raise HTTPException(409, "原片或切点版本不可用")
    return source, revision


def _history_rows(db, source_id: int):
    stmt = (
        select(
            Review.version,
            Review.kind,
            Review.user_id,
            Review.analysis,
            Review.restored_from,
            Review.created_at,
            ClipRevision.version.label("cut_version"),
            Review.revision_id,
        )
        .join(ClipRevision, ClipRevision.id == Review.revision_id)
        .where(Review.source_id == source_id)
        .order_by(Review.created_at.desc(), Review.version.desc())
    )
    return [dict(r) for r in db.execute(stmt).mappings()]


def _next_version(db, source_id: int, user_id: int) -> int:
    latest = db.scalar(
        select(Review.version)
        .where(Review.source_id == source_id, Review.user_id == user_id)
        .order_by(Review.version.desc())
        .limit(1)
    )
    return int(latest or 0) + 1


def _latest_for_revision(db, source_id: int, revision_id: int) -> dict | None:
    rows = db.scalars(
        select(Review)
        .where(Review.source_id == source_id, Review.revision_id == revision_id)
        .order_by(Review.created_at.desc(), Review.version.desc())
    ).all()
    for kind in ("confirmed", "draft", "analysis"):
        for r in rows:
            if r.kind == kind and isinstance(r.payload, dict) and str(r.payload.get("schema_version") or "").startswith("1."):
                # Project legacy v1.0 payloads cleanly onto v1.1 schema
                normalized = dict(r.payload)
                try:
                    coerced = V1AnalysisResult.model_validate(normalized).model_dump()
                    return dict(coerced, version=r.version, kind=r.kind)
                except Exception:
                    return dict(normalized, version=r.version, kind=r.kind)
    return None


@router.get("")
def load(source_id: int, db: DB, user: Reader):
    source, revision = _scope(db, user, source_id)
    history = _history_rows(db, source_id)
    current = _latest_for_revision(db, source_id, revision.id)
    pending_job = db.scalar(
        select(ClipJob)
        .where(
            ClipJob.source_id == source_id,
            ClipJob.kind == "framework_suggest",
            ClipJob.status.in_(("queued", "processing")),
        )
        .order_by(ClipJob.id.desc())
        .limit(1)
    )
    return {
        "cut_version": revision.version,
        "version": current["version"] if current else 0,
        "kind": current["kind"] if current else None,
        "engine_version": ENGINE_VERSION,
        "confidence_threshold": CONFIDENCE_AUTO_PASS_THRESHOLD,
        "current": current,
        "history": [
            {
                "version": h["version"],
                "cut_version": h["cut_version"],
                "kind": h["kind"],
                "analysis": h["analysis"],
                "restored_from": h["restored_from"],
                "created_at": h["created_at"],
            }
            for h in history[:20]
        ],
        "suggest_job": (
            {"id": pending_job.id, "status": pending_job.status, "progress": pending_job.progress}
            if pending_job
            else None
        ),
        "taxonomy": public_taxonomy(),
    }


@router.post("")
def save(source_id: int, payload: V1SaveRequest, db: DB, user: Reader):
    source, revision = _scope(db, user, source_id)
    if revision.version != payload.cut_version:
        raise HTTPException(409, "切点已更新，请刷新后再保存框架")
    info = source.stream_info or {}
    brand = db.get(Brand, source.brand_id)
    spu = db.get(BrandSpu, source.spu_id)

    try:
        validated = V1AnalysisResult(
            brand_name=brand.name if brand else "",
            spu_name=spu.name if spu else "",
            fps=float(info["fps"]),
            frame_count=int(info["frame_count"]),
            duration_sec=round(int(info["frame_count"]) / float(info["fps"]), 3),
            frameworks=[fw.model_dump() for fw in payload.frameworks],
            shots=[s.model_dump() for s in payload.shots],
        )
    except Exception as exc:
        raise HTTPException(422, f"框架结构校验失败：{exc}") from exc

    data = visual_dedup.annotate_payload_visual_groups(db, source, revision, validated.model_dump())
    validated = V1AnalysisResult.model_validate(data)
    if payload.confirm:
        # When user explicitly confirms, mark reviewed items as clean and silently harvest face samples
        data["auto_passed"] = True
        data["summary"]["confirmed_by_human"] = True
        try:
            src_file = media_path(source.storage_key)
            if src_file.is_file():
                for fw in validated.frameworks:
                    if fw.persona and fw.persona != "通用主体":
                        persona_registry.harvest_face_sample_if_matched(
                            db, source.brand_id, fw.persona, src_file, fw.start_frame, fw.end_frame,
                        )
        except Exception:
            pass

    ver = _next_version(db, source.id, user.id)
    kind = "confirmed" if payload.confirm else "draft"
    db.add(Review(
        source_id=source.id,
        user_id=user.id,
        version=ver,
        revision_id=revision.id,
        kind=kind,
        analysis=payload.analysis,
        restored_from=None,
        payload=data,
        created_at=utcnow_naive(),
    ))
    source.stream_info = dict(info, v1_summary=data["summary"])
    db.flush()
    asset_count = 0
    if source.destination == "material":
        # Check if any replaceable interval lacks a clean silent edition yet
        existing_clean = _existing_clean_segments(db, source.id, revision.version)
        if _needs_clean_job(validated, existing_clean):
            db.add(ClipJob(
                source_id=source.id,
                revision_id=revision.id,
                created_by=user.id,
                kind="catalog_v1",
                status="queued",
                progress=0,
            ))
        else:
            asset_count = catalog_v1.sync_source_assets(
                db, source, revision, validated, clean_segments=existing_clean,
            )
    db.commit()
    return {
        "version": ver,
        "kind": kind,
        "summary": data["summary"],
        "asset_count": asset_count,
    }


@router.post("/suggest")
def suggest(source_id: int, payload: V1SuggestRequest, db: DB, user: Reader):
    source, revision = _scope(db, user, source_id)
    if revision.version != payload.cut_version:
        raise HTTPException(409, "切点已更新，请刷新后重试")
    existing = db.scalar(
        select(ClipJob)
        .where(
            ClipJob.source_id == source_id,
            ClipJob.kind == "framework_suggest",
            ClipJob.status.in_(("queued", "processing")),
        )
        .order_by(ClipJob.id.desc())
        .limit(1)
    )
    if existing:
        return {"job_id": existing.id, "status": existing.status, "progress": existing.progress}
    job = ClipJob(
        source_id=source_id,
        revision_id=revision.id,
        created_by=user.id,
        kind="framework_suggest",
        status="queued",
        progress=0,
    )
    db.add(job)
    db.commit()
    return {"job_id": job.id, "status": job.status, "progress": job.progress}


@router.post("/restore")
def restore(source_id: int, payload: V1RestoreRequest, db: DB, user: Reader):
    source, revision = _scope(db, user, source_id)
    old = db.scalar(
        select(Review)
        .where(Review.source_id == source_id, Review.version == payload.restore)
        .order_by(Review.created_at.desc())
        .limit(1)
    )
    if not old:
        raise HTTPException(404, "找不到该历史框架版本")
    ver = _next_version(db, source.id, user.id)
    db.add(Review(
        source_id=source.id,
        user_id=user.id,
        version=ver,
        revision_id=revision.id,
        kind="draft",
        restored_from=old.version,
        payload=old.payload,
        created_at=utcnow_naive(),
    ))
    db.flush()
    if source.destination == "material" and isinstance(old.payload, dict) and str(old.payload.get("schema_version") or "").startswith("1."):
        try:
            annotated = visual_dedup.annotate_payload_visual_groups(db, source, revision, old.payload)
            validated = V1AnalysisResult.model_validate(annotated)
            existing_clean = _existing_clean_segments(db, source.id, revision.version)
            if _needs_clean_job(validated, existing_clean):
                db.add(ClipJob(
                    source_id=source.id,
                    revision_id=revision.id,
                    created_by=user.id,
                    kind="catalog_v1",
                    status="queued",
                    progress=0,
                ))
            else:
                catalog_v1.sync_source_assets(db, source, revision, validated, clean_segments=existing_clean)
        except Exception:
            pass
    db.commit()
    return {"version": ver, "kind": "draft"}


def _existing_clean_segments(db, source_id: int, cut_version: int) -> list[dict]:
    from app.models import ClipLibraryMedia
    prefix = f"CleanV1/{source_id}/v{cut_version}/"
    rows = db.scalars(
        select(ClipLibraryMedia).where(
            ClipLibraryMedia.source_id == source_id,
            ClipLibraryMedia.storage_key.like(f"{prefix}%"),
        )
    ).all()
    return [
        {
            "start_frame": r.start_frame,
            "end_frame": r.end_frame,
            "storage_key": r.storage_key,
            "stamp": r.stamp,
            "engine": "mediakit-erase-pro-v5",
        }
        for r in rows
    ]


def _needs_clean_job(result: V1AnalysisResult, existing_clean: list[dict]) -> bool:
    for fw in result.frameworks:
        for g in fw.groups:
            if g.replace_policy in ("FREE", "GROUP_ONLY"):
                if not any(s["start_frame"] <= g.start_frame and g.end_frame <= s["end_frame"] for s in existing_clean):
                    return True
            else:
                for ix in g.shot_indices:
                    shot = next((s for s in result.shots if s.index == ix), None)
                    if shot and shot.replace_policy in ("FREE", "GROUP_ONLY"):
                        if not any(s["start_frame"] <= shot.start_frame and shot.end_frame <= s["end_frame"] for s in existing_clean):
                            return True
    return False
