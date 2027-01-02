"""红脉工坊 v1.2 分层去字幕与静音清洗流水线。

策略（已由运营团队拍板确认）：
- **整段框架**（KOL/KOC推荐、一镜到底、街头采访、微剧情、福利促销 及 LOCKED 单镜）：保留原声与原字幕，不送云端擦除。
- **可局部替换镜头组/单镜**（`replace_policy in ("FREE", "GROUP_ONLY")`）：
  1. 合并相邻连续区间减少云端任务数；
  2. 调用火山 AI MediaKit `erase-video-subtitle-pro`（保护底部 10% 化妆品备案/免责文字）；
  3. FFmpeg 剥离音轨（`-an`）并严格按源视频帧率与帧数重对齐；
  4. 通过 `clip_library_media.verify(..., sound=False)` 强制门禁后落盘至 `CleanV1/{source_id}/v{version}/`。
- **失败零妥协**：任意可替换区间清洗失败即抛异常中断入库，绝不让带原字幕的可替换镜头流入原料库。
"""
from __future__ import annotations

import logging
import os
import threading
from collections.abc import Callable
from concurrent.futures import ThreadPoolExecutor
from fractions import Fraction
from pathlib import Path
from tempfile import TemporaryDirectory
from typing import Any

from app.services import clip_engine, clip_library_media
from app.services.clip_lab_storage import media_path
from app.services.v1_engine import frame_hygiene
from app.services.v1_engine.mediakit_client import DEFAULT_COMPLIANCE_SAFE_BOX, MediaKitClient, MediaKitError
from app.services.v1_engine.taxonomy import V1AnalysisResult

logger = logging.getLogger(__name__)

# Cap concurrent heavy CPU FFmpeg encodes & cloud subtitle erasures across all clip workers
ENCODE_SEM = threading.Semaphore(2)
_ENCODE_SEM = ENCODE_SEM
MEDIAKIT_ERASE_SEM = threading.Semaphore(max(1, int(os.getenv("CLIP_MEDIAKIT_ERASE_MAX_CONCURRENCY", "4"))))
CLEAN_UPLOAD_CRF = 21


def collect_replaceable_ranges(v1_result: V1AnalysisResult) -> list[tuple[int, int]]:
    """Collect and merge contiguous clean frame intervals that are locally replaceable."""
    shot_map = {s.index: s for s in v1_result.shots}
    hygiene = getattr(v1_result, "hygiene", None)
    raw_spans: list[tuple[int, int]] = []
    for fw in v1_result.frameworks:
        for g in fw.groups:
            group_rep = g.replace_policy in ("FREE", "GROUP_ONLY")
            for ix in g.shot_indices:
                shot = shot_map.get(ix)
                if not shot or shot.start_frame >= shot.end_frame:
                    continue
                if not (group_rep or shot.replace_policy in ("FREE", "GROUP_ONLY")):
                    continue
                cleaned = frame_hygiene.clean_shot_bounds(
                    shot.start_frame,
                    shot.end_frame,
                    hygiene,
                    apply_opening_cover=True,
                )
                if cleaned is not None:
                    raw_spans.append(cleaned)
    if not raw_spans:
        return []
    raw_spans.sort()
    merged: list[tuple[int, int]] = [raw_spans[0]]
    for a, b in raw_spans[1:]:
        pa, pb = merged[-1]
        if a <= pb:
            merged[-1] = (pa, max(pb, b))
        else:
            merged.append((a, b))
    return merged


def _expected_frame_times(source_index: dict[str, Any], start_frame: int, end_frame: int) -> list[float]:
    times = clip_library_media.clock(source_index)
    return times[start_frame:end_frame + 1]


