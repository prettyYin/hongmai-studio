"""Safe, reference-checked physical disk cleanup for Clip Lab media files.

All paths are strictly validated against settings.CLIP_MEDIA_ROOT via media_path().
Filesystem deletions MUST run after db.commit() and swallow OSError with warning
logs so a locked Windows file never corrupts a committed DB state.
"""

from __future__ import annotations

import logging
import shutil
from pathlib import Path
from typing import Iterable

from sqlalchemy import select
from sqlalchemy.orm import Session

from app.config import settings
from app.models import (
    ClipAsset,
    ClipJob,
    ClipLibraryImport,
    ClipSource,
)
from app.models.clip_studio import ClipOutput, ClipPlacement
from app.services.clip_lab_storage import media_path

logger = logging.getLogger(__name__)


def _new_stats() -> dict:
    return {"files_removed": 0, "bytes_freed": 0, "removed_paths": [], "skipped_paths": []}


def _merge_stats(target: dict, extra: dict) -> dict:
    target["files_removed"] += extra.get("files_removed", 0)
    target["bytes_freed"] += extra.get("bytes_freed", 0)
    target["removed_paths"].extend(extra.get("removed_paths", []))
    target["skipped_paths"].extend(extra.get("skipped_paths", []))
    return target


def _safe_media_root() -> Path:
    return Path(settings.CLIP_MEDIA_ROOT).resolve()


def _count_path_bytes(path: Path) -> tuple[int, int]:
    """Return (file_count, total_bytes) for a file or directory."""
    if not path.exists():
        return 0, 0
    if path.is_file() or path.is_symlink():
        try:
            return 1, path.stat().st_size
        except OSError:
            return 0, 0
    count = 0
    total = 0
    for child in path.rglob("*"):
        if child.is_file() or child.is_symlink():
            try:
                total += child.stat().st_size
                count += 1
            except OSError:
                continue
    return count, total


def _remove_file(relative: str, stats: dict) -> None:
    if not relative:
        return
    try:
        root = _safe_media_root()
        target = media_path(relative)
        if not target.is_relative_to(root) or target == root:
            stats["skipped_paths"].append(relative)
            return
        if not target.exists():
            return
        size = 0
        try:
            size = target.stat().st_size
        except OSError:
            pass
        target.unlink(missing_ok=True)
        stats["files_removed"] += 1
        stats["bytes_freed"] += size
        stats["removed_paths"].append(relative)
    except (ValueError, OSError) as exc:
        logger.warning("Failed to remove media file %s: %s", relative, exc)
        stats["skipped_paths"].append(relative)


def _remove_dir(relative: str, stats: dict) -> None:
    if not relative:
        return
    try:
        root = _safe_media_root()
        target = media_path(relative)
        if not target.is_relative_to(root) or target == root:
            stats["skipped_paths"].append(relative)
            return
        if not target.exists():
            return
        if not target.is_dir():
            _remove_file(relative, stats)
            return
        count, size = _count_path_bytes(target)
        shutil.rmtree(target, ignore_errors=False)
        stats["files_removed"] += count
        stats["bytes_freed"] += size
        stats["removed_paths"].append(relative)
    except (ValueError, OSError) as exc:
        logger.warning("Failed to remove media directory %s: %s", relative, exc)
        stats["skipped_paths"].append(relative)


def _prune_empty_dir(relative: str) -> None:
    try:
        root = _safe_media_root()
        target = media_path(relative)
        if not target.is_relative_to(root) or target == root or not target.is_dir():
            return
        if not any(target.iterdir()):
            target.rmdir()
    except (ValueError, OSError):
        pass


def purge_asset_cache(asset_id: int) -> dict:
    """Remove per-asset cached clips/thumbnails under Cache/library/{asset_id}."""
    stats = _new_stats()
    if asset_id and asset_id > 0:
        _remove_dir(f"Cache/library/{int(asset_id)}", stats)
    return stats


