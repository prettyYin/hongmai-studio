"""Build versioned, non-destructive clean footage from local screen OCR."""
from __future__ import annotations

import json
import os
import re
from contextlib import ExitStack
import zipfile
from bisect import bisect_left, bisect_right
from difflib import SequenceMatcher
from fractions import Fraction
from pathlib import Path
from tempfile import TemporaryDirectory
from uuid import uuid4

from app.services.clip_engine import (
    _INPUT_OPTIONS, _audio_trim, _encode, _index, _load_index, _run, _streams, _tool,
)

from app.services.clip_lab_storage import media_path

ENGINE = "propainter"
# Older finished files remain usable by the library and saved remix projects.
SAVED_ENGINES = {ENGINE: ENGINE, "mediakit": "mediakit-erase-video-subtitle-pro"}
PROTECTED = re.compile(r"备案|网备|妆特字|妆字|仅供参考|效果因人|仅为演示|AI生成|人工智能生成", re.I)


def overlay(row):
    text = row["text"].strip()
    x, y, right, bottom = row["box"]
    height = bottom-y
    if (row["confidence"] < .8 or not .016 <= height <= .09 or bottom >= .92
            or right-x < .055 or PROTECTED.search(re.sub(r"\s", "", text))):
        return None
    # Exclude small signs, packaging and text on clothing. Prefer horizontal
    # Chinese overlays, centred bilingual captions and short title cards.
    if len(re.findall("[一-鿿]", text)) < 2:
        if not (y >= .60 and x < .45 < right and len(text) > 5
                or y < .32 and text.endswith(("!", "！"))):
            return None
    if y < .60 and re.match(r"^\d{1,2}[:：]\d{2}", text):
        return None
    if .32 < y < .60 and not (.5 < y and height > .036):
        return None
    pad_x = .017
    pad_y = .005
    if y < .12:
        pad_x, pad_y = .058, .011  # title glows and decorative stars
    elif (x < .18 and right < .5) or bottom > .85:
        pad_x, pad_y = .036, .009  # labels with a coloured background
    return [max(0, x-pad_x), max(0, y-pad_y), min(1, right+pad_x), min(.92, bottom+pad_y)]


def plan_regions(rows: list[dict], times: list[float], cuts: list[int]):
    """Cover caption changes between neighbouring OCR probes (500 ms apart)."""
    boxes = [[] for _ in times]
    previous_title = None
    bounds = [0, *cuts, len(times)]
    for row in sorted(rows, key=lambda r: r["start_ms"]):
        region = overlay(row)
        if region is None:
            continue
        margin = (row["end_ms"]-row["start_ms"])/2
        sample = max(0, bisect_right(times, row["start_ms"]+margin)-1)
        shot = bisect_right(cuts, sample)
        first = max(bounds[shot], bisect_left(times, row["start_ms"]-margin))
        stop = min(bounds[shot+1], bisect_left(times, row["end_ms"]+margin))
        # Extend only if no OCR sample could fit between this probe and
        # the shot boundary. A caption should not spill onto the next shot.
        if times[sample]-times[bounds[shot]] <= 2*margin:
            first = bounds[shot]
        if times[bounds[shot+1]-1]-times[sample] <= 2*margin:
            stop = bounds[shot+1]
        # A fixed title can survive cuts yet disappear from OCR on a very
        # bright background. Bridge a short gap only when both ends agree.
        if row["box"][1] < .12 and len(row["text"]) >= 5:
            if times[sample]-times[bounds[shot]] <= 3*margin:
                first = bounds[shot]
            if previous_title:
                last, rect, end = previous_title
                gap = row["start_ms"] - last["end_ms"]
                if (0 < gap <= 4000 and max(abs(a-b) for a, b in zip(rect, region)) < .05
                        and SequenceMatcher(None, row["text"], last["text"]).ratio() >= .7):
                    first = min(first, end)
            previous_title = row, region, stop
        for frame in range(first, stop):
            boxes[frame].append(region)
    # A short insert may have no probe at all. Continue a caption lane only
    # when present immediately on both sides of that unsampled interval.
    prev = None
    for i, current in enumerate(boxes):
        lines = [r for r in current if .60 < r[1] < .85]
        if not lines:
            continue
        if prev is not None and i > prev+1 and times[i]-times[prev] < 500:
            for a in boxes[prev]:
                for b in lines:
                    if abs(a[1]-b[1]) < .015 and abs(a[3]-b[3]) < .015:
                        for j in range(prev+1, i):
                            boxes[j].extend([a, b])
                        break
        prev = i
    return boxes


