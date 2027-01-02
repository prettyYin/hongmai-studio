"""v1.0 剪辑工作台任务调度器。

支持的任务类型：
- `analyze`: 帧索引 + preview.mp4 + cover.jpg -> Stage A 候选切点多模态审核 -> 雪碧图 -> 口播提取 -> Stage B L2/L3 结构化 -> 写入 ClipRevision + ClipFrameworkRevision(analysis) -> 自动同步入库原料库 (catalog_v1)
- `framework_suggest`: 基于当前保存的切点版本重新运行 Stage B 结构化建议
- `catalog_v1`: 将最新 ClipFrameworkRevision 同步刷新到原料库
- `export`: 帧级精确切分打包 ZIP 导出
- `remix`: 兼容保留既有裂变混剪导出任务
"""
from __future__ import annotations

import json
import logging
import os
import shutil
import sys
import threading
import time
import zipfile
from collections.abc import Callable
from concurrent.futures import ThreadPoolExecutor, wait
from datetime import timedelta
from pathlib import Path
from tempfile import TemporaryDirectory
from uuid import uuid4

from sqlalchemy import or_, select, update
from sqlalchemy.exc import SQLAlchemyError

from app import database
from app.models import (
    Brand,
    BrandSpu,
    ClipFrameworkRevision,
    ClipJob,
    ClipLibraryImport,
    ClipRevision,
    ClipSource,
    utcnow_naive,
)
from app.models.clip_studio import ClipOutput
from app.services.clip_lab_storage import media_path, purge_abandoned_uploads, read_times
from app.services.clip_thumbnails import ensure_thumbnails
from app.services.v1_engine import catalog_v1, clean_v1, intent_registry, persona_registry, visual_dedup
from app.services.v1_engine.pipeline import run_full_pipeline, run_stage_b_structure
from app.services.v1_engine.taxonomy import ENGINE_VERSION, V1AnalysisResult

logger = logging.getLogger(__name__)
LEASE = timedelta(seconds=300)
SUPPORTED_JOBS = ("analyze", "framework_suggest", "catalog_v1", "export", "remix")
MAX_WORKERS = max(1, int(os.getenv("CLIP_WORKER_MAX_WORKERS", "4")))
MAX_MATERIAL_WORKERS = max(1, int(os.getenv("CLIP_WORKER_MAX_MATERIAL_WORKERS", "2")))


def _load_few_shot_examples(db, source: ClipSource, limit: int = 2) -> list[dict]:
    """Load recent human-confirmed v1.0 frameworks from the same brand/SPU as few-shot hints."""
    stmt = (
        select(ClipFrameworkRevision.payload)
        .join(ClipSource, ClipSource.id == ClipFrameworkRevision.source_id)
        .where(
            ClipSource.brand_id == source.brand_id,
            ClipSource.id != source.id,
            ClipSource.deleted_at.is_(None),
            ClipSource.removed_at.is_(None),
            ClipFrameworkRevision.kind == "confirmed",
        )
        .order_by(
            (ClipSource.spu_id == source.spu_id).desc(),
            ClipFrameworkRevision.created_at.desc(),
        )
        .limit(limit)
    )
    rows = db.scalars(stmt).all()
    return [r for r in rows if isinstance(r, dict) and str(r.get("schema_version") or "").startswith("1.")]


