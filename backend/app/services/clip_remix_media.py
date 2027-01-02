"""Render local picture edits and intact audiovisual inserts on one output clock."""
from __future__ import annotations

import logging
import os
from bisect import bisect_left
from fractions import Fraction
from pathlib import Path
from tempfile import TemporaryDirectory
from uuid import uuid4

from app import database
from app.models import ClipJob
from app.services import clip_engine as engine, clip_library_media as media, clip_remix
from app.services.clip_lab_storage import media_path

# Ad-delivery HD preset: balanced sharpness & ~60% smaller files vs CRF 17 for faster downloads.
MASTER_OUTPUT_CRF = max(14, min(30, int(os.getenv("CLIP_REMIX_CRF", "21"))))
MASTER_OUTPUT_MAXRATE = (os.getenv("CLIP_REMIX_MAXRATE", "6M") or "").strip()
MASTER_OUTPUT_BUFSIZE = (os.getenv("CLIP_REMIX_BUFSIZE", "12M") or "").strip()


def _audio(path, info):
    if not info["has_audio"]:
        return ["-an"], None
    audio = next(s for s in engine._probe(path, "-show_entries",
                 "stream=index,codec_name,start_pts,duration_ts,time_base")["streams"]
                 if s["index"] == info["audio_stream"])
    # Preserve AAC packets (including encoder delay) when already aligned. Otherwise
    # decode the target track once, preserving any initial gap or trailing silence.
    duration = audio.get("duration_ts", 0) * Fraction(audio["time_base"])
    if (info["frame_pts"][0] == 0 and audio["codec_name"] == "aac" and audio.get("start_pts") == 0
            and abs(duration - info["end_pts"] * Fraction(*info["time_base"])) <= .05):
        return ["-map", f"0:{info['audio_stream']}", "-c:a", "copy"], duration
    return engine._audio_trim(info, info["frame_pts"][0], info["end_pts"]), None


def _clock_expr(times, start=0):
    if len(times) == 1:
        return str(round(times[0]*1000))
    mid = len(times)//2
    return (f"if(lt(N,{start+mid}),{_clock_expr(times[:mid], start)},"
            f"{_clock_expr(times[mid:], start+mid)})")


def _soundtrack(graph, parts, *, dub=False):
    # Preserve contiguous speech across local edits. Only whole inserts
    # switch the source. Cut against sample time, without changing speed.
    pins = []
    for n, (i, info, a, b) in enumerate(parts):
        pts = info["frame_pts"]
        first, stop = pts[a], pts[b] if b < len(pts) else info["end_pts"]
        seconds = float((stop-first)*Fraction(*info["time_base"]))
        pin = f"[{i}:{info['audio_stream']}]" if info["has_audio"] else ""
        expr = engine._audio_filter(info, first, stop)
        fade = min(.004, seconds/4)
        if n:
            expr += f",afade=t=in:d={fade:.7f}"
        if n+1 < len(parts):
            expr += f",afade=t=out:st={seconds-fade:.7f}:d={fade:.7f}"
        graph.append(f"{pin}{expr},aformat=sample_rates=48000:channel_layouts=stereo[voice{n}]")
        pins.append(f"[voice{n}]")
    target = "[bed]" if dub else ",asplit=2[audio0][audio1]"
    graph.append("".join(pins) + f"concat=n={len(parts)}:v=0:a=1"+target)


def _load_source_black_spans(source, main) -> list[dict]:
    if main is None or getattr(main, "revision", None) is None:
        return []
    try:
        from app.services.v1_engine import catalog_v1

        with database.SessionLocal() as db:
            payload = catalog_v1.latest_v1_payload(db, source.id, main.revision.id)
        if isinstance(payload, dict):
            hygiene = payload.get("hygiene")
            if isinstance(hygiene, dict):
                return list(hygiene.get("black_spans") or [])
    except Exception:
        pass
    return []


def _subtract_spans(a: int, b: int, spans: list[tuple[int, int]]) -> list[tuple[str, int, int]]:
    """Split [a, b) into ('keep', x, y) and ('cut', x, y) segments."""
    out: list[tuple[str, int, int]] = []
    cur = a
    for sa, sb in spans:
        if sb <= cur:
            continue
        if sa >= b:
            break
        if sa > cur:
            out.append(("keep", cur, sa))
        cut_a = max(cur, sa)
        cut_b = min(b, sb)
        if cut_b > cut_a:
            out.append(("cut", cut_a, cut_b))
        cur = cut_b
    if cur < b:
        out.append(("keep", cur, b))
    return out


