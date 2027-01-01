"""Temporary per-source custom video replacements (never enter ClipAsset or AI/ASR)."""
from __future__ import annotations

import logging
import re
from bisect import bisect_left
from pathlib import Path
from typing import Literal
from uuid import uuid4

from fastapi import HTTPException, UploadFile
from sqlalchemy import select
from sqlalchemy.orm import Session

from app.models import ClipSource, User, utcnow_naive
from app.models.clip_studio import ClipCustomReplacement, ClipLocks
from app.services import clip_engine, clip_library, clip_library_media as media, clip_media_cleanup, clip_remix as remix
from app.services.clip_lab_storage import media_path

logger = logging.getLogger(__name__)

ALLOWED_EXTENSIONS = {".mp4", ".mov", ".m4v", ".webm", ".mkv"}
MAX_UPLOAD_BYTES = 500 * 1024 * 1024
_SLOT_RE = re.compile(r"^(\d+)-(\d+)$")
_CHUNK_BYTES = 1024 * 1024
_EPS = 1e-6


def parse_slot_key(slot_key: str) -> tuple[int, int]:
    match = _SLOT_RE.fullmatch(str(slot_key or "").strip())
    if not match:
        raise HTTPException(400, "无效的镜头槽位")
    start, end = int(match.group(1)), int(match.group(2))
    if start >= end:
        raise HTTPException(400, "无效的镜头槽位区间")
    return start, end


WHOLE_FRAMEWORK_KINDS = frozenset({"kol", "one_take", "interview", "promo", "drama"})


def resolve_slot(db: Session, source: ClipSource, slot_key: str):
    """Resolve slot_key against the source's latest revision shot_tree."""
    from app.services.clip_studio import shot_tree

    parse_slot_key(slot_key)
    try:
        main = remix.movie(db, source)
        _entries, nodes, _ranges = shot_tree(main)
    except (OSError, KeyError, IndexError, TypeError, ValueError, clip_engine.ClipEngineError):
        raise HTTPException(409, remix.STALE) from None
    node = nodes.get(slot_key)
    if node is None:
        raise HTTPException(400, "未找到对应的镜头槽位，请刷新页面后重试")
    if node.kind in WHOLE_FRAMEWORK_KINDS:
        canonical_level = "framework"
    elif node.children or (node.last is not None and node.last > node.first):
        canonical_level = "group"
    else:
        canonical_level = "shot"
    slot_ms = float(main.times[node.end] - main.times[node.start])
    if slot_ms <= 0:
        raise HTTPException(400, "该槽位时长异常，无法替换")
    return main, node, canonical_level, slot_ms


def compute_probe_suggestion(level: str, duration_ms: int, has_audio: bool, slot_ms: float) -> dict:
    ratio = round(duration_ms / max(1.0, slot_ms), 4)
    if level == "framework":
        return {
            "ratio": ratio,
            "suggested_mode": "no_audio" if not has_audio else "donor",
            "default_audio_mode": "donor",
            "default_trim_start_ms": 0,
            "default_trim_end_ms": None,
        }
    if ratio < 0.8 - _EPS:
        suggested = "too_short"
        trim_end = None
    elif ratio > 1.2 + _EPS:
        suggested = "trim"
        trim_end = min(int(duration_ms), max(1, round(slot_ms)))
    else:
        suggested = "speed"
        trim_end = None
    return {
        "ratio": ratio,
        "suggested_mode": suggested,
        "default_audio_mode": "original",
        "default_trim_start_ms": 0,
        "default_trim_end_ms": trim_end,
    }


def _extract_keys(row: ClipCustomReplacement, *, staged_only: bool = False) -> list[str]:
    keys: list[str] = []
    if not staged_only:
        if row.storage_key:
            keys.append(row.storage_key)
        if row.cover_key:
            keys.append(row.cover_key)
    if isinstance(row.staged_media, dict):
        for field in ("storage_key", "cover_key"):
            val = row.staged_media.get(field)
            if isinstance(val, str) and val:
                keys.append(val)
    return keys


