"""One server-side selection for preview, export and subsequent downloads."""
from contextlib import contextmanager
from datetime import timedelta, timezone
from pathlib import Path

from fastapi import APIRouter, HTTPException, Query
from fastapi.responses import FileResponse
from sqlalchemy import select
from sqlalchemy.dialects.mysql import insert as mysql_insert
from sqlalchemy.dialects.sqlite import insert as sqlite_insert

from app.api.v1.clip_lab import DB, PRIVATE_MEDIA, Exporter, Reader, _one
from app.config import settings
from app.core.rbac import user_has_permissions
from app.models import ClipJob, ClipOutputUsage
from app.models.clip_studio import ClipLocks, ClipOutput
from app.schemas.clip_remix import RemixJob, RemixPlan, RemixRequest
from app.services import clip_download, clip_engine, clip_library, clip_library_media, clip_remix as remix
from app.services.clip_feedback import display_error
from app.services.clip_lab_storage import media_path

router = APIRouter(prefix="/clip-lab", tags=["原片换画面"])


def _developer(user):
    return settings.CLIP_LAB_DEV and user_has_permissions(user, ("clip_lab:annotate",))


@contextmanager
def _checked():
    try:
        yield
    except (OSError, KeyError, IndexError, TypeError, ValueError, clip_engine.ClipEngineError):
        raise HTTPException(409, remix.STALE) from None


def _require_script(db, source):
    if not settings.CLIP_SCRIPTS or not source.stream_info.get("has_audio"):
        return
    if source.work_key and (media_path(source.work_key) / "speech_cues.json").is_file():
        return
    from app.models import ClipRevision
    from app.services.v1_engine import catalog_v1
    rev = db.scalar(select(ClipRevision).filter_by(source_id=source.id, version=source.version))
    if rev and catalog_v1.latest_v1_payload(db, source.id, rev.id) is not None:
        return
    status = db.scalar(select(ClipJob.status).filter_by(source_id=source.id, kind="script")
                       .order_by(ClipJob.id.desc()).limit(1))
    if status == "failed":
        raise HTTPException(409, "口播稿识别失败，请在原料校对中重试识别")
    if status != "ready":
        raise HTTPException(409, "口播稿尚未准备好，请在识别完成后生成")


def _plan(db, user, source_id, trial):
    source = _one(db, user, source_id, ready=True)[0]
    if source.removed_at:
        raise HTTPException(409, "原片已从原片库删除")
    if trial and not _developer(user):
        raise HTTPException(403, "带原字幕的试配仅供开发核对")
    with _checked():
        inputs = remix.Inputs(db, source)
        lock = db.get(ClipLocks, (user.id, source_id))
        unlocked = lock and lock.opening_unlocked and not any(i["frames"][0] == 0 for i in lock.items)
        return inputs, remix.build(inputs, trial, keep_opening=not unlocked)


@router.get("/sources/{source_id}/remix")
def match_source(source_id: int, db: DB, user: Reader, trial: bool = False) -> RemixPlan:
    return _plan(db, user, source_id, trial)[1]


def _status(db, job):
    exported = db.scalar(select(ClipOutputUsage.output_id).where(
        ClipOutputUsage.output_id == job.id).limit(1)) is not None
    return RemixJob(id=job.id, status=job.status, progress=job.progress, error=display_error(job.error),
                    plan=job.result["plan"], exported=exported, frame_count=job.result.get("frame_count"))


@router.post("/sources/{source_id}/remix")
def create(source_id: int, payload: RemixRequest, db: DB, user: Exporter) -> RemixJob:
    inputs, plan = _plan(db, user, source_id, payload.trial)
    _require_script(db, inputs.main.source)
    if plan.token != payload.token:
        raise HTTPException(409, remix.STALE)
    starts = set(payload.starts)
    if len(starts) != len(payload.starts) or not starts <= {r.start_frame for r in plan.positions if r.replacement}:
        raise HTTPException(400, "请选择当前方案中可替换的位置")
    for row in plan.positions:
        if row.replacement and row.start_frame not in starts:
            row.replacement = None
            row.reason = "已选择保留原画面"
    remix.summarize(plan)
    with _checked():
        snapshot = inputs.freeze(plan)
    job = ClipJob(source_id=source_id, revision_id=inputs.main.revision.id, kind="remix", created_by=user.id,
                  result={"plan": plan.model_dump(), "inputs": snapshot})
    db.add(job)
    db.commit()
    return _status(db, job)


def _job(db, user, job_id):
    job = db.get(ClipJob, job_id)
    if not job or job.kind != "remix" or not _visible(db, user, job):
        raise HTTPException(404, "找不到该替换任务")
    _one(db, user, job.source_id, ready=True)
    return job


def _visible(db, user, job):
    if job.result.get("studio"):
        out = db.get(ClipOutput, job.id)
        return out and not out.deleted_at and (not out.trial or settings.CLIP_LAB_DEV)
    return not job.result["plan"]["trial"] or _developer(user)