def _claim(kinds=SUPPORTED_JOBS, *, max_material: int | None = None) -> tuple[int, int] | None:
    now = utcnow_naive()
    mat_cap = MAX_MATERIAL_WORKERS if max_material is None else max_material
    available = or_(
        ClipJob.status == "queued",
        (ClipJob.status == "processing") & (ClipJob.lease_until < now),
    )
    with database.SessionLocal() as db:
        active_rows = db.execute(
            select(ClipJob.created_by, ClipSource.destination)
            .join(ClipSource, ClipSource.id == ClipJob.source_id)
            .where(
                ClipJob.status == "processing",
                ClipJob.lease_until >= now,
                ClipJob.kind.in_(SUPPORTED_JOBS),
            )
        ).all()
        running_material = sum(1 for _, dest in active_rows if dest == "material")
        running_by_user: dict[int, int] = {}
        for uid, _ in active_rows:
            running_by_user[uid] = running_by_user.get(uid, 0) + 1

        candidates = list(
            db.execute(
                select(ClipJob.id, ClipJob.attempt, ClipJob.created_by, ClipSource.destination)
                .join(ClipSource, ClipSource.id == ClipJob.source_id)
                .where(
                    available,
                    ClipJob.kind.in_(kinds),
                    ClipSource.deleted_at.is_(None),
                    ClipSource.removed_at.is_(None),
                )
                .order_by(ClipJob.id)
                .limit(64)
            ).all()
        )
        if running_material >= mat_cap:
            candidates = [r for r in candidates if r.destination != "material"]
        if not candidates:
            return None

        # Multi-user fairness first, then non-material fast-lane tie-breaker, then FIFO id
        candidates.sort(
            key=lambda r: (
                running_by_user.get(r.created_by, 0),
                0 if r.destination != "material" else 1,
                r.id,
            )
        )
        for row in candidates:
            job_id, attempt = row.id, row.attempt
            res = db.execute(
                update(ClipJob)
                .where(ClipJob.id == job_id, available, ClipJob.attempt == attempt)
                .values(
                    status="processing",
                    attempt=attempt + 1,
                    lease_until=now + LEASE,
                    progress=5,
                    error=None,
                )
            )
            db.commit()
            if res.rowcount:
                return (job_id, attempt + 1)
        return None


def _owned(job_id: int, attempt: int):
    return update(ClipJob).where(
        ClipJob.id == job_id, ClipJob.status == "processing", ClipJob.attempt == attempt,
    )


def _heartbeat(job_id: int, attempt: int, progress: int | None = None) -> None:
    stmt = _owned(job_id, attempt).values(lease_until=utcnow_naive() + LEASE)
    if progress is not None:
        stmt = stmt.values(progress=progress)
    try:
        with database.SessionLocal() as db:
            db.execute(stmt)
            db.commit()
    except SQLAlchemyError:
        logger.warning("视频任务 %s 更新进度失败", job_id, exc_info=True)


def _package(
    source: ClipSource, revision: ClipRevision, job_id: int, progress: Callable[[int], None],
) -> dict:
    from app.services.clip_engine import export_clips

    if not source.work_key or not source.stream_info:
        raise ValueError("该成片尚未完成分析")
    times = read_times(source.work_key) + [source.stream_info["duration_ms"]]
    bounds = [0, *revision.cuts, source.stream_info["frame_count"]]
    spans = list(zip(bounds, bounds[1:]))
    count = sum(end - start > 3 for start, end in spans)
    if count == 0:
        raise ValueError("全部片段均不超过 3 帧，暂无可导出的镜头")

    key = f"Exports/{job_id}/{uuid4().hex}.zip"
    dest = media_path(key)
    dest.parent.mkdir(parents=True, exist_ok=True)
    with TemporaryDirectory(dir=dest.parent) as directory:
        tmp = Path(directory)
        files = export_clips(
            media_path(source.storage_key), media_path(source.work_key), revision.cuts, tmp,
            progress=progress,
        )
        if len(files) != count:
            raise ValueError("导出数量与保存的镜头区间不符")
        parts = iter(files)
        segments = []
        archive = tmp / "clips.zip"
        with zipfile.ZipFile(archive, "w", compression=zipfile.ZIP_STORED) as result:
            for ordinal, (start, end) in enumerate(spans, 1):
                keep = end - start > 3
                name = f"clip_{ordinal:08d}.mp4" if keep else None
                if keep:
                    result.write(next(parts), name)
                segments.append({
                    "index": ordinal,
                    "start_frame": start,
                    "end_frame": end,
                    "start_ms": times[start],
                    "end_ms": times[end],
                    "file": name,
                    "excluded": not keep,
                    "reason": None if keep else "short_fragment_1_to_3_frames",
                })
            manifest = {
                "original_name": source.original_name,
                "source_id": source.id,
                "version": revision.version,
                "revision_kind": revision.kind,
                "engine_version": ENGINE_VERSION,
                "range_convention": "[start_frame, end_frame)",
                "frame_origin": 0,
                "has_audio": source.stream_info["has_audio"],
                "cuts": revision.cuts,
                "segments": segments,
            }
            result.writestr("manifest.json", json.dumps(manifest, ensure_ascii=False, indent=2))
        archive.replace(dest)
    return {"archive": key, "count": count}