def _write_cover_jpeg(video_path: Path, info: dict, cover_path: Path) -> bool:
    tmp_cover = cover_path.with_suffix(".jpg.tmp")
    try:
        raw = clip_engine._get_jpeg(video_path, info, 0)
        try:
            import cv2
            import numpy as np

            arr = np.frombuffer(raw, dtype=np.uint8)
            img = cv2.imdecode(arr, cv2.IMREAD_COLOR)
            if img is not None:
                h, w = img.shape[:2]
                scale = min(1.0, 360.0 / max(1, max(h, w)))
                if scale < 1.0:
                    img = cv2.resize(
                        img,
                        (max(1, round(w * scale)), max(1, round(h * scale))),
                        interpolation=cv2.INTER_AREA,
                    )
                ok, enc = cv2.imencode(".jpg", img, [int(cv2.IMWRITE_JPEG_QUALITY), 85])
                if ok:
                    raw = bytes(enc)
        except Exception:
            pass
        tmp_cover.write_bytes(raw)
        tmp_cover.replace(cover_path)
        return True
    except Exception as exc:
        logger.warning("Failed to extract custom cover frame for %s: %s", video_path, exc)
        tmp_cover.unlink(missing_ok=True)
        return False


def _media_payload_from_row(row: ClipCustomReplacement) -> dict:
    return {
        "storage_key": row.storage_key,
        "cover_key": row.cover_key,
        "original_name": row.original_name,
        "duration_ms": int(row.duration_ms),
        "width": int(row.width),
        "height": int(row.height),
        "has_audio": bool(row.has_audio),
        "size_bytes": int(row.size_bytes),
    }


