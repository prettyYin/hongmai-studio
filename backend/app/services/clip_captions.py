"""Rebuild spoken captions on donor pictures, on the original movie's clock."""
from __future__ import annotations

import json
import os
import re
from bisect import bisect_left, bisect_right
from collections import OrderedDict
from contextlib import ExitStack
from difflib import SequenceMatcher
from pathlib import Path

import cv2
import numpy as np

from app.services import clip_clean, clip_engine as engine, clip_library_media as media
from pathlib import Path
Processor = None
ROOT = Path(__file__).resolve().parents[2]
from app.services.clip_lab_storage import media_path


# The single render worker can reuse successful scans across a batch. Never
# cache repaired media or negative results. A new file stamp forces a rescan.
_verified = OrderedDict()


def spoken(lines, positions):
    """Keep one cue across cuts. Only donor video streams get the ASS filter."""
    spans = [
        (p.start_ms, p.end_ms)
        for p in positions
        if p.replacement
        and not getattr(p.replacement, "whole", None)
        and getattr(p.replacement, "custom_audio_mode", None) != "donor"
        and not getattr(p.replacement, "custom_has_subtitles", False)
    ]
    cues = []
    for line in sorted(lines, key=lambda l: l["start_ms"]):
        if line.get("origin") == "screen" or line.get("is_speech") is False:
            continue
        text = line.get("edit") if line.get("edit") is not None else line["text"]
        a, b = line["start_ms"], line["end_ms"]
        if not text.strip() or a >= b or not any(a < y and x < b for x, y in spans):
            continue
        if cues and cues[-1][1] > a:
            cues[-1][1] = a
        cues.append([a, b, text.strip(), line["text"]])
    return [cue for cue in cues if cue[1] > cue[0]]


def reference(rows, cue):
    a, b, _, original = cue
    def score(r):
        mid = (r["start_ms"] + r["end_ms"])/2
        similarity = SequenceMatcher(None, original, r["text"]).ratio()
        return (similarity * 3 + r["confidence"] - abs(mid-(a+b)/2)/1500
                - abs(sum(r["box"][::2])-1))
    candidates = [r for r in rows if r["end_ms"] > a-1800 and r["start_ms"] < b+1800
                  and r["confidence"] >= .75 and not clip_clean.PROTECTED.search(r["text"])
                  and ((r["box"][1] > .5 and r["box"][3] <= .92 and r["box"][0] < .5 < r["box"][2])
                       or r["text"] == original)]
    return max(candidates, key=score, default=None)


def style(row, preview, w, h):
    # OCR boxes include outlines. Estimate character advance independently of the
    # box height so wide bold characters and narrow Chinese fonts keep their aspect.
    height, advance, cx, cy = min(.031*h, .064*w), .052*w, .5, .75
    colour, outline, bold, border = "FFFFFF", "000000", -1, .082
    if row:
        left, top, right, bottom = row["box"]
        cx, cy = (left+right)/2, (top+bottom)/2
        advance = (right-left)*w / max(1, units(row["text"]))
        height = min(.075*h, max(.018*h, min(.90*(bottom-top)*h, advance*1.08)))
        advance = max(.75*height, min(advance, height*1.25))
        preview.set(cv2.CAP_PROP_POS_MSEC, (row["start_ms"]+row["end_ms"])/2)
        ok, image = preview.read()
        if ok:
            ph, pw = image.shape[:2]
            crop = image[round(top*ph):round(bottom*ph), round(left*pw):round(right*pw)]
            if crop.size:
                # Prefer high-contrast glyph pixels, not a light or dark background.
                gray = cv2.cvtColor(crop, cv2.COLOR_BGR2GRAY)
                kernel = np.ones((5, 5), np.uint8)
                light = (gray > 175) & (cv2.erode(gray, kernel) < 92)
                dark = (gray < 80) & (cv2.dilate(gray, kernel) > 170)
                bold = -1 if light.mean() > .14 else 0
                if light.mean() > .035:
                    pixels = crop[light]
                    rgb = np.percentile(pixels, 75, axis=0)
                    colour = "".join(f"{int(c):02X}" for c in rgb) if min(rgb) < 220 else "FFFFFF"
                elif dark.mean() > .06:
                    colour, outline = "000000", "FFFFFF"
                border = .085 if dark.mean() > .16 else .055 if dark.mean() > .055 else .032
    return height, advance, cx, cy, colour, outline, bold, border


def units(text):
    return sum(.55 if ch.isascii() else 1 for ch in text)


