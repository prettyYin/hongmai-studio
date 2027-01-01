"""Idempotent local backfill for opening cover frames and cut-edge black frames.

Defaults to --dry-run (read-only scan & report). Pass --apply to persist hygiene
metadata into ClipFrameworkRevision.payload["hygiene"] and shrink affected material
ClipAsset bounds (zero VLM token cost). Never modifies Originals/ files.
"""
from __future__ import annotations

import argparse
import json
import os
import sys
from pathlib import Path
from typing import Any

BACKEND_DIR = Path(__file__).resolve().parents[1]
if str(BACKEND_DIR) not in sys.path:
    sys.path.insert(0, str(BACKEND_DIR))

from sqlalchemy import create_engine, select
from sqlalchemy.orm import Session, sessionmaker
from sqlalchemy.orm.attributes import flag_modified

from app.config import settings
from app.models import ClipAsset, ClipFrameworkRevision, ClipRevision, ClipSource
from app.services import clip_media_cleanup
from app.services.v1_engine import frame_hygiene, speech_cues
from app.services.v1_engine.contact_sheets import resolve_sampling_video


def _default_db_url() -> str:
    env_url = os.environ.get("DATABASE_URL", "").strip()
    if env_url:
        return env_url
    mysql_file = BACKEND_DIR / "data" / "clip-lab" / "mysql.txt"
    if mysql_file.is_file():
        for raw in mysql_file.read_text(encoding="utf-8-sig").splitlines():
            line = raw.strip()
            if line and not line.startswith("#"):
                return line
    raise RuntimeError("No database URL found. Provide --db-url or set DATABASE_URL.")


def _default_media_root() -> Path:
    env_root = os.environ.get("CLIP_MEDIA_ROOT", "").strip()
    if env_root:
        return Path(env_root).resolve()
    dev_root = Path(r"E:\HongMaiData-Antigravity")
    if dev_root.is_dir():
        return dev_root.resolve()
    return (BACKEND_DIR / "data" / "clip-media").resolve()


def _latest_fw_rev(db: Session, source_id: int, revision_id: int) -> ClipFrameworkRevision | None:
    rows = list(
        db.scalars(
            select(ClipFrameworkRevision)
            .where(
                ClipFrameworkRevision.source_id == source_id,
                ClipFrameworkRevision.revision_id == revision_id,
            )
            .order_by(ClipFrameworkRevision.version.desc())
        )
    )
    for wanted in ("confirmed", "draft", "analysis"):
        for r in rows:
            if r.kind == wanted and isinstance(r.payload, dict):
                return r
    return rows[0] if rows else None


def _shrink_material_assets(
    db: Session,
    source: ClipSource,
    revision: ClipRevision,
    hygiene: dict[str, Any],
    fps: float,
) -> tuple[int, int, list[int]]:
    """Shrink active material ClipAsset bounds/slices in place; return (shrunk, deactivated, touched_ids)."""
    assets = list(
        db.scalars(
            select(ClipAsset).where(
                ClipAsset.source_id == source.id,
                ClipAsset.revision_id == revision.id,
                ClipAsset.active.is_(True),
                ClipAsset.deleted_at.is_(None),
            )
        )
    )
    if not assets:
        return 0, 0, []

    shrunk = 0
    deactivated = 0
    touched_ids: list[int] = []
    # Process shots first, then groups/frameworks using the same pure shrink helper
    for asset in sorted(assets, key=lambda a: (0 if a.kind == "shot" else 1 if a.kind == "group" else 2, a.start_frame)):
        cleaned = frame_hygiene.clean_shot_bounds(
            asset.start_frame,
            asset.end_frame,
            hygiene,
            apply_opening_cover=True,
        )
        if cleaned is None:
            asset.active = False
            deactivated += 1
            touched_ids.append(asset.id)
            continue
        na, nb = cleaned
        if na == asset.start_frame and nb == asset.end_frame:
            continue
        asset.start_frame = na
        asset.end_frame = nb
        asset.duration_ms = max(1, round((nb - na) * 1000.0 / max(1.0, fps)))
        if asset.slices:
            new_slices = []
            for mid, sa, sb in asset.slices:
                ca = max(int(sa), na)
                cb = min(int(sb), nb)
                if cb > ca:
                    new_slices.append([mid, ca, cb])
            asset.slices = new_slices
        shrunk += 1
        touched_ids.append(asset.id)
    return shrunk, deactivated, touched_ids


