"""Original segment helpers (v1.0 compatibility wrapper without Codex heuristics)."""
from __future__ import annotations

from pathlib import Path

from sqlalchemy import select

from app.models import ClipJob
from app.services.clip_lab_storage import media_path


def indices(source, revision) -> dict[int, int]:
    return {frame: i for i, frame in enumerate([0, *revision.cuts, source.stream_info["frame_count"]])}


def latest_group_job(db, source_id: int, *, ready: bool = False):
    return None


def classify(db, source, revision, job=None):
    return [], [], []


def ranges(db, source, revision) -> list:
    return []


def asset_path(source, item) -> Path:
    return media_path(
        f"OriginalSegments/{source.brand_id}/{source.spu_id}/{source.id}/"
        f"{item.kind}_{item.start_frame}_{item.end_frame}.mp4"
    )


def available(source, item) -> bool:
    path = asset_path(source, item)
    return path.is_file() and path.stat().st_size > 0


def enqueue(db, source, revision) -> None:
    """No-op under v1.0 engine; whole frameworks are indexed directly in catalog_v1."""
    return None


def backfill(db) -> None:
    return None


def publish(source, revision, payload, progress) -> dict:
    return {"segments": []}
