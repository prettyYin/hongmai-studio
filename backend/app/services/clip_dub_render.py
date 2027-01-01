"""Map source-time dialogue into the final interleaved frame and sample clocks."""
from bisect import bisect_left, bisect_right
from contextlib import ExitStack
import os
import re

from app.services import clip_captions as captions, clip_dub as dub, clip_library_media as media
from app.services.clip_lab_storage import media_path


def build(inputs, plan, result, folder, w, h):
    """Every cue gets exactly one overlay, even across many different picture cuts."""
    from app.services.clip_remix_media import _clock_expr
    edits = result["dialogue"]
    segments = []
    shift = 0.
    for r in plan.positions:
        v = r.replacement
        if v and (v.whole or v.custom_audio_mode == "donor"):
            if v.custom_id:
                segments.append((f"custom:{r.start_frame}", 0.0, v.duration_ms, shift))
            else:
                movie = inputs.movies[v.source_id]
                start = movie.times[v.start_frame]
                place = f"{r.start_frame}/{v.asset_id}"
                segments.append((place, start, movie.times[v.end_frame], r.start_ms+shift-start))
            shift += v.duration_ms-(r.end_ms-r.start_ms)
        else:
            segments.append(("local" if v else "main", r.start_ms, r.end_ms, shift))

    tracks, events, clean = [], {}, []
    for key, e in sorted(edits.items(), key=lambda item: (item[1]["place"], item[1]["start_ms"])):
        movie = inputs.movies[e["source"]]
        work = media_path(movie.source.work_key)
        filename, stamp, duration, stems = result["recordings"][key]
        if not re.fullmatch(r"[a-f0-9]{64}\.wav", filename):
            raise ValueError("配音文件无效")
        path = media_path(f"Cache/remix-speech/{movie.source.id}/{filename}")
        if not path.exists() or media.stamp(path) != stamp or dub.mix_stamp(movie) != stems:
            raise ValueError(f"第 {e['shot']} 镜配音或分轨发生变化，请重新试听")
        a, b = e["start_ms"], max(e["end_ms"], e["start_ms"]+duration)
        parts = [(kind, lo, hi, delta) for kind, lo, hi, delta in segments if a < hi and b > lo and
                 (e["place"] == kind or e["place"] == "main" and kind == "local")]
        if not parts or a < parts[0][1]-1 or b > parts[-1][2]+1 or any(
                abs(dt-parts[0][3]) > .01 for _, _, _, dt in parts):
            raise ValueError("口播跨越换段边界，请核对声源")
        shift = parts[0][3]
        try:
            sound = dub.mix(movie, e, path)
        except ValueError as exc:
            raise ValueError(f"第 {e['shot']} 镜「{e['text'][:24]}」{exc}") from exc
        start = round((a+shift)*48)
        tracks.append((start, start+len(sound), sound))
        events.setdefault((work, shift), []).append([a, a+duration, e["text"], e["original"]])
        for kind, lo, hi, dt in parts:
            if kind == "local":
                continue
            # Process only the original spoken caption and keep the untouched frames.
            clock = movie.times
            x = max(bisect_left(clock, lo), bisect_right(clock, a)-1)
            y = min(bisect_left(clock, hi), bisect_left(clock, b))
            if x >= y:
                continue
            if (clean and clean[-1][0] is movie and clean[-1][3] == dt and
                    (x < clean[-1][2] or x == clean[-1][2] and y-clean[-1][1] <= 120)):
                clean[-1][2] = max(y, clean[-1][2])
                clean[-1][4].append(e["original"])
            else:
                clean.append([movie, x, y, dt, [e["original"]]])
    overlays = []
    for j, ((work, shift), items) in enumerate(events.items()):
        name = f"dub-{j}.ass"
        captions.script(work, items, folder/name, w, h, shift=shift)
        overlays.append(f"ass={name}")
    patches = []
    if clean:
        import logging
        from pathlib import Path
        ocr = os.environ.get("CLIP_OCR_PYTHON") or "E:/Environment/ocr-venv/Scripts/python.exe"
        if not Path(ocr).is_file():
            logging.getLogger(__name__).warning("OCR Python 环境不存在 (%s)，跳过旧字幕擦除 patch，仅叠加新字幕与克隆人声", ocr)
        else:
            try:
                with ExitStack() as stack:
                    detector, painter = captions.processors(stack, ocr)
                    for j, (movie, x, y, dt, originals) in enumerate(clean):
                        src = media_path(movie.source.storage_key)
                        dest = folder/f"repair-{j}.mp4"
                        if captions.clean(src, x, y, dest, detector, painter, originals=originals):
                            times = [v+dt for v in movie.times[x:y]]
                            patches.append((dest, times[0], times[-1], _clock_expr(times)))
            except Exception:
                logging.getLogger(__name__).warning("旧字幕擦除 patch 失败，已降级保留新字幕与克隆人声", exc_info=True)
                patches = []
    return tracks, overlays, patches


def audio(graph, args, n, tracks, folder, duration):
    # All clips have been concatenated at 48 kHz. Replace only the selected
    # samples, then split once for the full-size output and the proxy.
    parts, inputs = [], []
    cursor = 0
    total = round(duration*48)
    for lo, hi, samples in sorted(tracks, key=lambda t: t[0]):
        if lo < cursor or hi > total+48:
            raise ValueError("配音超出时间范围或与下一句重叠")
        if cursor < lo:
            parts.append((cursor, lo, None))
        file = folder/f"mix-{n}.wav"
        file.write_bytes(dub.encode(samples[:total-lo]))
        args.extend(["-protocol_whitelist", "file", "-f", "wav", "-i", str(file)])
        parts.append((lo, hi, n))
        n += 1
        cursor = hi
    if cursor < total:
        parts.append((cursor, total, None))
    count = sum(i is None for _, _, i in parts)
    if count:
        graph.append(f"[bed]asplit={count}"+"".join(f"[dry{j}]" for j in range(count)))
    else:
        graph.append("[bed]anullsink")
    dry = 0
    for j, (lo, hi, idx) in enumerate(parts):
        if idx is None:
            graph.append(f"[dry{dry}]atrim=start_sample={lo}:end_sample={hi},asetpts=PTS-STARTPTS[cut{j}]")
            dry += 1
        else:
            graph.append(f"[{idx}:a]asetpts=PTS-STARTPTS[cut{j}]")
        inputs.append(f"[cut{j}]")
    graph.append("".join(inputs)+f"concat=n={len(parts)}:v=0:a=1,asplit=2[audio0][audio1]")


def video(graph, args, n, overlays, patches, base):
    from app.services import clip_engine as engine
    parts = ["[plain]"]
    if patches:
        omit = "+".join(f"between(pts,{round(a*1000)-1},{round(b*1000)+1})" for _, a, b, _ in patches)
        graph.append(f"[timeline]settb=AVTB,select='not({omit})'[plain]")
        for j, (path, _, _, expr) in enumerate(patches):
            args.extend([*engine._INPUT_OPTIONS, "-i", str(path)])
            graph.append(f"[{n}:v]settb=AVTB,setpts='{expr}',{base}[patch{j}]")
            parts.append(f"[patch{j}]")
            n += 1
        combine = "".join(parts)+f"interleave=n={len(parts)}:duration=longest"
    else:
        combine = "[timeline]null"
    graph.append(combine+","+",".join(overlays)+",split[master][small]")
    return n