def _execute(job_id: int, attempt: int) -> dict:
    def progress(value: int) -> None:
        _heartbeat(job_id, attempt, value)

    with database.SessionLocal() as db:
        job = db.get(ClipJob, job_id)
        source = db.get(ClipSource, job.source_id)
        if source is None:
            raise ValueError("找不到该成片")
        brand = db.get(Brand, source.brand_id)
        spu = db.get(BrandSpu, source.spu_id)
        brand_name = brand.name if brand else ""
        spu_name = spu.name if spu else ""
        revision = db.get(ClipRevision, job.revision_id) if job.revision_id else None
        few_shots = _load_few_shot_examples(db, source) if job.kind in ("analyze", "framework_suggest") else []
        spu_intents_prompt = (
            intent_registry.format_intents_for_prompt(db, source.spu_id)
            if job.kind in ("analyze", "framework_suggest")
            else ""
        )
        brand_roster = (
            persona_registry.load_brand_roster(db, source.brand_id)
            if job.kind in ("analyze", "framework_suggest")
            else []
        )
        db.expunge_all()

    if job.kind == "remix":
        from app.services.clip_remix_media import process

        return process(job_id, progress)

    if job.kind == "export":
        if revision is None or revision.source_id != source.id:
            raise ValueError("找不到要导出的切点版本")
        return _package(source, revision, job_id, progress)

    if job.kind == "catalog_v1":
        from app.services.clip_engine import _load_index

        if revision is None:
            raise ValueError("找不到切点版本")
        if source.destination != "material" or not source.work_key:
            return {"source_id": source.id, "revision_id": revision.id, "clean_segments": []}
        with database.SessionLocal() as db:
            payload = catalog_v1.latest_v1_payload(db, source.id, revision.id)
        if not payload:
            return {"source_id": source.id, "revision_id": revision.id, "clean_segments": []}
        validated = V1AnalysisResult.model_validate(payload)
        full_index = _load_index(media_path(source.work_key))
        clean_segments = clean_v1.clean_material_replaceable_ranges(
            media_path(source.storage_key),
            full_index,
            source.id,
            revision.version,
            validated,
            progress=progress,
        )
        return {
            "source_id": source.id,
            "revision_id": revision.id,
            "clean_segments": clean_segments,
        }

    if job.kind == "framework_suggest":
        from app.services.clip_engine import _load_index

        if not source.work_key or revision is None:
            raise ValueError("找不到成片或切点版本")
        work = media_path(source.work_key)
        index_info = _load_index(work)
        fps = float(index_info["fps"])
        bounds = [0, *revision.cuts, int(index_info["frame_count"])]
        shots = [
            {
                "index": i,
                "start_frame": a,
                "end_frame": b,
                "start_sec": round(a / fps, 3),
                "end_sec": round(b / fps, 3),
                "shot_type": "LONG_TAKE" if (b - a) / fps >= 8.0 else "HARD_CUT",
                "semantic_markers": [],
                "confidence": 0.85,
            }
            for i, (a, b) in enumerate(zip(bounds, bounds[1:]), 1)
        ]
        result = run_stage_b_structure(
            media_path(source.storage_key),
            work,
            index_info,
            shots,
            brand_name=brand_name,
            spu_name=spu_name,
            video_name=source.original_name,
            few_shot_examples=few_shots,
            spu_intents_prompt=spu_intents_prompt,
            brand_roster=brand_roster,
            progress=(lambda p: progress(min(76, p))) if source.destination == "material" else progress,
        )
        clean_segments = []
        if source.destination == "material":
            clean_segments = clean_v1.clean_material_replaceable_ranges(
                media_path(source.storage_key),
                index_info,
                source.id,
                revision.version,
                result,
                progress=progress,
            )
        return {
            "v1_result": result.model_dump(),
            "revision_id": revision.id,
            "clean_segments": clean_segments,
        }

    if job.kind != "analyze":
        raise ValueError(f"未知的视频任务类型：{job.kind}")

    from app.services.clip_engine import _load_index, analyze as index_and_preview

    work_key = f"FrameIndexes/{source.id}/{uuid4().hex}"
    work = media_path(work_key)
    work.mkdir(parents=True, exist_ok=True)

    # Step 1: Frame index + preview.mp4 + cover.jpg + high-recall cut candidates (CPU-limited)
    with clean_v1.ENCODE_SEM:
        base_info = index_and_preview(media_path(source.storage_key), work, progress=progress)
    full_index = _load_index(work)
    if len(read_times(work_key)) != base_info["frame_count"]:
        raise ValueError("原片帧索引不完整")
    if not all((work / name).is_file() for name in ("cover.jpg", "preview.mp4")):
        raise ValueError("原片预览文件生成失败")

    # Step 2: Run v1.0 Stage A (FP filtering + recovery) + Stage B (L2/L3 + dynamic tags)
    candidates = full_index.get("candidates") or []
    is_material = source.destination == "material"
    cuts, v1_result = run_full_pipeline(
        media_path(source.storage_key),
        work,
        full_index,
        candidates,
        brand_name=brand_name,
        spu_name=spu_name,
        video_name=source.original_name,
        few_shot_examples=few_shots,
        spu_intents_prompt=spu_intents_prompt,
        brand_roster=brand_roster,
        progress=(lambda p: progress(min(76, p))) if is_material else progress,
    )

    # Persist refined cuts inside index.json
    full_index["cuts"] = cuts
    full_index["engine"] = ENGINE_VERSION
    (work / "index.json").write_text(json.dumps(full_index, separators=(",", ":")), encoding="utf-8")

    # Step 2.5 (material ONLY): Blocking cloud subtitle erasure + silent alignment
    # MUST finish before cataloging so 100% of replaceable material assets enter clean.
    clean_segments: list[dict] = []
    if is_material:
        next_ver = int(source.version or 0) + 1
        clean_segments = clean_v1.clean_material_replaceable_ranges(
            media_path(source.storage_key),
            full_index,
            source.id,
            next_ver,
            v1_result,
            progress=progress,
        )

    # Step 3: Build review thumbnail sheets for final cuts
    progress(97)
    ensure_thumbnails(work, cuts)

    stream_info = {
        k: base_info[k]
        for k in ("width", "height", "fps", "duration_ms", "frame_count", "has_audio")
    }
    stream_info["engine"] = ENGINE_VERSION
    stream_info["v1_summary"] = v1_result.summary

    return {
        "work_key": work_key,
        "info": stream_info,
        "cuts": cuts,
        "v1_result": v1_result.model_dump(),
        "clean_segments": clean_segments,
    }