def purge_output_media(job_id: int, folder: str | None = None) -> dict:
    """Remove rendered output files and empty parent Remixes/{job_id} directory."""
    stats = _new_stats()
    if not job_id or job_id <= 0:
        return stats
    parent_rel = f"Remixes/{int(job_id)}"
    try:
        parent_abs = media_path(parent_rel)
    except ValueError:
        stats["skipped_paths"].append(parent_rel)
        return stats

    if folder:
        try:
            folder_abs = media_path(folder)
        except ValueError:
            stats["skipped_paths"].append(folder)
            return stats
        if folder_abs.parent != parent_abs:
            logger.warning("Skipping suspicious output folder %s for job %s", folder, job_id)
            stats["skipped_paths"].append(folder)
            return stats
        for name in ("movie.mp4", "preview.mp4", "cover.jpg"):
            _remove_file(f"{folder}/{name}", stats)
        _remove_dir(folder, stats)
        _prune_empty_dir(parent_rel)
        return stats

    _remove_dir(parent_rel, stats)
    return stats


def has_active_processing_for_sources(db: Session, source_ids: Iterable[int]) -> set[int]:
    """Return source IDs that are currently in use by any processing job/import/output."""
    ids = {int(sid) for sid in source_ids if sid}
    if not ids:
        return set()

    busy: set[int] = set()
    busy.update(
        int(sid)
        for sid in db.scalars(
            select(ClipJob.source_id).where(
                ClipJob.source_id.in_(ids),
                ClipJob.status == "processing",
            )
        )
        if sid is not None
    )
    busy.update(
        int(sid)
        for sid in db.scalars(
            select(ClipLibraryImport.source_id).where(
                ClipLibraryImport.source_id.in_(ids),
                ClipLibraryImport.status == "processing",
            )
        )
        if sid is not None
    )
    # Any processing remix output referencing an asset owned by these sources.
    busy.update(
        int(sid)
        for sid in db.scalars(
            select(ClipAsset.source_id)
            .join(ClipPlacement, ClipPlacement.asset_id == ClipAsset.id)
            .join(ClipOutput, ClipOutput.job_id == ClipPlacement.output_id)
            .join(ClipJob, ClipJob.id == ClipOutput.job_id)
            .where(
                ClipAsset.source_id.in_(ids),
                ClipJob.status == "processing",
                ClipOutput.deleted_at.is_(None),
            )
        )
        if sid is not None
    )
    return busy


def can_purge_source_media(db: Session, source: ClipSource) -> tuple[bool, str]:
    """Check whether underlying disk files of a ClipSource may be safely purged."""
    if source.id in has_active_processing_for_sources(db, {source.id}):
        return False, "processing"
    if source.destination != "material" and source.removed_at is None and source.deleted_at is None:
        return False, "active_source"
    active_asset = db.scalar(
        select(ClipAsset.id)
        .where(
            ClipAsset.source_id == source.id,
            ClipAsset.active.is_(True),
            ClipAsset.deleted_at.is_(None),
        )
        .limit(1)
    )
    if active_asset is not None:
        return False, "active_assets"
    return True, "ok"


def purge_source_media(
    db: Session,
    source: ClipSource,
    *,
    asset_ids: Iterable[int] | None = None,
) -> dict:
    """Purge per-asset caches and, when unreferenced, all source-level media directories."""
    stats = _new_stats()

    if asset_ids is None:
        target_asset_ids = list(
            db.scalars(
                select(ClipAsset.id)
                .where(
                    ClipAsset.source_id == source.id,
                    (ClipAsset.deleted_at.is_not(None) | ClipAsset.active.is_(False)),
                )
                .execution_options(include_deleted=True)
            )
        )
    else:
        target_asset_ids = [int(aid) for aid in set(asset_ids) if aid]

    for aid in target_asset_ids:
        _merge_stats(stats, purge_asset_cache(aid))

    ok, _reason = can_purge_source_media(db, source)
    if not ok:
        return stats

    if source.storage_key:
        shared = db.scalar(
            select(ClipSource.id)
            .where(
                ClipSource.id != source.id,
                ClipSource.storage_key == source.storage_key,
                ClipSource.deleted_at.is_(None),
                ClipSource.removed_at.is_(None),
            )
            .limit(1)
        )
        if shared is None:
            _remove_file(source.storage_key, stats)

    for rel_dir in (
        f"FrameIndexes/{source.id}",
        f"CleanV1/{source.id}",
        f"Clean/{source.id}",
        f"OriginalSegments/{source.brand_id}/{source.spu_id}/{source.id}",
        f"Cache/remix-speech/{source.id}",
    ):
        _remove_dir(rel_dir, stats)

    return stats