def normalize_clean_silent_segment(
    erased_mp4: Path,
    source_index: dict[str, Any],
    start_frame: int,
    end_frame: int,
    out_mp4: Path,
) -> dict[str, Any]:
    """Strip audio and align cloud-erased video to exact source frame count & timestamps."""
    expected_frames = int(end_frame) - int(start_frame)
    expected_times = _expected_frame_times(source_index, start_frame, end_frame)
    if expected_frames <= 0 or len(expected_times) != expected_frames + 1:
        raise ValueError(f"无效的目标帧区间 [{start_frame}, {end_frame})")

    width = int(source_index.get("width") or 0)
    height = int(source_index.get("height") or 0)
    erased_info = clip_engine._index(erased_mp4)
    got_frames = int(erased_info["frame_count"])
    duration_sec = max(0.001, (expected_times[-1] - expected_times[0]) / 1000.0)
    exact_fps = Fraction(expected_frames / duration_sec).limit_denominator(100000)
    if source_index.get("fps"):
        src_fps = Fraction(float(source_index["fps"])).limit_denominator(100000)
        # Prefer exact source fps when frame duration matches closely
        if abs((expected_frames / float(src_fps)) - duration_sec) <= 0.05:
            exact_fps = src_fps

    # Build deterministic silent H.264 output aligned to [0, duration_sec) with exact frame count
    vf_parts: list[str] = []
    if width > 0 and height > 0:
        if int(erased_info.get("width") or width) != width or int(erased_info.get("height") or height) != height:
            vf_parts.append(f"scale={width}:{height}:force_original_aspect_ratio=decrease:force_divisible_by=2")
            vf_parts.append(f"pad={width}:{height}:(ow-iw)/2:(oh-ih)/2")
    vf_parts.append(f"fps={exact_fps.numerator}/{exact_fps.denominator}")
    # Handle slight ±1..3 frame cloud transcode drift deterministically
    vf_parts.append(f"tpad=stop_mode=clone:stop_duration=0.5")
    vf_parts.append(f"trim=start_frame=0:end_frame={expected_frames}")
    vf_parts.append("setpts=PTS-STARTPTS")
    vf_parts.append("setsar=1")
    vf_parts.append("format=yuv420p")

    out_mp4.parent.mkdir(parents=True, exist_ok=True)
    cmd = [
        clip_engine._tool("ffmpeg"),
        "-v", "error",
        "-nostdin",
        "-y",
        "-i", str(erased_mp4),
        "-an",
        "-vf", ",".join(vf_parts),
        "-map_metadata", "-1",
        "-fps_mode", "passthrough",
        "-enc_time_base:v", "1/90000",
        "-c:v", "libx264",
        "-threads:v", "3",
        "-preset", "veryfast",
        "-crf", "17",
        "-bf", "0",
        "-movflags", "+faststart",
        str(out_mp4),
    ]
    clip_engine._run(cmd)
    # Enforce hard gate matching clip_library_media.verify()
    verified_info = clip_library_media.verify(out_mp4, expected_times, sound=False)
    logger.info(
        "CleanV1 normalized [%d,%d) erased_frames=%d -> exact_frames=%d verified=%d has_audio=%s",
        start_frame, end_frame, got_frames, expected_frames,
        verified_info["frame_count"], verified_info["has_audio"],
    )
    return verified_info