def _next_fw_version(db, source_id: int, user_id: int) -> int:
    latest = db.scalar(
        select(ClipFrameworkRevision.version)
        .where(
            ClipFrameworkRevision.source_id == source_id,
            ClipFrameworkRevision.user_id == user_id,
        )
        .order_by(ClipFrameworkRevision.version.desc())
        .limit(1)
    )
    return int(latest or 0) + 1


def _publish(job_id: int, attempt: int, result: dict) -> None:
    with database.SessionLocal() as db:
        published = db.execute(
            _owned(job_id, attempt).values(status="ready", progress=100, lease_until=None)
        )
        if not published.rowcount:
            return
        job = db.get(ClipJob, job_id)
        if job.kind in ("analyze", "framework_suggest", "catalog_v1"):
            live_source = db.scalar(
                select(ClipSource)
                .where(
                    ClipSource.id == job.source_id,
                    ClipSource.deleted_at.is_(None),
                    ClipSource.removed_at.is_(None),
                )
                .limit(1)
            )
            if live_source is None:
                job.status = "cancelled"
                job.lease_until = None
                job.progress = 0
                job.error = None
                db.commit()
                return
        if job.kind == "analyze":
            source = live_source
            source.work_key = result["work_key"]
            source.stream_info = result["info"]
            next_rev_ver = int(source.version or 0) + 1
            source.version = next_rev_ver
            revision = ClipRevision(
                source_id=source.id,
                version=next_rev_ver,
                kind="original",
                cuts=result["cuts"],
                created_by=job.created_by,
            )
            db.add(revision)
            db.flush()

            fw_ver = _next_fw_version(db, source.id, job.created_by)
            v1_payload = visual_dedup.annotate_payload_visual_groups(
                db, source, revision, result["v1_result"],
            )
            db.add(ClipFrameworkRevision(
                source_id=source.id,
                user_id=job.created_by,
                version=fw_ver,
                revision_id=revision.id,
                kind="analysis",
                analysis=None,
                restored_from=None,
                payload=v1_payload,
                created_at=utcnow_naive(),
            ))
            db.flush()

            asset_count = 0
            if source.destination == "material":
                asset_count = catalog_v1.sync_source_assets(
                    db, source, revision, v1_payload,
                    clean_segments=result.get("clean_segments"),
                )
            job.revision_id = revision.id
            job.result = {"summary": v1_payload.get("summary"), "asset_count": asset_count}
        elif job.kind == "framework_suggest":
            source = live_source
            revision = db.get(ClipRevision, result["revision_id"])
            v1_payload = visual_dedup.annotate_payload_visual_groups(
                db, source, revision, result["v1_result"],
            )
            fw_ver = _next_fw_version(db, source.id, job.created_by)
            db.add(ClipFrameworkRevision(
                source_id=source.id,
                user_id=job.created_by,
                version=fw_ver,
                revision_id=revision.id,
                kind="analysis",
                payload=v1_payload,
                created_at=utcnow_naive(),
            ))
            source.stream_info = dict(source.stream_info or {}, v1_summary=v1_payload.get("summary"))
            db.flush()
            asset_count = 0
            if source.destination == "material":
                asset_count = catalog_v1.sync_source_assets(
                    db, source, revision, v1_payload,
                    clean_segments=result.get("clean_segments"),
                )
            job.result = {"version": fw_ver, "summary": v1_payload.get("summary"), "asset_count": asset_count}
        elif job.kind == "catalog_v1":
            source = live_source
            revision = db.get(ClipRevision, result["revision_id"])
            payload = catalog_v1.latest_v1_payload(db, source.id, revision.id)
            if payload and source.destination == "material":
                payload = visual_dedup.annotate_payload_visual_groups(db, source, revision, payload)
                count = catalog_v1.sync_source_assets(
                    db, source, revision, payload,
                    clean_segments=result.get("clean_segments"),
                )
                job.result = {"asset_count": count}
                db.execute(
                    update(ClipLibraryImport)
                    .where(ClipLibraryImport.source_id == source.id, ClipLibraryImport.revision_id == revision.id)
                    .values(status="ready", progress=100, count=count, errors=[])
                )
            else:
                job.result = {"asset_count": 0}
                db.execute(
                    update(ClipLibraryImport)
                    .where(ClipLibraryImport.source_id == source.id, ClipLibraryImport.revision_id == revision.id)
                    .values(status="ready", progress=100, count=0, errors=[])
                )
        else:
            job.result = result
            if job.kind == "remix" and result.get("studio"):
                from app.services.clip_outputs import publish as publish_output

                publish_output(db, job)
        db.commit()


