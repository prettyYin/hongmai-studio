"""Scan and safely purge orphaned/deleted Clip Lab media files.

Defaults to --dry-run (read-only report). Pass --apply to actually delete files.
Strictly validates every path against the resolved media root and never touches
active sources, active assets, active outputs, or anything referenced by a
currently processing job/import/output.
"""

from __future__ import annotations

import argparse
import os
import shutil
import sys
from pathlib import Path

BACKEND_DIR = Path(__file__).resolve().parents[1]
if str(BACKEND_DIR) not in sys.path:
    sys.path.insert(0, str(BACKEND_DIR))

from sqlalchemy import create_engine, select
from sqlalchemy.orm import Session, sessionmaker

from app.models import (
    ClipAsset,
    ClipJob,
    ClipLibraryImport,
    ClipSource,
)
from app.models.clip_studio import ClipOutput
from app.services.clip_media_cleanup import referenced_custom_storage_keys


def _format_size(num_bytes: int) -> str:
    if num_bytes >= 1024 ** 3:
        return f"{num_bytes / (1024 ** 3):.2f} GB"
    if num_bytes >= 1024 ** 2:
        return f"{num_bytes / (1024 ** 2):.2f} MB"
    if num_bytes >= 1024:
        return f"{num_bytes / 1024:.1f} KB"
    return f"{num_bytes} B"


def _default_db_url() -> str:
    env_url = os.environ.get("DATABASE_URL", "").strip()
    if env_url:
        return env_url
    mysql_file = BACKEND_DIR / "data" / "clip-lab" / "mysql.txt"
    if mysql_file.is_file():
        url = mysql_file.read_text(encoding="utf-8").strip()
        if url:
            return url
    sqlite_file = BACKEND_DIR / "data" / "clip-lab" / "app.db"
    if sqlite_file.is_file():
        return f"sqlite:///{sqlite_file.as_posix()}"
    raise RuntimeError("No database URL found. Provide --db-url or set DATABASE_URL.")


def _default_media_root() -> Path:
    env_root = os.environ.get("CLIP_MEDIA_ROOT", "").strip()
    if env_root:
        return Path(env_root).resolve()
    dev_root = Path(r"E:\HongMaiData-Antigravity")
    if dev_root.is_dir():
        return dev_root.resolve()
    return (BACKEND_DIR / "data" / "clip-media").resolve()


def _dir_stats(path: Path) -> tuple[int, int]:
    if not path.exists():
        return 0, 0
    if path.is_file() or path.is_symlink():
        try:
            return 1, path.stat().st_size
        except OSError:
            return 0, 0
    files = 0
    total = 0
    for child in path.rglob("*"):
        if child.is_file() or child.is_symlink():
            try:
                total += child.stat().st_size
                files += 1
            except OSError:
                continue
    return files, total


def _is_within_root(target: Path, root: Path) -> bool:
    try:
        resolved = target.resolve()
    except OSError:
        return False
    return resolved.is_relative_to(root) and resolved != root