def _nearest_valid_frame(
    ba: int, bb: int, kind: str, frame_count: int, all_black: set[int],
) -> int | None:
    if kind == "tail_black":
        order = [*range(ba - 1, -1, -1), *range(bb, frame_count)]
    else:
        order = [*range(bb, frame_count), *range(ba - 1, -1, -1)]
    for f in order:
        if f not in all_black:
            return f
    return None


def _split_cover_pieces(
    ka: int, kb: int, cover_spans: list[tuple[int, int, str]], frame_count: int, all_black: set[int],
) -> list[tuple[str, int, int, int | None]]:
    out: list[tuple[str, int, int, int | None]] = []
    cur = ka
    for ba, bb, kind in cover_spans:
        if bb <= cur:
            continue
        if ba >= kb:
            break
        if ba > cur:
            out.append(("normal", cur, ba, None))
        ca, cb = max(cur, ba), min(kb, bb)
        if cb > ca:
            ref_f = _nearest_valid_frame(ba, bb, kind, frame_count, all_black)
            if ref_f is None:
                logging.getLogger(__name__).warning(
                    "No non-black reference frame found for cover span [%d, %d)", ca, cb
                )
                out.append(("normal", ca, cb, None))
            else:
                out.append(("cover", ca, cb, ref_f))
        cur = cb
    if cur < kb:
        out.append(("normal", cur, kb, None))
    return out