def upload_custom_media(
    db: Session,
    user: User,
    source: ClipSource,
    file: UploadFile,
    slot_key: str,
    requested_level: str,
) -> dict:
    if source.removed_at is not None or source.destination == "material":
        raise HTTPException(409, "当前原片不支持自定义替换")
    _main, _node, canonical_level, slot_ms = resolve_slot(db, source, slot_key)

    original_name = Path(file.filename or "custom.mp4").name.strip() or "custom.mp4"
    ext = Path(original_name).suffix.lower()
    if ext not in ALLOWED_EXTENSIONS:
        raise HTTPException(400, f"仅支持 {', '.join(sorted(ALLOWED_EXTENSIONS))} 视频格式")

    folder_rel = f"Cache/custom-slots/{source.id}"
    folder_abs = media_path(folder_rel)
    folder_abs.mkdir(parents=True, exist_ok=True)

    uid = uuid4().hex
    video_rel = f"{folder_rel}/{uid}.mp4"
    cover_rel = f"{folder_rel}/{uid}.jpg"
    video_abs = media_path(video_rel)
    cover_abs = media_path(cover_rel)
    tmp_abs = folder_abs / f"{uid}.upload.tmp"

    size_bytes = 0
    try:
        with tmp_abs.open("wb") as out:
            while True:
                chunk = file.file.read(_CHUNK_BYTES)
                if not chunk:
                    break
                size_bytes += len(chunk)
                if size_bytes > MAX_UPLOAD_BYTES:
                    raise HTTPException(400, "视频文件过大（上限 500 MB）")
                out.write(chunk)
        if size_bytes <= 0:
            raise HTTPException(400, "上传的视频文件为空")
        info = clip_engine._index(tmp_abs)
        has_cover = _write_cover_jpeg(tmp_abs, info, cover_abs)
        tmp_abs.replace(video_abs)
    except HTTPException:
        tmp_abs.unlink(missing_ok=True)
        cover_abs.unlink(missing_ok=True)
        raise
    except clip_engine.ClipEngineError as exc:
        tmp_abs.unlink(missing_ok=True)
        cover_abs.unlink(missing_ok=True)
        raise HTTPException(400, str(exc)) from None
    except OSError as exc:
        tmp_abs.unlink(missing_ok=True)
        cover_abs.unlink(missing_ok=True)
        raise HTTPException(507, "无法保存上传的视频，请检查存储空间") from exc

    meta = {
        "storage_key": video_rel,
        "cover_key": cover_rel if has_cover else None,
        "original_name": original_name[:255],
        "duration_ms": int(info["duration_ms"]),
        "width": int(info["width"]),
        "height": int(info["height"]),
        "has_audio": bool(info["has_audio"]),
        "size_bytes": int(size_bytes),
    }

    suggestion = compute_probe_suggestion(canonical_level, meta["duration_ms"], meta["has_audio"], slot_ms)
    row = db.scalar(
        select(ClipCustomReplacement)
        .where(
            ClipCustomReplacement.user_id == user.id,
            ClipCustomReplacement.source_id == source.id,
            ClipCustomReplacement.slot_key == slot_key,
        )
        .execution_options(include_deleted=True)
    )
    old_keys: list[str] = []
    staged = False
    try:
        if row is not None and row.is_active and row.deleted_at is None:
            old_keys = _extract_keys(row, staged_only=True)
            row.staged_media = meta
            staged = True
        elif row is not None:
            old_keys = _extract_keys(row, staged_only=False)
            row.level = canonical_level
            row.storage_key = meta["storage_key"]
            row.cover_key = meta["cover_key"]
            row.original_name = meta["original_name"]
            row.duration_ms = meta["duration_ms"]
            row.width = meta["width"]
            row.height = meta["height"]
            row.has_audio = meta["has_audio"]
            row.size_bytes = meta["size_bytes"]
            row.audio_mode = suggestion["default_audio_mode"]
            row.has_subtitles = False
            row.trim_start_ms = suggestion["default_trim_start_ms"]
            row.trim_end_ms = suggestion["default_trim_end_ms"]
            row.is_active = False
            row.staged_media = None
            row.deleted_at = None
            row.deleted_by = None
        else:
            row = ClipCustomReplacement(
                user_id=user.id,
                source_id=source.id,
                slot_key=slot_key,
                level=canonical_level,
                storage_key=meta["storage_key"],
                cover_key=meta["cover_key"],
                original_name=meta["original_name"],
                duration_ms=meta["duration_ms"],
                width=meta["width"],
                height=meta["height"],
                has_audio=meta["has_audio"],
                size_bytes=meta["size_bytes"],
                audio_mode=suggestion["default_audio_mode"],
                has_subtitles=False,
                trim_start_ms=suggestion["default_trim_start_ms"],
                trim_end_ms=suggestion["default_trim_end_ms"],
                is_active=False,
                staged_media=None,
            )
            db.add(row)
        db.commit()
        db.refresh(row)
    except Exception:
        db.rollback()
        video_abs.unlink(missing_ok=True)
        cover_abs.unlink(missing_ok=True)
        raise

    if old_keys:
        clip_media_cleanup.purge_custom_replacement_files(db, old_keys, source_id=source.id)

    return {
        "id": row.id,
        "slot_key": slot_key,
        "level": canonical_level,
        "slot_ms": round(slot_ms, 2),
        "staged": staged,
        "original_name": meta["original_name"],
        "duration_ms": meta["duration_ms"],
        "width": meta["width"],
        "height": meta["height"],
        "has_audio": meta["has_audio"],
        "size_bytes": meta["size_bytes"],
        **suggestion,
    }