@router.get("/sources/{source_id}/remixes")
def recent(source_id: int, db: DB, user: Reader, details: bool = False) -> list[int] | list[dict]:
    source = _one(db, user, source_id, ready=True)[0]
    stmt = select(ClipJob).filter_by(source_id=source.id, kind="remix").order_by(ClipJob.id.desc())
    if not details:
        return [job.id for job in db.scalars(stmt.limit(20)) if _visible(db, user, job)]
    # The picker links to playable movies, never queued tasks or failed attempts.
    items = []
    for job in db.scalars(stmt.filter_by(status="ready").limit(20)):
        if not _visible(db, user, job):
            continue
        out = db.get(ClipOutput, job.id)
        created = job.created_at.replace(tzinfo=timezone.utc).astimezone(timezone(timedelta(hours=8)))
        changes = [row for row in job.result["plan"]["positions"] if row["replacement"]]
        description = "多镜试片" if len(changes) > 1 else "历史试片"
        if len(changes) == 1:
            first, last = changes[0]["first_shot"], changes[0]["last_shot"]
            description = f"第 {first} 镜试片" if first == last else f"第 {first}～{last} 镜试片"
        items.append(dict(id=job.id, filename=out.filename if out else None, description=description,
                          created=(out.submitted if out else created).strftime("%m月%d日 %H:%M:%S")))
    return items


RESUMABLE_DOWNLOAD_HEADERS = {"Cache-Control": "private, no-cache"}


def _ticket_file_payload(path: Path) -> dict:
    resolved = path.resolve()
    root = media_path(".").resolve()
    if resolved.is_relative_to(root):
        return {"rel_path": resolved.relative_to(root).as_posix()}
    return {"path": str(resolved)}


def _resolve_ticket_file(data: dict) -> Path | None:
    if rel_path := data.get("rel_path"):
        root = media_path(".").resolve()
        candidate = media_path(str(rel_path)).resolve()
        if not candidate.is_relative_to(root):
            return None
        return candidate if candidate.is_file() else None
    if raw_path := data.get("path"):
        candidate = Path(str(raw_path)).resolve()
        return candidate if candidate.is_file() else None
    return None


@router.get("/remixes/download")
def download_by_ticket(ticket: str = Query(..., min_length=16)) -> FileResponse:
    data = clip_download.get_ticket(ticket)
    if not data or data.get("kind") != "single":
        raise HTTPException(404, "下载链接已失效，请重新点击下载")
    path = _resolve_ticket_file(data)
    if not path:
        raise HTTPException(404, "成片文件已不存在，请刷新后重试")
    filename = str(data.get("filename") or path.name)
    return FileResponse(
        path,
        media_type="video/mp4",
        headers={
            **RESUMABLE_DOWNLOAD_HEADERS,
            "Content-Disposition": clip_download.content_disposition(filename, "remix_output.mp4"),
        },
    )


@router.get("/remixes/{job_id}")
def status(job_id: int, db: DB, user: Reader) -> RemixJob:
    job = _job(db, user, job_id)
    if job.status == "ready" and not job.result.get("studio") and not job.result["plan"]["trial"]:
        with _checked():
            remix.validate(db, job)
    return _status(db, job)


def _file(db, user, job_id, filename):
    job = _job(db, user, job_id)
    if job.status != "ready":
        raise HTTPException(409, "替换视频尚未生成成功")
    with _checked():
        # A sealed comparison survives a later clean edition replacing the catalogue
        # entry. Legacy formal exports still require live validation before credit.
        plan = (RemixPlan.model_validate(job.result["plan"]) if job.result.get("studio") or job.result["plan"]["trial"]
                else remix.validate(db, job)[1])
        path = media_path(job.result["folder"] + "/" + filename)
        if (path.parent.parent != media_path(f"Remixes/{job.id}")
                or clip_library_media.stamp(path) != job.result["files"][filename]):
            raise HTTPException(409, "成片文件缺失或已变更，请重新生成")
    return path, plan


@router.get("/remixes/{job_id}/preview")
def preview(job_id: int, db: DB, user: Reader) -> FileResponse:
    path, _ = _file(db, user, job_id, "preview.mp4")
    return FileResponse(path, media_type="video/mp4", headers=PRIVATE_MEDIA)


def _prepare_single_export(db, user, job_id: int) -> tuple[Path, str]:
    path, plan = _file(db, user, job_id, "movie.mp4")
    if output := db.get(ClipOutput, job_id):
        return path, output.filename
    if not plan.trial:
        rows = [dict(output_id=job_id, start_frame=r.start_frame, asset_id=r.replacement.asset_id)
                for r in plan.positions if r.replacement]
        if db.get_bind().dialect.name == "sqlite":
            stmt = sqlite_insert(ClipOutputUsage).values(rows).on_conflict_do_nothing()
        else:
            stmt = mysql_insert(ClipOutputUsage).values(rows).on_duplicate_key_update(
                asset_id=ClipOutputUsage.asset_id)
        db.execute(stmt)
        db.commit()
    prefix = clip_library.prefix_for(Path(plan.original_name).stem)
    tag = "带原字幕开发对照" if plan.trial else "换画面"
    return path, f"{prefix}_{tag}_{job_id}.mp4"


@router.post("/remixes/{job_id}/export-ticket")
def export_ticket(job_id: int, db: DB, user: Exporter) -> dict:
    path, filename = _prepare_single_export(db, user, job_id)
    token = clip_download.issue_ticket(
        {
            "kind": "single",
            "user_id": user.id,
            **_ticket_file_payload(path),
            "filename": filename,
        },
        ttl_seconds=clip_download.DEFAULT_TICKET_TTL_SECONDS,
    )
    return {
        "url": f"/api/v1/clip-lab/remixes/download?ticket={token}",
        "filename": filename,
        "size_bytes": path.stat().st_size,
    }


@router.post("/remixes/{job_id}/exports")
def export(job_id: int, db: DB, user: Exporter) -> FileResponse:
    path, filename = _prepare_single_export(db, user, job_id)
    return FileResponse(path, media_type="video/mp4", headers=PRIVATE_MEDIA, filename=filename)
