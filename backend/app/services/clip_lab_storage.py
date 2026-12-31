"""Keep source filenames as metadata only. All paths below the media root are server assigned."""

from __future__ import annotations

import hashlib
import json
import logging
import os
import shutil
from pathlib import Path
from uuid import uuid4

from fastapi import HTTPException, UploadFile
from sqlalchemy import select, update
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from app.config import settings
from app.models import (
    ClipJob,
    ClipLibraryImport,
    ClipRevision,
    ClipSource,
    ClipUpload,
    User,
    utcnow_naive,
)
from app.schemas.clip_lab import ClipUploaded, ClipUploadOut

CHUNK_SIZE = 4 * 1024 * 1024
logger = logging.getLogger(__name__)


def media_path(relative: str) -> Path:
    root = Path(settings.CLIP_MEDIA_ROOT).resolve()
    path = (root / relative).resolve()
    if not path.is_relative_to(root) or path == root:
        raise ValueError("无效媒体路径")
    return path


def read_times(work_key: str) -> list[float]:
    with (media_path(work_key) / "index.json").open(encoding="utf-8") as file:
        return json.load(file)["frame_times_ms"]


def _upload_dir(upload: ClipUpload) -> Path:
    return media_path(f"Cache/uploads/{upload.upload_key}")


def _parts_count(upload: ClipUpload) -> int:
    return (upload.size_bytes + CHUNK_SIZE - 1) // CHUNK_SIZE


def describe_upload(upload: ClipUpload) -> ClipUploadOut:
    if upload.source_id:
        received = list(range(_parts_count(upload)))
    else:
        received = sorted(
            int(p.stem) for p in _upload_dir(upload).glob("*.part") if p.stem.isdecimal()
        )
    return ClipUploadOut(upload_id=upload.id, chunk_size=CHUNK_SIZE, received=received)


def write_part(upload: ClipUpload, part: int, file: UploadFile) -> None:
    if upload.source_id is not None:
        raise HTTPException(409, "上传已经完成")
    if not 0 <= part < _parts_count(upload):
        raise HTTPException(400, "视频上传进度异常，请重新上传")
    expected = min(CHUNK_SIZE, upload.size_bytes - part * CHUNK_SIZE)
    data = file.file.read(expected + 1)
    if len(data) != expected:
        raise HTTPException(400, "部分视频数据上传不完整，请重新上传")
    folder = _upload_dir(upload)
    dest = folder / f"{part}.part"
    tmp = folder / f"{uuid4().hex}.tmp"
    try:
        folder.mkdir(parents=True, exist_ok=True)
        tmp.write_bytes(data)
        try:
            # Publish complete bytes atomically. A retransmission cannot change an existing part.
            if os.name == "nt":
                tmp.rename(dest)  # Windows raises FileExistsError, including on exFAT.
            else:
                os.link(tmp, dest)
        except FileExistsError:
            if dest.read_bytes() != data:
                raise HTTPException(409, "当前文件与已上传的内容不一致，请重新选择原文件")
    except OSError as exc:
        raise HTTPException(507, "无法保存上传的视频，请联系管理员检查存储空间和权限") from exc
    finally:
        tmp.unlink(missing_ok=True)


def clear_parts(upload: ClipUpload, *, expired: bool = False) -> None:
    folder = _upload_dir(upload)
    try:
        if folder.is_dir():
            for path in folder.glob("*.part"):
                if path.stem.isdecimal():
                    path.unlink(missing_ok=True)
            if expired:
                for path in folder.glob("*.tmp"):
                    if len(path.stem) == 32:
                        path.unlink(missing_ok=True)
            folder.rmdir()
    except OSError:
        logger.warning("未能清理上传缓存 %s", upload.id, exc_info=True)


def _merge(upload: ClipUpload, target: Path) -> str:
    folder = _upload_dir(upload)
    digest = hashlib.sha256()
    target.parent.mkdir(parents=True, exist_ok=True)
    if shutil.disk_usage(target.parent).free < upload.size_bytes:
        raise HTTPException(507, "没有足够空间合并原片，请释放空间后重试")
    with target.open("xb") as out:
        for n in range(_parts_count(upload)):
            part = folder / f"{n}.part"
            try:
                with part.open("rb") as stream:
                    data = stream.read(CHUNK_SIZE + 1)
            except FileNotFoundError as exc:
                raise HTTPException(409, "视频上传不完整，请继续上传") from exc
            if len(data) != min(CHUNK_SIZE, upload.size_bytes - n * CHUNK_SIZE):
                raise HTTPException(409, "部分视频数据上传失败，请重新上传")
            digest.update(data)
            out.write(data)
        out.flush()
        os.fsync(out.fileno())
    return digest.hexdigest()