def stamp(ms):
    n = max(0, round(ms/10))
    return f"{n//360000}:{n//6000%60:02}:{n//100%60:02}.{n%100:02}"


def _framework_subtitle_spans(main) -> list[tuple[float, float, bool, dict]]:
    """Return (start_ms, end_ms, has_burned_subtitle, subtitle_style) for v1.2 frameworks."""
    try:
        from app.database import SessionLocal
        from app.services.v1_engine import catalog_v1

        with SessionLocal() as db:
            payload = catalog_v1.latest_v1_payload(db, main.source.id, main.revision.id)
        if not isinstance(payload, dict):
            return []
        spans = []
        for fw in payload.get("frameworks") or []:
            if not isinstance(fw, dict):
                continue
            a = float(fw.get("start_sec") or 0.0) * 1000.0
            b = float(fw.get("end_sec") or 0.0) * 1000.0
            has_sub = bool(fw.get("has_burned_subtitle", True))
            st = fw.get("subtitle_style") if isinstance(fw.get("subtitle_style"), dict) else {}
            if b > a:
                spans.append((a, b, has_sub, st))
        return spans
    except Exception:
        return []


def _hex_to_ass_bgr(value: str | None, fallback: str) -> str:
    s = str(value or "").strip().lstrip("#")
    if re.fullmatch(r"[0-9a-fA-F]{6}", s):
        return (s[4:6] + s[2:4] + s[0:2]).upper()
    return fallback


def _style_from_v1(sub_style: dict | None, w: int, h: int):
    st = sub_style or {}
    cy_raw = float(st.get("position_y_ratio", 0.76) or 0.76)
    cy = max(0.25, min(0.90, cy_raw))
    lvl = str(st.get("font_size_level") or "medium").lower()
    size_mult = 0.025 if lvl == "small" else (0.039 if lvl == "large" else 0.031)
    height = min(size_mult * h, 0.072 * w)
    advance = min(0.062 * w, height * 1.05)
    fill = _hex_to_ass_bgr(st.get("text_color"), "FFFFFF")
    stroke = _hex_to_ass_bgr(st.get("outline_color"), "000000")
    border_style = 3 if st.get("has_bg_box") else 1
    border = 0.10 if border_style == 3 else 0.082
    return height, advance, 0.5, cy, fill, stroke, -1, border, border_style