def render(source, plan, clips, output, preview, progress, *, main=None, inputs=None, result=None, black_spans=None):
    info = engine._load_index(media_path(source.work_key))
    path = media_path(source.storage_key)
    clock = media.clock(info)
    frame_count = int(info["frame_count"])
    w, h = (info[k] + info[k] % 2 for k in ("width", "height"))
    base = f"pad={w}:{h}:(ow-iw)/2:(oh-ih)/2,setsar=1,format=yuv420p"
    source_args = [*engine._INPUT_OPTIONS, "-i", str(path)]
    graph, pins, keep, expected = [], [], [], []
    pieces = {c["at"]: c["files"] for c in clips}
    painted, captions = {}, False
    edits = (result or {}).get("dialogue", {})
    if main is not None:
        from app.services import clip_captions
        painted, captions = clip_captions.prepare(main, plan, clips, output.parent, w, h, progress, edited=edits)
    if edits:
        from app.services import clip_dub_render
        tracks, overlays, patches = clip_dub_render.build(inputs, plan, result, output.parent, w, h)

    raw_black = black_spans if black_spans is not None else (_load_source_black_spans(source, main) if main is not None else [])
    cut_raw: list[tuple[int, int]] = []
    cover_spans: list[tuple[int, int, str]] = []
    all_black: set[int] = set()
    for sp in raw_black or []:
        ba = max(0, min(frame_count, int(sp["start_frame"])))
        bb = max(ba, min(frame_count, int(sp["end_frame"])))
        if bb <= ba:
            continue
        all_black.update(range(ba, bb))
        if sp.get("action") == "cover":
            cover_spans.append((ba, bb, str(sp.get("kind") or "head_black")))
        else:
            cut_raw.append((ba, bb))
    cut_raw.sort()
    cut_spans: list[tuple[int, int]] = []
    for sa, sb in cut_raw:
        if cut_spans and sa <= cut_spans[-1][1]:
            cut_spans[-1] = (cut_spans[-1][0], max(cut_spans[-1][1], sb))
        else:
            cut_spans.append((sa, sb))
    cover_spans.sort()

    shift, voice, sound_start = 0., [], 0
    next_input_idx = 1
    cover_pin_idx = 0
    audio_cut_used = False
    for row in plan.positions:
        a, b, v = row.start_frame, row.end_frame, row.replacement
        if not v:
            for seg_kind, sa, sb in _subtract_spans(a, b, cut_spans):
                if seg_kind == "cut":
                    if sa > sound_start:
                        voice.append((0, info, sound_start, sa))
                    sound_start = sb
                    audio_cut_used = True
                    shift -= (clock[sb] - clock[sa])
                    continue
                for pkind, pa, pb, ref_f in _split_cover_pieces(sa, sb, cover_spans, frame_count, all_black):
                    if pkind == "normal":
                        expected.extend(t + shift for t in clock[pa:pb])
                        if keep and keep[-1][1] == pa and abs(keep[-1][2] - shift) < 1e-6:
                            keep[-1] = (keep[-1][0], pb, shift)
                        else:
                            keep.append((pa, pb, shift))
                    else:
                        assert ref_f is not None
                        mapped = [t + shift for t in clock[pa:pb]]
                        expected.extend(mapped)
                        pts = info["frame_pts"]
                        previous = bisect_left(info["keyframes"], ref_f) - 1
                        source_args.extend(engine._INPUT_OPTIONS)
                        if previous > 0:
                            seek = pts[info["keyframes"][previous]] * Fraction(*info["time_base"])
                            source_args.extend(["-seek_timestamp", "1", "-ss", f"{float(seek):.9f}"])
                        source_args.extend(["-i", str(path)])
                        inp_idx = next_input_idx
                        next_input_idx += 1
                        cover_pin_idx += 1
                        loop_count = max(0, pb - pa - 1)
                        graph.append(
                            f"[{inp_idx}:{info['video_stream']}]trim=start_pts={pts[ref_f]}:end_pts={pts[ref_f]+1},"
                            f"settb=AVTB,setpts=PTS-STARTPTS,loop=loop={loop_count}:size=1:start=0,"
                            f"setpts='{_clock_expr(mapped)}',{base}[cov{cover_pin_idx}]"
                        )
                        pins.append(f"[cov{cover_pin_idx}]")
            continue
        whole = getattr(v, "whole", None)
        is_donor_audio = bool(whole or getattr(v, "custom_audio_mode", None) == "donor")
        skip_captions = bool(is_donor_audio or getattr(v, "custom_has_subtitles", False))
        if is_donor_audio and len(pieces[a]) != 1:
            raise ValueError(clip_remix.UNAVAILABLE)
        for part in pieces[a]:
            file = media_path(part["key"])
            if media.stamp(file) != part["stamp"]:
                raise ValueError(clip_remix.STALE)
            idx = media._published_index(file, part["stamp"])
            local = media.clock(idx)
            x, y = part["start"] - part["base"], part["end"] - part["base"]
            if not 0 <= x < y < len(local):
                raise ValueError(clip_remix.UNAVAILABLE)
            # Normalize every slice against one donor clock, including VFR and cross-file views.
            offset = part["offset_ms"]
            factor = 1 if is_donor_audio else (clock[b] - clock[a]) / v.duration_ms
            first = clock[a] + offset * factor
            factor *= part.get("stretch", 1)
            mapped = [first + (t-local[x])*factor for t in local[x:y]]
            expected.extend(t+shift for t in mapped)
            expression = f"round((PTS-STARTPTS)*{factor:.14f}+{first*1000:.6f})"
            if fixed := painted.get((part["key"], x, y)):
                file, idx = fixed
                x, y = 0, y-x
                expression = "'" + _clock_expr(mapped) + "'"
            i = next_input_idx
            next_input_idx += 1
            if is_donor_audio:
                if a > sound_start:
                    voice.append((0, info, sound_start, a))
                voice.append((i, idx, x, y))
                sound_start = b
            pts = idx["frame_pts"]
            stop = pts[y] if y < len(pts) else idx["end_pts"]
            previous = bisect_left(idx["keyframes"], x) - 1
            source_args.extend(engine._INPUT_OPTIONS)
            if previous > 0:
                seek = pts[idx["keyframes"][previous]] * Fraction(*idx["time_base"])
                source_args.extend(["-seek_timestamp", "1", "-ss", f"{float(seek):.9f}"])
            source_args.extend(["-i", str(file)])
            graph.append(
                f"[{i}:{idx['video_stream']}]trim=start_pts={pts[x]}:end_pts={stop},"
                f"settb=AVTB,setpts={expression},"
                f"scale={w}:{h}:force_original_aspect_ratio=decrease:force_divisible_by=2,{base}"
                + (",ass=voice.ass" if captions and not skip_captions else "")
                + f",setpts=PTS+({round(shift*1000)})[d{i}]")
            pins.append(f"[d{i}]")
        if is_donor_audio:
            shift += v.duration_ms - (clock[b]-clock[a])
    expected.append(clock[-1]+shift)
    if (not pins and not keep and not edits) or any(a >= b for a, b in zip(expected, expected[1:])):
        raise ValueError("替换时间范围不完整，请重新匹配")
    if keep:
        expr = "+".join(f"between(n,{a},{b-1})" for a, b, _ in keep)
        offsets = "".join(f"+between(PTS,{round(clock[a]*1000)-2},{round(clock[b]*1000)-3})*({round(delta*1000)})"
                          for a, b, delta in keep if delta)
        graph.append(f"[0:{info['video_stream']}]select='{expr}',setpts=PTS-{info['frame_pts'][0]},"
                     f"settb=AVTB,setpts='PTS{offsets}',{base}[original]")
        pins.append("[original]")
    # Interleave by absolute PTS. concat would guess segment durations at VFR cut points.
    combine = f"interleave=n={len(pins)}:duration=longest" if len(pins) > 1 else "null"
    graph.append("".join(pins) + combine + ("[timeline]" if edits else ",split[master][small]"))
    if edits:
        n = clip_dub_render.video(graph, source_args, next_input_idx, overlays, patches, base)
        if not voice:
            voice.append((0, info, 0, info["frame_count"]))
            sound_start = info["frame_count"]
    scale = "scale=960:960:force_original_aspect_ratio=decrease:force_divisible_by=2" if max(w, h) > 960 else "null"
    graph.append(f"[small]{scale}[proxy]")
    sound = info["has_audio"]
    if voice or audio_cut_used:
        if sound_start < info["frame_count"]:
            voice.append((0, info, sound_start, info["frame_count"]))
        sound = any(item["has_audio"] for _, item, _, _ in voice)
        if not sound and edits:
            raise ValueError("当前画面缺少可用音轨，无法应用配音")
        if sound and voice:
            _soundtrack(graph, voice, dub=bool(edits))
            if edits:
                clip_dub_render.audio(graph, source_args, n, tracks, output.parent, expected[-1])
        audio, copied_seconds = ["-an"], None
    else:
        audio, copied_seconds = _audio(path, info)
    script = output.with_suffix(".filters")
    script.write_text(";".join(graph), encoding="utf8")
    # Preserve each PTS and set the final packet duration explicitly (there is no next PTS).
    last_ticks = round((expected[-1] - expected[-2]) * 90)
    def encode(pin, dest, crf, *, maxrate="", bufsize=""):
        track = (["-map", "[audio0]" if dest == output else "[audio1]", "-c:a", "aac", "-b:a", "160k"]
                 if voice and sound else audio)
        vbv = (["-maxrate", maxrate, "-bufsize", bufsize or maxrate] if maxrate else [])
        return ["-map", pin, *track, "-map_metadata", "-1", "-fps_mode", "passthrough",
                "-bsf:v", f"setts=duration='if(eq(N,{len(expected)-2}),{last_ticks},DURATION)'",
                "-enc_time_base:v", "1/90000", "-c:v", "libx264",
                "-preset", "veryfast", "-threads:v", "3", "-crf", str(crf), *vbv, "-bf", "0", "-g", "48",
                "-movflags", "+faststart", str(dest)]
    progress(30)
    engine._run([engine._tool("ffmpeg"), "-nostdin", "-v", "error", "-copyts", *source_args,
                 "-filter_complex_threads", "1", "-/filter_complex", str(script),
                 *encode("[master]", output, MASTER_OUTPUT_CRF,
                         maxrate=MASTER_OUTPUT_MAXRATE, bufsize=MASTER_OUTPUT_BUFSIZE),
                 *encode("[proxy]", preview, 23)], cwd=output.parent)
    progress(78)
    media.verify(output, expected, sound, copied_seconds=copied_seconds)
    progress(90)
    media.verify(preview, expected, sound, copied_seconds=copied_seconds)
    return len(expected) - 1


def process(job_id, progress):
    with database.SessionLocal() as db:
        job = db.get(ClipJob, job_id)
        inputs, plan = clip_remix.validate(db, job)
        source, result = inputs.main.source, job.result
        db.expunge_all()
    progress(15)
    folder = f"Remixes/{job_id}/{uuid4().hex}"
    root = media_path(folder)
    root.mkdir(parents=True)
    with TemporaryDirectory(dir=root) as temp:
        full, proxy = Path(temp) / "movie.mp4", Path(temp) / "preview.mp4"
        count = render(source, plan, result["inputs"]["clips"], full, proxy, progress, main=inputs.main,
                       inputs=inputs, result=result)
        with database.SessionLocal() as db:
            clip_remix.validate(db, db.get(ClipJob, job_id))
        for file in (full, proxy):
            file.replace(root / file.name)
    return dict(result, folder=folder, frame_count=count,
                files={name: media.stamp(root / name) for name in ("movie.mp4", "preview.mp4")})