def output_directory(data: dict | None) -> Path:
    """Only serve complete, locally stored files with a known scope."""
    if (not isinstance(data, dict) or data.get("engine") not in SAVED_ENGINES.values()
            or not isinstance(data.get("root"), str) or not data["root"].startswith("Clean/")
            or "shot" not in data or type(data.get("count")) is not int or data["count"] < 1
            or (data["shot"] is not None and (
                type(data["shot"]) is not int or data["shot"] < 1 or data["count"] != 1))):
        raise ValueError("去字幕任务记录不完整，无法定位成品，请核对原任务")
    names = ["clean.mp4"]
    if data["shot"] is None:
        names.extend(["preview.mp4", "clips.zip"])
    try:
        folder = media_path(data["root"])
        if (folder.is_relative_to(media_path("Clean"))
                and all((folder / name).is_file() and (folder / name).stat().st_size for name in names)):
            return folder
    except (ValueError, OSError):
        pass
    raise ValueError("本机缺少去字幕成品，请核对原任务或恢复文件")


def _verify(path, count, sound):
    streams = _streams(path)
    video = next((s for s in streams if s["codec_type"] == "video"), {})
    if (int(video.get("nb_frames") or 0) != count
            or sound and not any(s["codec_type"] == "audio" for s in streams)):
        raise RuntimeError("去字幕文件帧数或音轨不完整，请重试")