def process_one(kinds=SUPPORTED_JOBS) -> bool:
    claim = _claim(kinds)
    if claim is None:
        return False
    job_id, attempt = claim
    try:
        with ThreadPoolExecutor(max_workers=1) as thread:
            future = thread.submit(_execute, job_id, attempt)
            while not wait([future], timeout=10).done:
                _heartbeat(job_id, attempt)
            _publish(job_id, attempt, future.result())
    except Exception as exc:
        logger.exception("视频任务 %s 处理失败", job_id)
        if isinstance(exc, FileNotFoundError):
            message = "找不到原始媒体或处理程序，请检查媒体目录和 FFmpeg 配置"
        elif isinstance(exc, OSError):
            detail = str(exc).strip()
            message = (
                f"媒体文件读写失败（{type(exc).__name__}：{detail}）"[:480]
                if detail
                else f"媒体文件读写失败（{type(exc).__name__}）"
            )
        elif isinstance(exc, (RuntimeError, ValueError)):
            message = str(exc)[:480]
        else:
            message = "视频处理失败，请检查处理进程日志后重试"
        with database.SessionLocal() as db:
            failed = db.execute(
                _owned(job_id, attempt).values(status="failed", error=message, lease_until=None)
            )
            if failed.rowcount:
                db.execute(update(ClipOutput).where(ClipOutput.job_id == job_id).values(reservation=None))
                failed_job = db.get(ClipJob, job_id)
                if failed_job is not None and failed_job.kind == "catalog_v1":
                    db.execute(
                        update(ClipLibraryImport)
                        .where(ClipLibraryImport.source_id == failed_job.source_id,
                               ClipLibraryImport.revision_id == failed_job.revision_id)
                        .values(status="failed", lease_until=None, errors=[message])
                    )
            db.commit()
    return True