def _validate_mode_and_trim(
    level: str,
    donor_ms: int,
    has_audio: bool,
    slot_ms: float,
    audio_mode: str,
    has_subtitles: bool,
    trim_start_ms: int,
    trim_end_ms: int | None,
) -> tuple[str, bool, int, int | None]:
    if level == "framework":
        if audio_mode != "donor":
            raise HTTPException(400, "框架级自定义替换强制使用素材原声")
        if not has_audio:
            raise HTTPException(400, "框架替换素材必须包含可用音轨")
        return "donor", False, 0, None

    if audio_mode == "donor":
        if not has_audio:
            raise HTTPException(400, "所选视频缺少可用音轨，无法使用素材原声")
        return "donor", False, 0, None

    if audio_mode != "original":
        raise HTTPException(400, "无效的音频模式")

    start = int(trim_start_ms or 0)
    if start < 0 or start >= donor_ms:
        raise HTTPException(400, "裁切起点超出素材时长范围")
    if trim_end_ms is not None:
        end = int(trim_end_ms)
        if end <= start or end > donor_ms:
            raise HTTPException(400, "裁切终点超出素材时长范围")
        use_ms = end - start
    else:
        end = None
        use_ms = donor_ms - start

    ratio = use_ms / max(1.0, slot_ms)
    if ratio < 0.8 - _EPS:
        raise HTTPException(
            400,
            f"素材可用时长 {use_ms / 1000:.2f}s 短于原槽位 {slot_ms / 1000:.2f}s 的 0.8 倍（最低 {slot_ms * 0.8 / 1000:.2f}s），请重新裁切或切换为「使用素材原声」",
        )
    if ratio > 1.2 + _EPS:
        raise HTTPException(
            400,
            f"素材可用时长 {use_ms / 1000:.2f}s 超过原槽位 {slot_ms / 1000:.2f}s 的 1.2 倍，请指定合法的裁切区间",
        )
    return "original", bool(has_subtitles), start, end


def save_custom_config(
    db: Session,
    user: User,
    source: ClipSource,
    slot_key: str,
    *,
    audio_mode: str,
    has_subtitles: bool = False,
    trim_start_ms: int = 0,
    trim_end_ms: int | None = None,
    override_children: bool = False,
    apply_staged: bool = True,
) -> dict:
    if source.removed_at is not None or source.destination == "material":
        raise HTTPException(409, "当前原片不支持自定义替换")
    _main, node, canonical_level, slot_ms = resolve_slot(db, source, slot_key)

    row = db.scalar(
        select(ClipCustomReplacement).where(
            ClipCustomReplacement.user_id == user.id,
            ClipCustomReplacement.source_id == source.id,
            ClipCustomReplacement.slot_key == slot_key,
            ClipCustomReplacement.deleted_at.is_(None),
        )
    )
    if row is None:
        raise HTTPException(404, "请先上传自定义替换素材")

    use_staged = bool(apply_staged and isinstance(row.staged_media, dict))
    media_info = row.staged_media if use_staged else _media_payload_from_row(row)

    norm_mode, norm_subs, norm_start, norm_end = _validate_mode_and_trim(
        canonical_level,
        int(media_info["duration_ms"]),
        bool(media_info["has_audio"]),
        slot_ms,
        audio_mode,
        has_subtitles,
        trim_start_ms,
        trim_end_ms,
    )

    others = list(
        db.scalars(
            select(ClipCustomReplacement).where(
                ClipCustomReplacement.user_id == user.id,
                ClipCustomReplacement.source_id == source.id,
                ClipCustomReplacement.slot_key != slot_key,
                ClipCustomReplacement.is_active.is_(True),
                ClipCustomReplacement.deleted_at.is_(None),
            )
        )
    )
    descendants: list[ClipCustomReplacement] = []
    for other in others:
        oa, ob = parse_slot_key(other.slot_key)
        if oa <= node.start and ob >= node.end:
            raise HTTPException(409, "上级框架或镜头组已设置自定义替换，请先移除上级替换")
        if node.start <= oa and ob <= node.end:
            descendants.append(other)

    if descendants and not override_children:
        raise HTTPException(409, "该槽位包含已自定义替换的子镜头，确认后将覆盖并移除子镜头的自定义替换")

    now = utcnow_naive()
    cleanup_keys: list[str] = []
    for child in descendants:
        cleanup_keys.extend(_extract_keys(child, staged_only=False))
        child.is_active = False
        child.staged_media = None
        child.deleted_at = now
        child.deleted_by = user.id

    if use_staged:
        if row.storage_key:
            cleanup_keys.append(row.storage_key)
        if row.cover_key:
            cleanup_keys.append(row.cover_key)
        row.storage_key = media_info["storage_key"]
        row.cover_key = media_info.get("cover_key")
        row.original_name = media_info["original_name"]
        row.duration_ms = int(media_info["duration_ms"])
        row.width = int(media_info["width"])
        row.height = int(media_info["height"])
        row.has_audio = bool(media_info["has_audio"])
        row.size_bytes = int(media_info["size_bytes"])
        row.staged_media = None
    elif not apply_staged and row.staged_media is not None:
        cleanup_keys.extend(_extract_keys(row, staged_only=True))
        row.staged_media = None

    row.level = canonical_level
    row.audio_mode = norm_mode
    row.has_subtitles = norm_subs
    row.trim_start_ms = norm_start
    row.trim_end_ms = norm_end
    row.is_active = True

    # Clear conflicting manual pins and unlock opening when replacing frame 0.
    locks = db.get(ClipLocks, (user.id, source.id))
    if locks is not None:
        kept_items = [
            item for item in (locks.items or [])
            if not (item["frames"][0] < node.end and item["frames"][-1] > node.start)
        ]
        changed_locks = len(kept_items) != len(locks.items or [])
        unlock_opening = node.start == 0 and not locks.opening_unlocked
        if changed_locks or unlock_opening:
            locks.items = kept_items
            if node.start == 0:
                locks.opening_unlocked = True
            locks.version += 1
    elif node.start == 0:
        db.add(ClipLocks(user_id=user.id, source_id=source.id, version=1, items=[], opening_unlocked=True))

    db.commit()
    db.refresh(row)

    if cleanup_keys:
        clip_media_cleanup.purge_custom_replacement_files(db, cleanup_keys, source_id=source.id)

    return serialize_custom_replacement(row, slot_ms)