def package(source: Path, work: Path, dest: Path, source_id: int, name: str,
            version: int, cuts: list[int], progress, *, protected=()) -> dict:
    """Split at forced IDRs losslessly. Keep even a single-frame shot."""
    info = _load_index(work)
    pts = info["frame_pts"] + [info["end_pts"]]
    times = info["frame_times_ms"] + [info["duration_ms"]]
    bounds = [0, *cuts, info["frame_count"]]
    silent = dest / "render.mp4"
    clean = dest / "clean.mp4"
    preview = dest / "preview.mp4"
    clips = dest / "clips"
    clips.mkdir(exist_ok=True)
    ffmpeg = [_tool("ffmpeg"), "-v", "error", "-nostdin", "-y", "-filter_threads", "1"]

    def mux(video, target, start, stop):
        audio = []
        if info["has_audio"]:
            audio = [*_INPUT_OPTIONS, "-i", str(source)]
        _run([*ffmpeg, "-copyts", "-i", str(video), *audio, "-map", "0:v:0", "-c:v", "copy",
              *_audio_trim(info, pts[start], pts[stop], 1),
              "-map_metadata", "-1", "-movflags", "+faststart", str(target)])
        _verify(target, stop-start, info["has_audio"])

    progress(85)
    mux(silent, clean, 0, bounds[-1])
    tb = Fraction(*info["time_base"])
    _run([*ffmpeg, "-i", str(silent), "-an", "-vf",
          "scale=w='min(iw,960)':h='min(ih,960)':force_original_aspect_ratio=decrease:force_divisible_by=2",
          "-fps_mode", "passthrough", "-enc_time_base:v", str(tb), "-c:v", "libx264",
          "-preset", "veryfast", "-crf", "20", "-threads:v", "3", "-bf", "0", "-g", "30",
          "-pix_fmt", "yuv420p", "-movflags", "+faststart", str(preview)])
    _verify(preview, bounds[-1], False)
    progress(90)
    segments = []
    with TemporaryDirectory(dir=dest) as tmp:
        if cuts:
            _run([*ffmpeg, "-i", str(silent), "-map", "0:v:0", "-c:v", "copy",
                  "-f", "segment", "-segment_frames", ",".join(map(str, cuts)),
                  "-reset_timestamps", "1", "-segment_start_number", "1",
                  str(Path(tmp) / "%08d.mp4")])
        for n, (start, end) in enumerate(zip(bounds, bounds[1:]), 1):
            filename = f"clip_{n:08d}.mp4"
            mux(Path(tmp) / f"{n:08d}.mp4" if cuts else silent, clips / filename, start, end)
            segments.append({
                "index": n, "start_frame": start, "end_frame": end,
                "start_ms": times[start], "end_ms": times[end], "file": filename,
                "excluded": False, "keep_original": any(a <= start and end <= b for a, b in protected),
            })
            progress(90 + n*8//(len(cuts)+1))
    manifest = {
        "original_name": name, "source_id": source_id, "version": version, "engine": ENGINE,
        "range_convention": "[start_frame, end_frame)", "frame_origin": 0,
        "has_audio": info["has_audio"], "cuts": cuts, "segments": segments, "protected": protected,
    }
    path = dest / "manifest.json"
    path.write_text(json.dumps(manifest, ensure_ascii=False, indent=2), encoding="utf-8")
    with zipfile.ZipFile(dest / "clips.zip", "w", compression=zipfile.ZIP_STORED) as archive:
        archive.write(path, path.name)
        for segment in segments:
            archive.write(clips / segment["file"], segment["file"])
    silent.unlink()
    return {"engine": ENGINE, "count": len(segments)}


def frame_jpeg(path: Path, times: list[float], n: int) -> bytes:
    """The rendered MP4 starts at zero and uses the original frame clock."""
    if not 0 <= n < len(times):
        raise IndexError
    # Accurate input seeking discards every frame before the requested
    # timestamp. Seek between the previous and requested PTS to avoid rounding.
    at = (times[n-1] + times[n]) / 2000 if n else 0
    data = _run([
        _tool("ffmpeg"), "-v", "error", "-nostdin", *_INPUT_OPTIONS, "-ss", f"{at:.9f}",
        "-i", str(path), "-an", "-frames:v", "1", "-c:v", "mjpeg", "-q:v", "2",
        "-vf", "scale=iw:ih:out_range=full,format=yuvj420p", "-f", "image2pipe", "pipe:1",
    ])
    if not data:
        raise RuntimeError("无法解码去字幕帧")
    return data


def _render(pieces, dest, info, first, end, cuts):
    """Rebuild the original frame clock after per-shot constant-rate inpainting."""
    from app.services.clip_library_media import clock
    from app.services.clip_remix_media import _clock_expr

    times = clock(info)
    expected = [t - times[first] for t in times[first:end+1]]
    if len(pieces) == 1:
        inputs = [*_INPUT_OPTIONS, "-i", str(pieces[0])]
    else:
        listing = dest / "shots.txt"
        listing.write_text("".join(f"file '{path.name}'\n" for path in pieces), encoding="ascii")
        # A change in colour metadata between painted and retained shots would
        # reinitialise setpts and restart its frame counter at zero.
        inputs = ["-reinit_filter", "0", "-f", "concat", "-safe", "1", "-i", str(listing)]
    graph = dest / "clock.txt"
    tb = Fraction(*info["time_base"])
    pts = (info["frame_pts"] + [info["end_pts"]])[first:end+1]
    step = pts[1] - pts[0]
    if all(b-a == step for a, b in zip(pts, pts[1:])):
        expression = f"settb={tb},setpts=N*{step}"
    else:
        expression = "settb=AVTB,setpts='" + _clock_expr(expected[:-1]) + "'"
    graph.write_text(expression, encoding="ascii")
    last = (expected[-1] - expected[-2]) / 1000
    duration = f"setts=duration='if(eq(N,{end-first-1}),round({last:.9f}/TB),DURATION)'"
    force = ["-force_key_frames", ",".join(f"{times[c]/1000:.8f}" for c in cuts)] if cuts else []
    silent = dest / "render.mp4"
    _run([_tool("ffmpeg"), "-nostdin", "-v", "error", *inputs, "-map", "0:v:0", "-an",
          "-filter_threads", "1",
          "-/filter:v", str(graph), "-fps_mode", "passthrough", "-bsf:v", duration,
          "-enc_time_base:v", str(tb), "-c:v", "libx264",
          "-threads", "3", "-preset", "veryfast", "-crf", "16", "-bf", "0",
          "-pix_fmt", "yuv420p", *force, str(silent)])
    actual = clock(_index(silent))
    if len(actual) != len(expected) or any(abs(t - ref) > 3 for t, ref in zip(actual, expected)):
        raise ValueError("本地去字幕后帧数或时间与原片不符，已停止发布")
    return silent


def process(source, revision, request, progress):
    from app.config import settings
    from app.services import clip_captions

    if not settings.CLIP_CLEAN:
        raise ValueError("未启用本地去字幕")
    work = media_path(source.work_key)
    original = media_path(source.storage_key)
    info = _load_index(work)
    bounds = [0, *revision.cuts, info["frame_count"]]
    shot, protected = request["shot"], request.get("protected", [])
    if shot is not None and (type(shot) is not int or not 1 <= shot < len(bounds) or protected):
        raise ValueError("单镜去字幕范围错误")
    if any(a not in bounds or b not in bounds or a >= b for a, b in protected):
        raise ValueError("保留原片范围与镜头边界不符")
    if shot is not None:
        bounds = bounds[shot-1:shot+1]
    key = f"Clean/{source.id}/v{revision.version}/{uuid4().hex}"
    target = media_path(key)
    target.parent.mkdir(parents=True, exist_ok=True)
    with TemporaryDirectory(dir=target.parent) as tmp:
        folder = Path(tmp)
        dest = folder / "publish"
        dest.mkdir()
        pieces = []
        with ExitStack() as stack:
            processors = clip_captions.processors(stack)
            for i, (a, b) in enumerate(zip(bounds, bounds[1:])):
                progress(5 + 70*i//(len(bounds)-1))
                piece = folder / f"shot-{i}.mp4"
                keep = any(start <= a and b <= stop for start, stop in protected)
                if keep or not clip_captions.clean(original, a, b, piece, *processors, library=True):
                    _encode(original, dict(info, has_audio=False), a, b, piece)
                pieces.append(piece)
        progress(78)
        first, end = bounds[0], bounds[-1]
        silent = _render(pieces, folder, info, first, end, bounds[1:-1])
        if shot is None:
            silent.replace(dest / "render.mp4")
            result = package(original, work, dest, source.id, source.original_name,
                             revision.version, revision.cuts, progress, protected=protected)
        else:
            pts = info["frame_pts"] + [info["end_pts"]]
            _run([_tool("ffmpeg"), "-nostdin", "-v", "error", "-copyts", "-i", str(silent),
                  *_INPUT_OPTIONS, "-i", str(original), "-map", "0:v:0", "-c:v", "copy",
                  *_audio_trim(info, pts[first], pts[end], 1), "-map_metadata", "-1",
                  "-movflags", "+faststart", str(dest / "clean.mp4")])
            _verify(dest / "clean.mp4", end-first, info["has_audio"])
            result = {"engine": ENGINE, "count": 1}
        dest.replace(target)
    return {**result, "root": key, "shot": shot, "protected": protected}