def _clean_one_span(
    source_mp4: Path,
    source_index: dict[str, Any],
    dest_dir_rel: str,
    tmp: Path,
    mk: MediaKitClient,
    a: int,
    b: int,
    *,
    on_heartbeat: Callable[[str], None] | None = None,
) -> dict[str, Any]:
    rel_key = f"{dest_dir_rel}/seg_{a}_{b}_clean_silent.mp4"
    out_mp4 = media_path(rel_key)
    raw_seg = tmp / f"raw_{a}_{b}.mp4"
    erased_seg = tmp / f"erased_{a}_{b}.mp4"

    # Reuse already-verified clean file if this exact interval was already erased for this version
    if out_mp4.is_file() and out_mp4.stat().st_size > 0:
        try:
            expected_times = _expected_frame_times(source_index, a, b)
            clip_library_media.verify(out_mp4, expected_times, sound=False)
            return {
                "start_frame": a,
                "end_frame": b,
                "storage_key": rel_key,
                "stamp": clip_library_media.stamp(out_mp4),
                "engine": "mediakit-erase-pro-v5",
            }
        except Exception:
            out_mp4.unlink(missing_ok=True)

    try:
        # 1. Cut exact source segment at visually lossless crf=21 (much smaller & faster upload)
        with _ENCODE_SEM:
            clip_engine._encode(source_mp4, source_index, a, b, raw_seg, preview=False, crf=CLEAN_UPLOAD_CRF)

        # 2. Cloud subtitle erasure (protect bottom 10% compliance/filing strip)
        with MEDIAKIT_ERASE_SEM:
            erase_res = mk.erase_local_video(
                raw_seg,
                erased_seg,
                mode="Subtitle",
                model_version="v5",
                output_encode_mode="Quality",
                erase_ratio_location=DEFAULT_COMPLIANCE_SAFE_BOX,
                on_heartbeat=on_heartbeat,
            )

        # 3. Strip audio (-an) + align exact frame count & timestamps + hard verify gate
        with _ENCODE_SEM:
            normalize_clean_silent_segment(erased_seg, source_index, a, b, out_mp4)
        return {
            "start_frame": a,
            "end_frame": b,
            "storage_key": rel_key,
            "stamp": clip_library_media.stamp(out_mp4),
            "engine": erase_res["engine"],
            "task_id": erase_res["task_id"],
        }
    finally:
        for p in (raw_seg, erased_seg):
            try:
                p.unlink(missing_ok=True)
            except OSError:
                pass


def clean_material_replaceable_ranges(
    source_mp4: Path,
    source_index: dict[str, Any],
    source_id: int,
    version: int,
    v1_result: V1AnalysisResult,
    *,
    progress: Callable[[int], None] | None = None,
    client: MediaKitClient | None = None,
) -> list[dict[str, Any]]:
    """Run blocking cloud subtitle erasure + mute concurrently across replaceable ranges.

    Returns a list of clean segment metadata records ready for `catalog_v1.sync_source_assets`.
    Raises MediaKitError / ValueError immediately if any replaceable segment fails.
    """
    spans = collect_replaceable_ranges(v1_result)
    if not spans:
        logger.info("source=%s 无可局部替换区间，跳过云端去字幕", source_id)
        return []

    mk = client or MediaKitClient()
    total = len(spans)
    dest_dir_rel = f"CleanV1/{source_id}/v{version}"
    dest_dir = media_path(dest_dir_rel)
    dest_dir.mkdir(parents=True, exist_ok=True)
    prog_lock = threading.Lock()
    done_count = 0
    high_water = 78

    if progress:
        progress(high_water)

    def _emit_pct(pct: int) -> None:
        nonlocal high_water
        if not progress:
            return
        with prog_lock:
            if pct > high_water:
                high_water = pct
                progress(high_water)

    def _run_span(item: tuple[int, tuple[int, int]]) -> tuple[int, dict[str, Any]]:
        nonlocal done_count
        idx, (a, b) = item

        def _hb(_status: str) -> None:
            with prog_lock:
                cur_done = done_count
            pct = min(94, 78 + round((cur_done / total) * 16) + 1)
            _emit_pct(pct)

        rec = _clean_one_span(
            source_mp4, source_index, dest_dir_rel, tmp, mk, a, b, on_heartbeat=_hb,
        )
        with prog_lock:
            done_count += 1
            pct = 78 + round((done_count / total) * 17)
        _emit_pct(min(95, pct))
        return idx, rec

    with TemporaryDirectory(dir=dest_dir, ignore_cleanup_errors=True) as tmp_str:
        tmp = Path(tmp_str)
        if total == 1:
            results = [_run_span((0, spans[0]))[1]]
        else:
            with ThreadPoolExecutor(max_workers=min(3, total), thread_name_prefix="clean-v1") as pool:
                pairs = list(pool.map(_run_span, enumerate(spans)))
            pairs.sort(key=lambda kv: kv[0])
            results = [rec for _, rec in pairs]

    if progress:
        progress(96)
    return results