def delete_custom_replacement(
    db: Session,
    user: User,
    source: ClipSource,
    slot_key: str,
    *,
    staged_only: bool = False,
) -> dict:
    parse_slot_key(slot_key)
    row = db.scalar(
        select(ClipCustomReplacement).where(
            ClipCustomReplacement.user_id == user.id,
            ClipCustomReplacement.source_id == source.id,
            ClipCustomReplacement.slot_key == slot_key,
            ClipCustomReplacement.deleted_at.is_(None),
        )
    )
    if row is None:
        return {"deleted": False, "bytes_freed": 0}

    cleanup_keys: list[str] = []
    if staged_only:
        cleanup_keys = _extract_keys(row, staged_only=True)
        if row.is_active:
            row.staged_media = None
        else:
            cleanup_keys.extend(_extract_keys(row, staged_only=False))
            row.is_active = False
            row.staged_media = None
            row.deleted_at = utcnow_naive()
            row.deleted_by = user.id
    else:
        cleanup_keys = _extract_keys(row, staged_only=False)
        row.is_active = False
        row.staged_media = None
        row.deleted_at = utcnow_naive()
        row.deleted_by = user.id

    db.commit()
    stats = clip_media_cleanup.purge_custom_replacement_files(db, cleanup_keys, source_id=source.id)
    return {"deleted": True, "bytes_freed": stats["bytes_freed"]}


def list_active_custom_replacements(db: Session, user_id: int, source_id: int) -> list[ClipCustomReplacement]:
    return list(
        db.scalars(
            select(ClipCustomReplacement)
            .where(
                ClipCustomReplacement.user_id == user_id,
                ClipCustomReplacement.source_id == source_id,
                ClipCustomReplacement.is_active.is_(True),
                ClipCustomReplacement.deleted_at.is_(None),
            )
            .order_by(ClipCustomReplacement.id)
        )
    )