def _creator_display_name(db: Session, user_id: int | None) -> str:
    if user_id is None:
        return "系统"
    user = db.get(User, user_id)
    if user is None:
        return "未知用户"
    return (user.display_name or user.username or "未知用户").strip()


def _build_uploaded(
    db: Session,
    source: ClipSource | None,
    *,
    source_id: int,
    duplicate: bool,
    restored: bool = False,
) -> ClipUploaded:
    if duplicate and source is not None:
        return ClipUploaded(
            source_id=source.id,
            duplicate=True,
            existing_name=source.original_name,
            existing_creator_name=_creator_display_name(db, source.created_by),
            existing_created_at=source.created_at,
            restored=False,
        )
    return ClipUploaded(source_id=source_id, duplicate=duplicate, restored=restored)


def finish_upload(db: Session, upload: ClipUpload) -> ClipUploaded:
    if upload.source_id is not None:
        existing_src = db.get(ClipSource, upload.source_id)
        return _build_uploaded(db, existing_src, source_id=upload.source_id, duplicate=upload.duplicate)
    # Only a complete, checked file can move from upload cache into Originals.
    key = f"Originals/{upload.brand_id}/{upload.spu_id}/{uuid4().hex}.video"
    target = media_path(key)
    staged = _upload_dir(upload) / f"{uuid4().hex}.tmp"
    db.commit()  # No database locks while streaming potentially large files.
    try:
        sha = _merge(upload, staged)
        existing = (
            select(ClipSource)
            .where(
                ClipSource.spu_id == upload.spu_id,
                ClipSource.content_sha256 == sha,
                ClipSource.destination.in_(
                    ("benchmark", "legacy") if upload.destination == "benchmark" else ("material",)
                ),
            )
            .execution_options(include_deleted=True)
        )
        source = db.scalar(existing)
        duplicate = False
        restored = False
        needs_file_write = False
        write_target = target
        if not source:
            source = ClipSource(
                destination=upload.destination,
                platform_code=(getattr(upload, "platform_code", None) or "kuaishou"),
                brand_id=upload.brand_id,
                spu_id=upload.spu_id,
                original_name=upload.original_name,
                content_sha256=sha,
                storage_key=key,
                size_bytes=upload.size_bytes,
                created_by=upload.created_by,
            )
            db.add(source)
            try:
                db.flush()
            except IntegrityError:
                db.rollback()
                source = db.scalar(existing)
                if source is None:
                    raise HTTPException(409, "原片已归档，请先恢复历史成片")
                duplicate = True
            else:
                db.add(ClipJob(source_id=source.id, kind="analyze", created_by=upload.created_by))
                needs_file_write = True
                write_target = target
        elif source.deleted_at is not None:
            # Case A: Soft-deleted source -> restore and queue fresh analysis if not already running.
            source.deleted_at = None
            source.deleted_by = None
            source.removed_at = None
            source.original_name = upload.original_name
            source.created_by = upload.created_by
            source.created_at = utcnow_naive()
            source.size_bytes = upload.size_bytes
            active_analyze = db.scalar(
                select(ClipJob.id).where(
                    ClipJob.source_id == source.id,
                    ClipJob.kind == "analyze",
                    ClipJob.status.in_(("queued", "processing")),
                ).limit(1)
            )
            if active_analyze is None:
                db.add(ClipJob(
                    source_id=source.id,
                    kind="analyze",
                    status="queued",
                    created_by=upload.created_by,
                ))
            restored = True
            write_target = media_path(source.storage_key)
            needs_file_write = not write_target.is_file()
        elif source.removed_at is not None:
            # Case B: Removed/hidden source -> restore and requeue if never analyzed or cancelled.
            source.removed_at = None
            source.original_name = upload.original_name
            source.created_by = upload.created_by
            source.created_at = utcnow_naive()
            latest_job = db.scalar(
                select(ClipJob)
                .where(ClipJob.source_id == source.id, ClipJob.kind == "analyze")
                .order_by(ClipJob.id.desc())
                .limit(1)
            )
            if latest_job is None:
                db.add(ClipJob(
                    source_id=source.id,
                    kind="analyze",
                    status="queued",
                    created_by=upload.created_by,
                ))
            elif latest_job.status == "cancelled":
                latest_job.status = "queued"
                latest_job.lease_until = None
                latest_job.progress = 0
                latest_job.error = None
                latest_job.created_by = upload.created_by
            restored = True
            write_target = media_path(source.storage_key)
            needs_file_write = not write_target.is_file()
        else:
            # Case C: Visible source -> auto-recover only if its latest stage was cancelled.
            latest_rev = db.scalar(
                select(ClipRevision)
                .where(ClipRevision.source_id == source.id, ClipRevision.version == source.version)
                .limit(1)
            )
            imp = (
                db.scalar(
                    select(ClipLibraryImport)
                    .where(
                        ClipLibraryImport.source_id == source.id,
                        ClipLibraryImport.revision_id == latest_rev.id,
                    )
                    .limit(1)
                )
                if latest_rev is not None
                else None
            )
            if imp is not None and imp.status == "cancelled":
                imp.status = "queued"
                imp.lease_until = None
                imp.progress = 0
                imp.errors = []
                active_cat = db.scalar(
                    select(ClipJob.id).where(
                        ClipJob.source_id == source.id,
                        ClipJob.revision_id == imp.revision_id,
                        ClipJob.kind == "catalog_v1",
                        ClipJob.status.in_(("queued", "processing")),
                    ).limit(1)
                )
                if active_cat is None:
                    db.add(ClipJob(
                        source_id=source.id,
                        revision_id=imp.revision_id,
                        kind="catalog_v1",
                        status="queued",
                        progress=0,
                        created_by=upload.created_by,
                    ))
                source.original_name = upload.original_name
                source.created_by = upload.created_by
                source.created_at = utcnow_naive()
                restored = True
                write_target = media_path(source.storage_key)
                needs_file_write = not write_target.is_file()
            else:
                latest_job = db.scalar(
                    select(ClipJob)
                    .where(ClipJob.source_id == source.id, ClipJob.kind == "analyze")
                    .order_by(ClipJob.id.desc())
                    .limit(1)
                )
                if latest_job is not None and latest_job.status == "cancelled":
                    latest_job.status = "queued"
                    latest_job.lease_until = None
                    latest_job.progress = 0
                    latest_job.error = None
                    latest_job.created_by = upload.created_by
                    source.original_name = upload.original_name
                    source.created_by = upload.created_by
                    source.created_at = utcnow_naive()
                    restored = True
                    write_target = media_path(source.storage_key)
                    needs_file_write = not write_target.is_file()
                else:
                    duplicate = True

        updated = db.execute(
            update(ClipUpload)
            .where(ClipUpload.id == upload.id, ClipUpload.source_id.is_(None))
            .values(source_id=source.id, duplicate=duplicate)
        )
        if not updated.rowcount:
            db.rollback()
            db.refresh(upload)
            if upload.source_id is None:
                raise HTTPException(409, "上传状态已变更，请重新查询")
            return _build_uploaded(
                db,
                db.get(ClipSource, upload.source_id),
                source_id=upload.source_id,
                duplicate=upload.duplicate,
            )
        if needs_file_write:
            write_target.parent.mkdir(parents=True, exist_ok=True)
            staged.replace(write_target)
        else:
            staged.unlink(missing_ok=True)
        db.commit()
        clear_parts(upload)
        return _build_uploaded(db, source, source_id=source.id, duplicate=duplicate, restored=restored)
    except OSError as exc:
        raise HTTPException(507, "原片归档失败，请检查媒体存储路径和可用空间") from exc
    finally:
        staged.unlink(missing_ok=True)


def purge_abandoned_uploads(db: Session) -> None:
    abandoned = list(
        db.scalars(
            select(ClipUpload)
            .where(ClipUpload.expires_at < utcnow_naive(), ClipUpload.source_id.is_(None))
            .limit(100)
        )
    )
    for upload in abandoned:
        clear_parts(upload, expired=True)
        db.delete(upload)
    db.commit()