def _collect_plan(
    db: Session,
    media_root: Path,
    *,
    include_stale_indexes: bool = True,
) -> dict[str, list[Path]]:
    categories: dict[str, list[Path]] = {
        "deleted_sources": [],
        "deleted_asset_caches": [],
        "deleted_outputs": [],
        "stale_frame_indexes": [],
        "unreferenced_disk_dirs": [],
    }
    scheduled: set[Path] = set()

    def _add(cat: str, path: Path) -> None:
        if not path.exists() or not _is_within_root(path, media_root):
            return
        resolved = path.resolve()
        if resolved in scheduled:
            return
        scheduled.add(resolved)
        categories[cat].append(resolved)

    sources = list(
        db.scalars(select(ClipSource).execution_options(include_deleted=True))
    )
    active_asset_source_ids = set(
        db.scalars(
            select(ClipAsset.source_id).where(
                ClipAsset.active.is_(True),
                ClipAsset.deleted_at.is_(None),
            )
        )
    )
    busy_source_ids = set(
        db.scalars(
            select(ClipJob.source_id).where(
                ClipJob.source_id.is_not(None),
                ClipJob.status == "processing",
            )
        )
    )
    busy_source_ids.update(
        db.scalars(
            select(ClipLibraryImport.source_id).where(ClipLibraryImport.status == "processing")
        )
    )

    active_source_ids: set[int] = set()
    active_storage_keys: set[str] = set()
    active_work_keys: dict[int, str] = {}
    all_source_ids: set[int] = set()

    for src in sources:
        all_source_ids.add(src.id)
        is_live_source = src.deleted_at is None and src.removed_at is None
        if is_live_source and src.destination != "material":
            keep = True
        elif src.id in active_asset_source_ids:
            keep = True
        elif is_live_source and src.destination == "material":
            keep = True
        elif src.id in busy_source_ids:
            keep = True
        else:
            keep = False

        if keep:
            active_source_ids.add(src.id)
            if src.storage_key:
                active_storage_keys.add(src.storage_key.replace("\\", "/"))
            if src.work_key:
                active_work_keys[src.id] = src.work_key.replace("\\", "/")

    # 1. Deleted/removed unreferenced sources
    for src in sources:
        if src.id in active_source_ids:
            continue
        if src.storage_key and src.storage_key.replace("\\", "/") not in active_storage_keys:
            _add("deleted_sources", media_root / src.storage_key)
        for rel in (
            f"FrameIndexes/{src.id}",
            f"CleanV1/{src.id}",
            f"Clean/{src.id}",
            f"OriginalSegments/{src.brand_id}/{src.spu_id}/{src.id}",
            f"Cache/remix-speech/{src.id}",
        ):
            _add("deleted_sources", media_root / rel)

    # 2. Deleted/inactive asset caches + disk-only asset caches
    live_asset_ids = set(
        db.scalars(
            select(ClipAsset.id).where(
                ClipAsset.active.is_(True),
                ClipAsset.deleted_at.is_(None),
            )
        )
    )
    cache_lib = media_root / "Cache" / "library"
    if cache_lib.is_dir():
        for entry in cache_lib.iterdir():
            if not entry.is_dir() or not entry.name.isdecimal():
                continue
            aid = int(entry.name)
            if aid not in live_asset_ids:
                _add("deleted_asset_caches", entry)

    # 3. Deleted outputs + orphaned Remixes/<job_id>
    live_output_job_ids = set(
        db.scalars(select(ClipOutput.job_id).where(ClipOutput.deleted_at.is_(None)))
    )
    busy_job_ids = set(
        db.scalars(select(ClipJob.id).where(ClipJob.status == "processing"))
    )
    remixes_dir = media_root / "Remixes"
    if remixes_dir.is_dir():
        for entry in remixes_dir.iterdir():
            if not entry.is_dir() or not entry.name.isdecimal():
                continue
            jid = int(entry.name)
            if jid not in live_output_job_ids and jid not in busy_job_ids:
                _add("deleted_outputs", entry)

    # 4. Stale superseded FrameIndexes/<id>/<old_uuid> dirs not matching active source.work_key
    if include_stale_indexes:
        fi_root = media_root / "FrameIndexes"
        if fi_root.is_dir():
            for sid_dir in fi_root.iterdir():
                if not sid_dir.is_dir() or not sid_dir.name.isdecimal():
                    continue
                sid = int(sid_dir.name)
                if sid in busy_source_ids:
                    continue
                if sid not in active_source_ids:
                    if sid not in all_source_ids:
                        _add("unreferenced_disk_dirs", sid_dir)
                    continue
                expected = active_work_keys.get(sid)
                if not expected:
                    continue
                expected_name = Path(expected).name
                for sub in sid_dir.iterdir():
                    if sub.is_dir() and sub.name != expected_name:
                        _add("stale_frame_indexes", sub)

    # 5. Unreferenced disk-only directories for source IDs missing from DB entirely
    for top_name in ("CleanV1", "Clean"):
        top_dir = media_root / top_name
        if not top_dir.is_dir():
            continue
        for entry in top_dir.iterdir():
            if entry.is_dir() and entry.name.isdecimal():
                sid = int(entry.name)
                if sid not in all_source_ids:
                    _add("unreferenced_disk_dirs", entry)

    speech_dir = media_root / "Cache" / "remix-speech"
    if speech_dir.is_dir():
        for entry in speech_dir.iterdir():
            if entry.is_dir() and entry.name.isdecimal():
                sid = int(entry.name)
                if sid not in all_source_ids:
                    _add("unreferenced_disk_dirs", entry)

    originals_dir = media_root / "Originals"
    if originals_dir.is_dir():
        for f in originals_dir.rglob("*.video"):
            if not f.is_file():
                continue
            rel = f.relative_to(media_root).as_posix()
            if rel not in active_storage_keys:
                _add("unreferenced_disk_dirs", f)

    custom_dir = media_root / "Cache" / "custom-slots"
    if custom_dir.is_dir():
        ref_custom = referenced_custom_storage_keys(db)
        for f in custom_dir.rglob("*"):
            if not f.is_file():
                continue
            rel = f.relative_to(media_root).as_posix()
            if rel not in ref_custom:
                _add("unreferenced_disk_dirs", f)

    return categories