def has_overlapping_active(db: Session, user_id: int, source_id: int, start_frame: int, end_frame: int) -> bool:
    for row in list_active_custom_replacements(db, user_id, source_id):
        ra, rb = parse_slot_key(row.slot_key)
        if ra < end_frame and rb > start_frame:
            return True
    return False


def custom_slice(cr: ClipCustomReplacement, slot_ms: float) -> tuple[dict, str, int, int, float, float]:
    """Compute (index, file_stamp, start_frame, end_frame, use_ms, speed) for rendering/planning."""
    path = media_path(cr.storage_key)
    file_stamp = media.stamp(path)
    idx = media._published_index(path, file_stamp)
    local = media.clock(idx)
    frame_count = int(idx["frame_count"])
    if cr.audio_mode == "donor":
        return idx, file_stamp, 0, frame_count, float(local[-1]), 1.0
    t0 = float(cr.trim_start_ms or 0)
    t1 = float(cr.trim_end_ms) if cr.trim_end_ms is not None else float(local[-1])
    start_f = min(frame_count - 1, max(0, bisect_left(local, t0)))
    end_f = min(frame_count, max(start_f + 1, bisect_left(local, t1)))
    use_ms = float(local[end_f] - local[start_f])
    speed = round(use_ms / max(1.0, slot_ms), 8)
    return idx, file_stamp, start_f, end_f, use_ms, speed


def serialize_custom_replacement(row: ClipCustomReplacement, slot_ms: float | None = None) -> dict:
    use_ms = row.duration_ms
    if row.audio_mode == "original":
        end_ms = row.trim_end_ms if row.trim_end_ms is not None else row.duration_ms
        use_ms = max(1, int(end_ms) - int(row.trim_start_ms or 0))
    speed = 1.0 if row.audio_mode == "donor" or not slot_ms else round(use_ms / max(1.0, slot_ms), 4)
    return {
        "id": row.id,
        "slot_key": row.slot_key,
        "level": row.level,
        "original_name": row.original_name,
        "duration_ms": int(row.duration_ms),
        "width": int(row.width),
        "height": int(row.height),
        "has_audio": bool(row.has_audio),
        "size_bytes": int(row.size_bytes),
        "audio_mode": row.audio_mode,
        "has_subtitles": bool(row.has_subtitles),
        "trim_start_ms": int(row.trim_start_ms or 0),
        "trim_end_ms": int(row.trim_end_ms) if row.trim_end_ms is not None else None,
        "use_ms": int(use_ms),
        "speed": speed,
        "has_cover": bool(row.cover_key),
        "updated_at": row.updated_at.isoformat() if row.updated_at else None,
    }


def resolve_custom_media_path(
    db: Session,
    user: User,
    source: ClipSource,
    slot_key: str,
    kind: Literal["video", "cover"],
    *,
    staged: bool = False,
) -> tuple[Path, str]:
    parse_slot_key(slot_key)
    row = db.scalar(
        select(ClipCustomReplacement).where(
            ClipCustomReplacement.user_id == user.id,
            ClipCustomReplacement.source_id == source.id,
            ClipCustomReplacement.slot_key == slot_key,
            ClipCustomReplacement.deleted_at.is_(None),
        )
    )
    if row is None:
        raise HTTPException(404, "未找到自定义替换素材")
    source_meta = row.staged_media if (staged and isinstance(row.staged_media, dict)) else None
    if source_meta:
        rel = source_meta.get("cover_key" if kind == "cover" else "storage_key")
    else:
        rel = row.cover_key if kind == "cover" else row.storage_key
    if not rel:
        raise HTTPException(404, "素材文件不存在")
    try:
        path = media_path(rel)
    except ValueError:
        raise HTTPException(404, "无效的素材路径") from None
    if not path.is_file():
        raise HTTPException(404, "素材文件已缺失")
    return path, ("image/jpeg" if kind == "cover" else "video/mp4")