def script(work, cues, dest, w, h, *, shift=0., subtitle_spans=None):
    screen = work/"script-v1"/"screen.json"
    rows = json.loads(screen.read_bytes()) if screen.is_file() else []
    preview = cv2.VideoCapture(str(work/"preview.mp4")) if rows else None
    lines = ["[Script Info]", "ScriptType: v4.00+", f"PlayResX: {w}", f"PlayResY: {h}",
             "ScaledBorderAndShadow: yes", "WrapStyle: 2", "[V4+ Styles]",
             "Format: Name, Fontname, Fontsize, PrimaryColour, SecondaryColour, OutlineColour, BackColour, "
             "Bold, Italic, Underline, StrikeOut, ScaleX, ScaleY, Spacing, Angle, BorderStyle, Outline, "
             "Shadow, Alignment, MarginL, MarginR, MarginV, Encoding",
             "Style: Voice,Microsoft YaHei,48,&H00FFFFFF,&H00FFFFFF,&H00000000,&H00000000,"
             "-1,0,0,0,100,100,0,0,1,3,0,5,0,0,0,1", "[Events]",
             "Format: Layer, Start, End, Style, Name, MarginL, MarginR, MarginV, Effect, Text"]
    try:
        for cue in cues:
            a, b, text, _ = cue
            ref = reference(rows, cue)
            if ref is None and rows:
                others = [row for row in rows if row["confidence"] >= .85 and .52 <= row["box"][1] < .88
                          and row["box"][0] < .5 < row["box"][2] and not clip_clean.PROTECTED.search(row["text"])]
                ref = min(others, key=lambda row: abs(row["start_ms"]-a), default=None)
            border_style = 1
            matched_v1_style = None
            if ref is None and subtitle_spans:
                mid = (a + b) / 2.0
                for sa, sb, _has_sub, st in subtitle_spans:
                    if sa <= mid <= sb and st:
                        matched_v1_style = st
                        break
            if matched_v1_style:
                size, advance, cx, cy, fill, stroke, bold, border, border_style = _style_from_v1(matched_v1_style, w, h)
            else:
                size, advance, cx, cy, fill, stroke, bold, border = style(ref, preview, w, h)
            text = re.sub(r"\s+", " ", text).translate(str.maketrans({"\\": "＼", "{": "｛", "}": "｝"}))
            # Break long edited lines into successive legible phrases on the same baseline.
            chunks, chunk = [], ""
            for char in text:
                if chunk and units(chunk+char)*advance > .91*w:
                    breaks = [i+1 for i, c in enumerate(chunk) if c in "，。！？、,.!? " and i >= len(chunk)//2]
                    cut = breaks[-1] if breaks else len(chunk)
                    chunks.append(chunk[:cut])
                    chunk = chunk[cut:]
                chunk += char
            chunks.append(chunk)
            elapsed = 0
            for chunk in chunks:
                half = min(.48, units(chunk)*advance/(2*w)+.02)
                x = round(max(half, min(cx, 1-half))*w)
                y = round(min(.91*h-size*.6, max(size*.6, cy*h)))
                box_tag = f"\\4c&H000000&" if border_style == 3 else ""
                tags = (rf"{{\pos({x},{y})\b{bold}\fs{round(size*1.28)}\fscx{round(100*advance/size)}"
                        rf"\bord{size*border:.2f}\1c&H{fill}&\3c&H{stroke}&{box_tag}}}")
                start = a + (b-a)*elapsed/len(text)
                elapsed += len(chunk)
                end = a + (b-a)*elapsed/len(text)
                lines.append(f"Dialogue: 0,{stamp(start+shift)},{stamp(end+shift)},Voice,,0,0,0,,{tags}{chunk}")
    finally:
        if preview is not None:
            preview.release()
    dest.write_text("\n".join(lines)+"\n", encoding="utf-8")


def _without_top_notices(rows):
    """Match partial OCR to small disclaimer lines in the same shot, in either time direction."""
    def small_print(row):
        _, y, _, b = row["box"]
        return y < .03 and b-y <= .03

    def text(row):
        return "".join(row["text"].split())

    notices = []
    for row in rows:
        if small_print(row) and row["confidence"] >= .8:
            line = text(row)
            if clip_clean.PROTECTED.search(line) or "无夸大宣传" in line:
                notices.append((line, row["box"]))
    if not notices:
        return rows

    def matches(row):
        if not small_print(row):
            return False
        x, y, r, b = row["box"]
        fragment = text(row)
        for line, (left, top, right, bottom) in notices:
            if x < left-.03 or r > right+.03 or abs((y+b)-(top+bottom)) > .02:
                continue
            if len(fragment) >= 4 and (fragment in line or SequenceMatcher(None, fragment, line).ratio() >= .75):
                return True
        return False

    return [row for row in rows if not matches(row)]


def residual(detector, path, start, end, library=False):
    result = json.loads(detector.run(dict(path=str(path), start=start, end=end)))
    if not result:
        raise ValueError("替换素材画面检查未通过，请核对原料")
    detections = _without_top_notices(result["rows"]) if library else result["rows"]
    rows = []
    for row in detections:
        x, y, r, b = row["box"]
        if library and clip_clean.overlay(row):
            rows.append(row)
            continue
        if not .5 <= y < b <= .92 or x >= .58 or r <= .42:
            continue
        if clip_clean.overlay(row) or (
                row["confidence"] >= .87 and x < .5 < r and .018 <= b-y <= .09
                and not clip_clean.PROTECTED.search(row["text"]) and re.search("[一-鿿]", row["text"])):
            rows.append(row)
    return rows


def _paint_lanes(rows, times, library):
    lanes = [[] for _ in range(len(times)-1)]
    previous_title = None
    for row in sorted(rows, key=lambda item: item["frame"]):
        x, y, r, b = row["box"]
        rect = [max(0, x-.02), max(0, y-.009), min(1, r+.02), min(.92, b+.009)]
        t = times[row["frame"]]
        first = bisect_left(times, t-520)
        stop = bisect_right(times, t+520, hi=len(lanes))
        # Two missed half-second probes can leave a gap. Only bridge matching
        # fixed titles, never a change of caption or a neighbouring shot.
        if library and y < .12 and len(row["text"]) >= 5:
            if previous_title:
                last, last_rect, last_stop = previous_title
                if (last_stop < first and t-times[last["frame"]] <= 2000
                        and max(abs(a-b) for a, b in zip(rect, last_rect)) < .05
                        and SequenceMatcher(None, last["text"], row["text"]).ratio() >= .7):
                    for i in range(last_stop, first):
                        lanes[i].append(last_rect)
            previous_title = row, rect, stop
        for i in range(first, stop):
            lanes[i].append(rect)
    return lanes


def clean(file, start, end, dest, detector, painter, *, library=False, originals=None):
    def detect(path, lo, hi):
        rows = residual(detector, path, lo, hi, library)
        if originals is None:
            return rows
        # On retained pictures unrelated titles, branding and labels must survive.
        return [r for r in rows if not clip_clean.PROTECTED.search(r["text"]) and any(
                SequenceMatcher(None, r["text"], old).ratio() >= .52 or
                len(r["text"]) >= 2 and r["text"] in old for old in originals)]
    rows = detect(file, start, end)
    if not rows:
        return None
    info = media._published_index(file, media.stamp(file))
    times = media.clock(info)[start:end+1]
    # The local model reads images by frame number. The renderer restores the
    # original PTS, including for variable-rate inserts, after inpainting.
    lanes = _paint_lanes(rows, times, library)
    rate = (end-start)*1000/(times[-1]-times[0])
    payload = dict(ffmpeg=engine._tool("ffmpeg"), source=str(file), start=start, end=end,
                   lanes=lanes, fps=f"{rate:.9f}", out=str(dest))
    if painter.run(payload) != "ok":
        raise ValueError("本地 ProPainter 去字幕失败，请检查模型或显存后重试")
    index = engine._index(dest)
    suffix = "" if library else "，已停止叠字"
    if index["frame_count"] != end-start:
        raise ValueError(f"ProPainter 处理后帧数不符，预期 {end-start} 帧，实际 {index['frame_count']} 帧{suffix}")
    remaining = detect(dest, 0, end-start)
    if remaining:
        hit = remaining[0]
        text = " ".join(hit["text"].split())[:36]
        raise ValueError(f"ProPainter 处理后仍有字幕，片段内帧号 {hit['frame']}「{text}」{suffix}")
    return dest, index


def processors(stack, ocr=None):
    ocr = ocr or os.getenv("CLIP_OCR_PYTHON") or "E:/Environment/ocr-venv/Scripts/python.exe"
    pp = Path(os.environ.get("CLIP_PROPAINTER_ROOT") or ROOT/"data/clip-lab/pp-lab")
    detector = Processor(ocr, "scripts.clip_verify_shots")
    painter = Processor(pp/"env/Scripts/python.exe", "scripts.clip_paint_shots", str(pp/"repo"))
    stack.callback(detector.close)
    stack.callback(painter.close)
    return detector, painter


def prepare(main, plan, clips, folder, w, h, progress, *, edited=()):
    subtitle_spans = _framework_subtitle_spans(main)
    cues = spoken([line for i, line in enumerate(main.lines) if f"main:{i}" not in edited], plan.positions)
    if subtitle_spans:
        filtered = []
        for cue in cues:
            mid = (cue[0] + cue[1]) / 2.0
            has_sub = next((hs for sa, sb, hs, _ in subtitle_spans if sa <= mid <= sb), True)
            if has_sub:
                filtered.append(cue)
        cues = filtered
    scan = spoken(main.lines, plan.positions) if edited else cues
    if not scan:
        return {}, False
    if cues:
        script(media_path(main.source.work_key), cues, folder/"voice.ass", w, h, subtitle_spans=subtitle_spans)
    ocr = os.environ.get("CLIP_OCR_PYTHON") or "E:/Environment/ocr-venv/Scripts/python.exe"
    if Processor is None or not Path(ocr).is_file():
        return {}, bool(cues)
    checked = {}
    with ExitStack() as stack:
        detector, painter = processors(stack, ocr)
        for n, clip in enumerate(clips):
            progress(15 + 15*n//len(clips))
            row = next(p for p in plan.positions if p.start_frame == clip["at"])
            if row.replacement.whole or getattr(row.replacement, "custom_id", None):
                continue
            if not any(a < row.end_ms and row.start_ms < b for a, b, *_ in scan):
                continue
            for part in clip["files"]:
                key = part["key"], part["start"]-part["base"], part["end"]-part["base"]
                if key in checked:
                    continue
                path = media_path(key[0])
                if media.stamp(path) != part["stamp"]:
                    raise ValueError("替换素材已变化，请重新匹配")
                signature = (path, *key[1:], part["stamp"], ocr)
                if signature in _verified:
                    _verified.move_to_end(signature)
                    continue
                checked[key] = clean(path, *key[1:], folder/f"paint-{len(checked)}.mp4", detector, painter)
                if checked[key] is None:
                    _verified[signature] = True
                    if len(_verified) > 512:
                        _verified.popitem(last=False)
    return checked, bool(cues)