def _watch_launcher(pipe: int, stopping: threading.Event) -> None:
    try:
        os.read(pipe, 1)
    finally:
        stopping.set()


def main() -> None:
    logging.basicConfig(level=logging.INFO)
    stopping = threading.Event()
    if "--local" in sys.argv:
        threading.Thread(target=_watch_launcher, args=(sys.stdin.fileno(), stopping), daemon=True).start()
    cleanup_at = 0.0
    max_workers = MAX_WORKERS
    health = persona_registry.check_arcface_health()
    if health["ok"]:
        logger.info("人脸引擎自检通过：InsightFace ArcFace 512 维 (%s)", health["model_path"])
    else:
        logger.error("人脸引擎自检失败：%s（拆片将显式降级为声纹+VLM视觉+别名，不回退低维模型）", health["error"])
    logger.info("启动红脉工坊 v1.2 多模态并发视频处理进程 (workers=%d, max_material=%d)", max_workers, MAX_MATERIAL_WORKERS)
    active_futures = set()
    with ThreadPoolExecutor(max_workers=max_workers, thread_name_prefix="clip-v1") as pool:
        while not stopping.is_set():
            try:
                if time.monotonic() >= cleanup_at:
                    with database.SessionLocal() as db:
                        purge_abandoned_uploads(db)
                    cleanup_at = time.monotonic() + 3600

                # Reap completed jobs
                done = {f for f in active_futures if f.done()}
                active_futures -= done

                # Fill open concurrent slots so multiple videos run in parallel
                while len(active_futures) < max_workers and not stopping.is_set():
                    claim = _claim()
                    if claim is None:
                        break
                    job_id, attempt = claim
                    active_futures.add(pool.submit(_run_claimed, job_id, attempt))

                if len(active_futures) >= max_workers:
                    wait(active_futures, timeout=0.6)
                elif not active_futures:
                    stopping.wait(0.6)
                else:
                    stopping.wait(0.4)
            except SQLAlchemyError:
                logger.exception("无法读取视频任务队列")
                stopping.wait(3)


def _run_claimed(job_id: int, attempt: int) -> bool:
    try:
        with ThreadPoolExecutor(max_workers=1) as thread:
            future = thread.submit(_execute, job_id, attempt)
            while not wait([future], timeout=10).done:
                _heartbeat(job_id, attempt)
            _publish(job_id, attempt, future.result())
    except Exception as exc:
        logger.exception("视频任务 %s 处理失败", job_id)
        if isinstance(exc, FileNotFoundError):
            message = "找不到原始媒体或处理程序，请检查媒体目录和 FFmpeg 配置"
        elif isinstance(exc, OSError):
            detail = str(exc).strip()
            message = (
                f"媒体文件读写失败（{type(exc).__name__}：{detail}）"[:480]
                if detail
                else f"媒体文件读写失败（{type(exc).__name__}）"
            )
        elif isinstance(exc, (RuntimeError, ValueError)):
            message = str(exc)[:480]
        else:
            message = "视频处理失败，请检查处理进程日志后重试"
        with database.SessionLocal() as db:
            failed = db.execute(
                _owned(job_id, attempt).values(status="failed", error=message, lease_until=None)
            )
            if failed.rowcount:
                db.execute(update(ClipOutput).where(ClipOutput.job_id == job_id).values(reservation=None))
                failed_job = db.get(ClipJob, job_id)
                if failed_job is not None and failed_job.kind == "catalog_v1":
                    db.execute(
                        update(ClipLibraryImport)
                        .where(ClipLibraryImport.source_id == failed_job.source_id,
                               ClipLibraryImport.revision_id == failed_job.revision_id)
                        .values(status="failed", lease_until=None, errors=[message])
                    )
            db.commit()
    return True


if __name__ == "__main__":
    try:
        main()
    except KeyboardInterrupt:
        pass