def scan_and_backfill(
    db_url: str,
    media_root: Path,
    *,
    apply: bool = False,
    only_source_ids: set[int] | None = None,
    reclean: bool = False,
) -> dict[str, Any]:
    os.environ["CLIP_MEDIA_ROOT"] = str(media_root)
    settings.CLIP_MEDIA_ROOT = str(media_root)
    connect_args = {"check_same_thread": False} if db_url.startswith("sqlite") else {}
    engine = create_engine(db_url, connect_args=connect_args)
    SessionLocal = sessionmaker(bind=engine, autoflush=False, autocommit=False)
    report_items: list[dict[str, Any]] = []
    cache_purge_ids: list[int] = []
    reclean_jobs: list[tuple[int, int]] = []
    totals = {
        "scanned": 0,
        "skipped_no_files": 0,
        "hits": 0,
        "opening_l1_hits": 0,
        "opening_l2_candidates": 0,
        "black_span_sources": 0,
        "black_spans_total": 0,
        "black_cut_count": 0,
        "black_cover_count": 0,
        "full_shot_black_count": 0,
        "assets_shrunk": 0,
        "assets_deactivated": 0,
    }

    try:
        with SessionLocal() as db:
            stmt = (
                select(ClipSource)
                .where(
                    ClipSource.deleted_at.is_(None),
                    ClipSource.removed_at.is_(None),
                    ClipSource.work_key.is_not(None),
                )
                .order_by(ClipSource.id)
            )
            if only_source_ids:
                stmt = stmt.where(ClipSource.id.in_(sorted(only_source_ids)))
            sources = list(db.scalars(stmt))

            for src in sources:
                totals["scanned"] += 1
                rev = db.scalar(
                    select(ClipRevision).where(
                        ClipRevision.source_id == src.id,
                        ClipRevision.version == src.version,
                    )
                )
                if rev is None:
                    totals["skipped_no_files"] += 1
                    continue
                src_path = (media_root / src.storage_key).resolve()
                work_dir = (media_root / src.work_key).resolve()
                index_file = work_dir / "index.json"
                if not src_path.is_file() or not index_file.is_file():
                    totals["skipped_no_files"] += 1
                    continue

                info = json.loads(index_file.read_text(encoding="utf-8"))
                fps = float(info.get("fps") or (src.stream_info or {}).get("fps") or 25.0)
                frame_count = int(info.get("frame_count") or (src.stream_info or {}).get("frame_count") or 0)
                scores = (info.get("detection") or {}).get("scores") or []
                sample_video = resolve_sampling_video(src_path, work_dir, frame_count)
                cues = speech_cues.load_speech_cues(work_dir)

                opening = frame_hygiene.detect_opening_cover(sample_video, scores, fps)
                fast_end = int(opening.get("fast_cover_end_frame") or 0)
                vlm_cand = opening.get("vlm_candidate_frame")

                raw_black = frame_hygiene.detect_edge_black_spans(sample_video, list(rev.cuts or []), frame_count)
                classified_black = frame_hygiene.classify_black_spans_audio(
                    src_path, info, raw_black, speech_cues=cues,
                )

                is_material = src.destination == "material"
                effective_cover_end = fast_end if is_material else 0
                has_hit = bool(fast_end > 0 or vlm_cand or classified_black)
                if not has_hit:
                    continue

                totals["hits"] += 1
                if fast_end > 0:
                    totals["opening_l1_hits"] += 1
                if vlm_cand:
                    totals["opening_l2_candidates"] += 1
                if classified_black:
                    totals["black_span_sources"] += 1
                    totals["black_spans_total"] += len(classified_black)
                    for sp in classified_black:
                        if sp["kind"] == "full_shot_black":
                            totals["full_shot_black_count"] += 1
                        if sp["action"] == "cut":
                            totals["black_cut_count"] += 1
                        else:
                            totals["black_cover_count"] += 1

                hygiene = frame_hygiene.build_hygiene_meta(
                    opening_cover_end_frame=effective_cover_end,
                    opening_cover_method="fast_visual" if effective_cover_end > 0 else None,
                    vlm_candidate_frame=vlm_cand,
                    black_spans=classified_black,
                )
                item = {
                    "source_id": src.id,
                    "destination": src.destination,
                    "original_name": src.original_name,
                    "fps": round(fps, 3),
                    "frame_count": frame_count,
                    "fast_cover_end_frame": fast_end,
                    "fast_cover_ms": round(fast_end * 1000.0 / max(1.0, fps)),
                    "vlm_candidate_frame": vlm_cand,
                    "black_spans": classified_black,
                    "assets_shrunk": 0,
                    "assets_deactivated": 0,
                }

                if apply:
                    fw_rev = _latest_fw_rev(db, src.id, rev.id)
                    if fw_rev is not None and isinstance(fw_rev.payload, dict):
                        new_payload = dict(fw_rev.payload)
                        new_payload["hygiene"] = hygiene
                        fw_rev.payload = new_payload
                        flag_modified(fw_rev, "payload")
                    if is_material and (effective_cover_end > 0 or classified_black):
                        sh, deact, touched = _shrink_material_assets(db, src, rev, hygiene, fps)
                        item["assets_shrunk"] = sh
                        item["assets_deactivated"] = deact
                        totals["assets_shrunk"] += sh
                        totals["assets_deactivated"] += deact
                        cache_purge_ids.extend(touched)
                        if reclean and (sh > 0 or deact > 0):
                            reclean_jobs.append((src.id, rev.id))

                report_items.append(item)

            if apply:
                db.commit()
    finally:
        engine.dispose()

    if apply and cache_purge_ids:
        for aid in sorted(set(cache_purge_ids)):
            clip_media_cleanup.purge_asset_cache(aid)

    return {
        "mode": "APPLY" if apply else "DRY-RUN",
        "totals": totals,
        "items": report_items,
        "reclean_candidates": reclean_jobs,
    }