def run_cleanup(
    db_url: str,
    media_root: Path,
    *,
    apply: bool = False,
    include_stale_indexes: bool = True,
) -> dict[str, dict[str, int]]:
    connect_args = {"check_same_thread": False} if db_url.startswith("sqlite") else {}
    engine = create_engine(db_url, connect_args=connect_args)
    SessionLocal = sessionmaker(bind=engine, autoflush=False, autocommit=False)
    try:
        with SessionLocal() as db:
            plan = _collect_plan(db, media_root, include_stale_indexes=include_stale_indexes)
    finally:
        engine.dispose()

    summary: dict[str, dict[str, int]] = {}
    for cat, paths in plan.items():
        total_files = 0
        total_bytes = 0
        removed_entries = 0
        skipped_entries = 0
        for target in paths:
            files, size = _dir_stats(target)
            if apply:
                try:
                    if target.is_dir():
                        shutil.rmtree(target, ignore_errors=False)
                    else:
                        target.unlink(missing_ok=True)
                    removed_entries += 1
                    total_files += files
                    total_bytes += size
                except OSError as exc:
                    skipped_entries += 1
                    print(f"[SKIP] {target}: {exc}", file=sys.stderr)
            else:
                removed_entries += 1
                total_files += files
                total_bytes += size
        summary[cat] = {
            "entries": removed_entries,
            "files": total_files,
            "bytes": total_bytes,
            "skipped": skipped_entries,
        }
    return summary


def main() -> int:
    parser = argparse.ArgumentParser(description="Scan/purge orphaned Clip Lab media files.")
    parser.add_argument("--db-url", default="", help="Database URL (auto-detected if omitted).")
    parser.add_argument("--media-root", default="", help="CLIP_MEDIA_ROOT path (auto-detected if omitted).")
    parser.add_argument("--dry-run", action="store_true", help="Report only (default).")
    parser.add_argument("--apply", action="store_true", help="Delete reported orphan media.")
    parser.add_argument(
        "--include-stale-indexes",
        action=argparse.BooleanOptionalAction,
        default=True,
        help="Also clean superseded FrameIndexes/<id>/<old_uuid> directories (default: true).",
    )
    args = parser.parse_args()

    apply = bool(args.apply) and not bool(args.dry_run)
    db_url = args.db_url.strip() or _default_db_url()
    media_root = Path(args.media_root.strip()).resolve() if args.media_root.strip() else _default_media_root()

    if not media_root.is_dir():
        print(f"ERROR: media root does not exist: {media_root}", file=sys.stderr)
        return 1

    mode = "APPLY" if apply else "DRY-RUN"
    print(f"Mode: {mode}")
    print(f"Media root: {media_root}")
    summary = run_cleanup(
        db_url,
        media_root,
        apply=apply,
        include_stale_indexes=args.include_stale_indexes,
    )
    grand_entries = 0
    grand_files = 0
    grand_bytes = 0
    grand_skipped = 0
    for cat, st in summary.items():
        grand_entries += st["entries"]
        grand_files += st["files"]
        grand_bytes += st["bytes"]
        grand_skipped += st["skipped"]
        print(
            f"  {cat:<24} entries={st['entries']:>4}  files={st['files']:>6}  "
            f"size={_format_size(st['bytes']):>10}  skipped={st['skipped']}"
        )
    print(
        f"TOTAL                      entries={grand_entries:>4}  files={grand_files:>6}  "
        f"size={_format_size(grand_bytes):>10}  skipped={grand_skipped}"
    )
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