def _print_report(report: dict[str, Any]) -> None:
    t = report["totals"]
    print(f"=== Frame Hygiene Backfill ({report['mode']}) ===")
    print(
        f"Scanned={t['scanned']}  SkippedNoFiles={t['skipped_no_files']}  Hits={t['hits']}  "
        f"OpeningL1={t['opening_l1_hits']}  OpeningL2Cand={t['opening_l2_candidates']}  "
        f"BlackSources={t['black_span_sources']}  BlackSpans={t['black_spans_total']} "
        f"(full={t['full_shot_black_count']}, cut={t['black_cut_count']}, cover={t['black_cover_count']})"
    )
    if report["mode"] == "APPLY":
        print(f"AssetsShrunk={t['assets_shrunk']}  AssetsDeactivated={t['assets_deactivated']}")
    print("")
    if not report["items"]:
        print("No sources matched opening cover or cut-edge black-frame rules.")
        return
    for item in report["items"]:
        parts = [f"[{item['destination']}] source#{item['source_id']} {item['original_name']} ({item['frame_count']}f @ {item['fps']}fps)"]
        if item["fast_cover_end_frame"] > 0:
            note = "will_trim" if item["destination"] == "material" else "keep_original_only"
            parts.append(f"L1_cover=[0,{item['fast_cover_end_frame']}) {item['fast_cover_ms']}ms ({note})")
        if item["vlm_candidate_frame"]:
            parts.append(f"L2_vlm_cand=f{item['vlm_candidate_frame']}")
        for sp in item["black_spans"]:
            parts.append(
                f"{sp['kind']}[{sp['start_frame']},{sp['end_frame']}) "
                f"{sp['duration_ms']}ms rms={sp['rms_db']}dB action={sp['action']}"
            )
        if report["mode"] == "APPLY" and item["destination"] == "material":
            parts.append(f"shrunk={item['assets_shrunk']} deactivated={item['assets_deactivated']}")
        print("  - " + " | ".join(parts))


def main() -> int:
    parser = argparse.ArgumentParser(description="Scan/backfill opening cover frames and edge black frames.")
    parser.add_argument("--db-url", default="", help="Database URL (auto-detected if omitted).")
    parser.add_argument("--media-root", default="", help="CLIP_MEDIA_ROOT path (auto-detected if omitted).")
    parser.add_argument("--dry-run", action="store_true", help="Report only (default).")
    parser.add_argument("--apply", action="store_true", help="Write hygiene metadata and shrink material assets.")
    parser.add_argument("--reclean", action="store_true", help="Flag affected material sources for cloud reclean.")
    parser.add_argument("--only-source-ids", default="", help="Comma-separated ClipSource IDs to scan.")
    args = parser.parse_args()

    apply = bool(args.apply) and not bool(args.dry_run)
    db_url = args.db_url.strip() or _default_db_url()
    media_root = Path(args.media_root.strip()).resolve() if args.media_root.strip() else _default_media_root()
    only_ids: set[int] | None = None
    if args.only_source_ids.strip():
        only_ids = {int(x.strip()) for x in args.only_source_ids.split(",") if x.strip().isdecimal()}

    if not media_root.is_dir():
        print(f"ERROR: media root does not exist: {media_root}", file=sys.stderr)
        return 1

    report = scan_and_backfill(
        db_url,
        media_root,
        apply=apply,
        only_source_ids=only_ids,
        reclean=bool(args.reclean),
    )
    _print_report(report)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
