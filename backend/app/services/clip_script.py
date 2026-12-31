"""Offline stems, timed speech and on-screen copy on the immutable source clock."""
from __future__ import annotations

import json
import logging
import os
import re
import wave
from collections import Counter
from contextlib import ExitStack
from difflib import SequenceMatcher
from functools import lru_cache
from pathlib import Path
from tempfile import TemporaryDirectory

import numpy as np
from pypinyin import lazy_pinyin

from app.config import BACKEND_DIR
from app.services import clip_speech, clip_voice
from app.services.clip_engine import ClipEngineError, _run, _tool

LOG = logging.getLogger(__name__)
ENGINE = "script-v1"
TRACKS = ("vocals", "music")
SAMPLE_RATE = 44100


def _separator(models: Path):
    import sherpa_onnx as sherpa

    folder = models / "sherpa-onnx-spleeter-2stems-fp16"
    paths = [folder / f"{name}.fp16.onnx" for name in ("vocals", "accompaniment")]
    if not all(p.is_file() for p in paths):
        return None
    spleeter = sherpa.OfflineSourceSeparationSpleeterModelConfig(
        vocals=str(paths[0]), accompaniment=str(paths[1]))
    model = sherpa.OfflineSourceSeparationModelConfig(spleeter=spleeter, num_threads=2)
    return sherpa.OfflineSourceSeparation(sherpa.OfflineSourceSeparationConfig(model=model))


def _ffmpeg(source: Path, *args: str) -> None:
    _run([_tool("ffmpeg"), "-nostdin", "-v", "error", "-i", str(source), "-map", "0:a:0", *args])


def _separate(preview: Path, tmp: Path, separator) -> None:
    """Discard the model's edge padding so every input sample keeps its time."""
    mix = tmp / "mix.wav"
    _ffmpeg(preview, "-ar", str(SAMPLE_RATE), "-ac", "2", "-c:a", "pcm_s16le", str(mix))
    with wave.open(str(mix)) as src, ExitStack() as stack:
        tracks = [stack.enter_context(wave.open(str(tmp / f"{key}.wav"), "wb")) for key in TRACKS]
        for track in tracks:
            track.setparams(src.getparams())
        pad, step = SAMPLE_RATE, SAMPLE_RATE * 20
        for start in range(0, src.getnframes(), step):
            count = min(step, src.getnframes() - start)
            lo = max(0, start - pad)
            src.setpos(lo)
            data = np.frombuffer(src.readframes(count + start - lo + pad), "<i2").reshape(-1, 2)
            samples = np.zeros((2, count + 2 * pad), np.float32)
            offset = pad - (start - lo)
            samples[:, offset:offset + len(data)] = data.T.astype(np.float32) / 32768
            result = separator.process(SAMPLE_RATE, samples)
            if len(result.stems) != 2 or result.sample_rate != SAMPLE_RATE:
                raise ValueError("分轨采样率或声道数异常")
            for track, stem in zip(tracks, result.stems):
                chunk = np.asarray(stem.data, dtype=np.float32)[:, pad:pad + count]
                if chunk.shape != (2, count) or not np.isfinite(chunk).all():
                    raise ValueError("分轨与原声时长不一致")
                track.writeframes(np.clip(chunk.T * 32768, -32768, 32767).astype("<i2").tobytes())
    for key in TRACKS:
        _ffmpeg(tmp / f"{key}.wav", "-c:a", "aac", "-b:a", "160k", str(tmp / f"{key}.m4a"))


def audio(work: Path, progress) -> dict:
    folder = work / ENGINE
    folder.mkdir(exist_ok=True)
    cache = folder / "speech.json"
    if cache.is_file():
        data = json.loads(cache.read_bytes())
        if data["separated"] and all((folder / f"{key}.m4a").is_file() for key in TRACKS):
            return data

    models = Path(os.environ.get("CLIP_VOICE_MODELS", clip_voice.DEFAULT_MODELS))
    if not (models / "silero_vad.onnx").is_file():
        raise ValueError("缺少本地人声检测模型")
    with TemporaryDirectory(dir=folder) as name:
        tmp = Path(name)
        preview = work / "preview.mp4"
        separated = False
        try:
            separator = _separator(models)
            if separator is not None:
                _separate(preview, tmp, separator)
                separated = True
        except (ImportError, OSError, RuntimeError, ValueError):
            LOG.warning("分轨失败，使用原声识别", exc_info=True)
        progress(30)
        mono = tmp / "speech.wav"
        _ffmpeg(tmp / "vocals.wav" if separated else preview, "-ar", str(clip_voice.RATE),
                "-ac", "1", "-c:a", "pcm_s16le", str(mono))
        with wave.open(str(mono)) as wav:
            samples = np.frombuffer(wav.readframes(wav.getnframes()), "<i2").astype(np.float32) / 32768
        speech = clip_voice._speech(samples, models)
        lines = clip_voice._transcript(mono, original=preview) if speech else []
        data = dict(separated=separated, speech=speech, lines=lines)
        if separated:
            for key in TRACKS:
                (tmp / f"{key}.m4a").replace(folder / f"{key}.m4a")
        (tmp / "speech.json").write_text(json.dumps(data, ensure_ascii=False), encoding="utf-8")
        (tmp / "speech.json").replace(cache)
        return data


def _recover_stretched(work: Path, raw: dict) -> dict:
    """Retry sparse, unusually long speech cues in isolation before matching captions."""
    lines = []
    for start, end, text in raw["lines"]:
        duration = end - start
        if duration >= 8 and len(text) < duration * 2.5:
            voiced = sum(max(0, min(end, b) - max(start, a)) for a, b in raw["speech"])
            if voiced >= duration * .6:
                track = work / ENGINE / "vocals.m4a" if raw["separated"] else work / "preview.mp4"
                try:
                    with TemporaryDirectory(dir=work) as tmp:
                        path = Path(tmp) / "excerpt.wav"
                        _ffmpeg(track, "-ss", str(start), "-t", str(duration), "-ar", str(clip_voice.RATE),
                                "-ac", "1", "-c:a", "pcm_s16le", str(path))
                        retry = clip_voice._transcript(path)
                    # Keep the original if the excerpt does not corroborate its opening.
                    words = "".join(line for _, _, line in retry)
                    if (len(retry) > 1 and len(words) > 1.5 * len(text)
                            and _ratio(lazy_pinyin(text), lazy_pinyin(words[:len(text)])) >= .65
                            and retry[-1][1] >= duration * .85):
                        lines.extend((start + a, min(end, start + b), line) for a, b, line in retry if a < duration)
                        continue
                except (OSError, ValueError, ClipEngineError):
                    LOG.warning("长句复核失败，保留首次转写", exc_info=True)
        lines.append((start, end, text))
    return {**raw, "lines": lines}


def _recover_tail(work: Path, raw: dict, duration: float) -> dict:
    """A full-file decode can stop early. Retry a voiced tail on its own audio clock."""
    last = max((b for _, b, _ in raw["lines"]), default=0)
    length = duration - last
    if not 5 <= length <= 45:
        return raw
    voiced = sum(max(0, min(duration, b) - max(last, a)) for a, b in raw["speech"])
    if voiced < .65 * length:
        return raw
    try:
        with TemporaryDirectory(dir=work) as tmp:
            excerpt = Path(tmp) / "tail.wav"
            _ffmpeg(work / "preview.mp4", "-ss", str(last), "-t", str(length),
                    "-ar", str(clip_voice.RATE), "-ac", "1", "-c:a", "pcm_s16le", str(excerpt))
            retry = clip_voice._transcript(excerpt, retry=False)
    except (OSError, ValueError, ClipEngineError):
        LOG.warning("片尾口播复核失败，保留首次转写", exc_info=True)
        return raw
    cues = [(last + a, min(last + b, duration), text) for a, b, text in retry
            if 0 <= a < min(b, length) and re.search(r"[\u3400-\u9fff]", text)]
    if len(cues) < 2 or cues[-1][1] < duration - .2 * length:
        return raw
    return {**raw, "lines": [*raw["lines"], *cues]}


def screen(work: Path) -> list[dict] | None:
    folder = work / ENGINE
    folder.mkdir(exist_ok=True)
    path = folder / "screen.json"
    if not path.is_file():
        python = Path(os.environ.get("CLIP_OCR_PYTHON", "E:/Environment/ocr-venv/Scripts/python.exe"))
        if not python.is_file():
            return None
        with TemporaryDirectory(dir=folder) as name:
            tmp = Path(name) / "screen.json"
            _run([str(python), "-I", str(BACKEND_DIR / "scripts" / "clip_screen_text.py"),
                  str(work), str(tmp)], timeout=3600)
            tmp.replace(path)
    return json.loads(path.read_bytes())


def _ratio(a, b):
    return SequenceMatcher(None, a, b, autojunk=False).ratio()


def _captions(detections):
    """Consolidate noisy repeat OCR on the same baseline into one timed caption."""
    runs = []
    for row in detections:
        text = row["text"].strip()
        x, y, r, _ = row["box"]
        if (not re.search(r"[\u3400-\u9fff]", text) or len(text) < 2 or text.startswith("@")
                or r - x < .1 or not .16 <= (x + r) / 2 <= .84):
            continue
        for run in reversed(runs):
            if run["end_ms"] < row["start_ms"] - 500 or run["end_ms"] > row["start_ms"]:
                continue
            if abs(run["y"] - y) < .035 and _ratio(run["text"], text) >= .76:
                run["end_ms"] = row["end_ms"]
                run["variants"][text] += row["confidence"]
                run["text"] = run["variants"].most_common(1)[0][0]
                run["confidence"] = max(run["confidence"], row["confidence"])
                break
        else:
            runs.append(dict(start_ms=row["start_ms"], end_ms=row["end_ms"], text=text,
                             confidence=row["confidence"], y=y, variants=Counter({text: row["confidence"]})))
    # Exclude recurring watermarks and long-lived headings from the script.
    visible = Counter()
    for row in runs:
        visible[row["text"]] += row["end_ms"] - row["start_ms"]
    return sorted((row for row in runs if visible[row["text"]] < 9000 and row["confidence"] >= .84),
                  key=lambda row: (row["start_ms"], row["y"]))


def _spoken(raw, duration_ms):
    lines = []
    for a, b, text in raw["lines"]:
        text = text.strip()
        start, end = max(0, round(a * 1000)), min(duration_ms, round(b * 1000))
        if not text or end <= start or re.search(r"(.{1,8})\1{4,}", text):
            continue
        voiced = sum(max(0, min(b, r) - max(a, l)) for l, r in raw["speech"])
        if voiced < .2 * (b - a):
            continue
        lines.append(dict(start_ms=start, end_ms=end, text=text, origin="audio"))
    return lines


def _align(spoken, captions):
    """Use the audio clock. Accept written wording only when both timing and pronunciation match."""
    @lru_cache(maxsize=1024)
    def sounds(text):
        return lazy_pinyin(re.sub(r"[^\w]", "", text))

    # A top-corner label can coexist with captions. Don't concatenate the two.
    subtitles = [c for c in captions if not any(
        r["y"] > max(.5, c["y"] + .14) and r["start_ms"] < c["end_ms"] and c["start_ms"] < r["end_ms"]
        for r in captions)]
    i = 0
    while i < len(spoken):
        first = spoken[i]
        start = first["start_ms"]
        best = None
        # ASR may temporarily drift during a fast read. Look for the next
        # aligned end in a continuous run, preferring the shortest close match.
        for j in range(i, min(i + 18, len(spoken))):
            end = spoken[j]["end_ms"]
            if j > i and (end - start > 30000 or spoken[j]["start_ms"] - spoken[j - 1]["end_ms"] > 450):
                break
            if best and j > best[1] + 2:
                break
            cues = [c for c in subtitles if start <= (c["start_ms"] + c["end_ms"]) / 2 < end]
            if not cues or abs(cues[0]["start_ms"] - start) > 520 or abs(cues[-1]["end_ms"] - end) > 520:
                continue
            if any(c["start_ms"] - prev["end_ms"] > 750 for prev, c in zip(cues, cues[1:])):
                continue
            if any(c["confidence"] < .92 and c["end_ms"] - c["start_ms"] < 1000 for c in cues):
                continue
            original = "".join(m["text"] for m in spoken[i:j + 1])
            written = "".join(c["text"] for c in cues)
            if re.findall(r"\d+", written) != re.findall(r"\d+", original) and not (
                    len(cues) == 1 and cues[0]["confidence"] >= .96 and "号" in written):
                continue
            match = _ratio(sounds(original), sounds(written))
            if match < .59 or not .72 * len(original) <= len(written) <= 1.3 * len(original):
                continue
            score = match - .055 * (j - i)
            if not best or score > best[0]:
                best = (score, j, cues)
        if best:
            _, j, cues = best
            # Keep the outer speech times and use caption changes within a
            # matched run. Two simultaneous lines form one sentence.
            chunks = []
            for c in cues:
                if chunks and c["start_ms"] < chunks[-1]["end_ms"]:
                    chunks[-1]["text"] += c["text"]
                    chunks[-1]["end_ms"] = max(chunks[-1]["end_ms"], c["end_ms"])
                else:
                    chunks.append(dict(start_ms=c["start_ms"], end_ms=c["end_ms"],
                                       text=c["text"], origin="matched"))
            chunks[0]["start_ms"] = start
            chunks[-1]["end_ms"] = spoken[j]["end_ms"]
            yield from chunks
            i = j + 1
        else:
            # A damaged earlier caption (especially a number) must not prevent
            # a later, independently verified clause from owning its own time.
            end = first["end_ms"]
            suffix = next((c for c in subtitles if start + 300 <= c["start_ms"] < end - 350
                           and abs(c["end_ms"] - end) <= 250 and c["confidence"] >= .94
                           and 5 <= len(c["text"]) <= len(first["text"]) - 2
                           and c["text"].isalpha()
                           and not re.search(r"[零一二三四五六七八九十百千万亿两点]", c["text"])
                           and sounds(first["text"][-len(c["text"]):]) == sounds(c["text"])
                           and any(p["end_ms"] == c["start_ms"] and abs(p["start_ms"] - start) <= 400
                                   for p in subtitles)), None)
            if suffix:
                cut = suffix["start_ms"]
                yield dict(first, end_ms=cut, text=first["text"][:-len(suffix["text"])])
                yield dict(start_ms=cut, end_ms=end, text=suffix["text"], origin="matched")
            else:
                yield first
            i += 1


def compose(raw: dict, detections: list[dict], times: list[float], confirmed: dict):
    """Use single source intervals. A sentence crossing a cut is stored only once."""
    captions = _captions(detections)
    spoken = list(_align(_spoken(raw, round(times[-1])), captions))
    spoken = _apply_confirmed(spoken, times, confirmed)
    for cue in captions:
        a, b = cue["start_ms"], cue["end_ms"]
        if any(row["start_ms"] < b - 150 and row["end_ms"] > a + 150 for row in spoken
               if row["origin"] != "screen"):
            continue
        if b - a < 500 or cue["confidence"] < .91:
            continue
        spoken.append(dict(start_ms=a, end_ms=b, text=cue["text"], origin="screen"))
    return sorted(spoken, key=lambda row: row["start_ms"])


def _apply_confirmed(spoken, times, confirmed):
    for key, text in confirmed.items():
        # Explicit JSON false confirms a music-only interval. Blank strings remain no-ops.
        if text is not False and (not isinstance(text, str) or not text.strip()):
            continue
        if not re.fullmatch(r"\d+-\d+", key):
            continue
        left, right = map(int, key.split("-"))
        if not 0 <= left < right < len(times):
            continue
        a, b = round(times[left]), round(times[right])
        kept = []
        for row in spoken:
            if a <= (row["start_ms"] + row["end_ms"]) / 2 < b:
                continue
            if row["start_ms"] < a < row["end_ms"]:
                row["end_ms"] = a
            if row["start_ms"] < b < row["end_ms"]:
                row["start_ms"] = b
            kept.append(row)
        spoken = kept
        if text is not False:
            spoken.append(dict(start_ms=a, end_ms=b, text=text.strip(), origin="confirmed"))
    return sorted(spoken, key=lambda row: row["start_ms"])


def _dictionary(path: Path | None, *, allow_silence=False):
    if path and path.is_file():
        try:
            data = json.loads(path.read_bytes())
            if isinstance(data, dict):
                words = {k: v.strip() for k, v in data.items() if k and isinstance(v, str) and v.strip()}
                if allow_silence:
                    words.update({k: False for k, v in data.items() if k and v is False})
                return words
        except (ValueError, OSError):
            LOG.warning("跳过损坏的本地文稿校对文件", exc_info=True)
    return {}


def _review_gaps(work, raw, lines, duration):
    """Retry short gaps between voiced phrases, with independent audio evidence per subtitle."""
    try:
        from app.services import clip_local_speech as local, clip_transcript
    except ImportError:
        return lines

    if not raw["separated"] or not local.sense_ready():
        return lines
    spans = []
    last = None
    budget = min(30000, max(5000, round(duration * .12)))
    for i, row in enumerate(lines):
        if row["origin"] == "screen":
            continue
        if last is not None and i - last >= 3:
            a, b = lines[last]["end_ms"], row["start_ms"]
            if (900 <= b - a <= min(budget, 12000)
                    and any(x*1000 <= a and b <= y*1000 for x, y in raw["speech"])):
                spans.append((last + 1, i, a, b))
                budget -= b - a
        last = i
    if not spans:
        return lines
    audio = clip_speech._samples(work / ENGINE / "vocals.m4a")
    windows = [dict(start_ms=max(0, a - 1300), end_ms=min(round(duration), b + 1300))
               for _, _, a, b in spans]
    result = lines.copy()
    for (left, right, a, b), part in zip(spans, local.sense(audio, windows)):
        tokens = clip_transcript.tokens([part])
        for i in range(left, right):
            row = lines[i]
            start, end = row["start_ms"], row["end_ms"]
            if not a <= start < end <= b:
                continue
            text = clip_transcript.plain(row["text"])
            if len(text) < 5:
                continue
            for j, tok in enumerate(tokens):
                if abs(tok["start"] - start) > 300:
                    continue
                run = tokens[j:j+len(text)]
                heard = "".join(r["char"] for r in run)
                if (len(run) != len(text) or abs(run[-1]["end"] - end) > 320
                        or not clip_transcript.safe(heard, text)
                        or any(y["start"] - x["end"] > 420 for x, y in zip(run, run[1:]))):
                    continue
                if _ratio(clip_transcript.sounds(heard), clip_transcript.sounds(text)) >= .92:
                    result[i] = dict(row, origin="matched")
                    break
    return result


def _legacy(work: Path, times: list[float], has_audio: bool, progress, terms: Path | None = None):
    raw = _recover_stretched(work, audio(work, progress)) if has_audio else dict(separated=False, speech=[], lines=[])
    if has_audio:
        raw = _recover_tail(work, raw, times[-1] / 1000)
    progress(60)
    try:
        detections = screen(work)
    except (ClipEngineError, OSError, ValueError):
        if not has_audio:
            raise
        LOG.warning("画面识别不可用，保留语音识别结果", exc_info=True)
        detections = None
    if not has_audio and detections is None:
        raise ValueError("无音轨，请配置本地画面文字识别工具")
    progress(94)
    # Only explicit, product-scoped developer corrections affect future OCR.
    glossary = _dictionary(terms)
    if glossary and detections:
        pattern = re.compile("|".join(re.escape(k) for k in sorted(glossary, key=len, reverse=True)))
        for row in detections:
            row["text"] = pattern.sub(lambda m: glossary[m.group()], row["text"])
    confirmed = _dictionary(work / "confirmed-lines.json", allow_silence=True)
    lines = compose(raw, detections or [], times, confirmed)
    result = dict(engine=ENGINE, revision=1, separated=raw["separated"], ocr=detections is not None, lines=lines)
    candidate = lines
    if has_audio and not confirmed and any(row["origin"] == "screen" for row in lines):
        try:
            candidate = _review_gaps(work, raw, lines, times[-1])
        except (ImportError, OSError, RuntimeError, ValueError, ClipEngineError):
            LOG.warning("补听不可用，保留原有识别", exc_info=True)
    try:
        return clip_speech.review(work, work / ENGINE, dict(result, lines=candidate))
    except (ImportError, OSError, RuntimeError, ValueError):
        LOG.warning("声音分类失败，保留原稿，可用 clip_recheck_speech 重新复核", exc_info=True)
        return result

def _prepare_tracks(work: Path):
    folder = work / ENGINE
    folder.mkdir(exist_ok=True)
    if all((folder / f"{key}.m4a").is_file() for key in TRACKS):
        return
    models = Path(os.environ.get("CLIP_VOICE_MODELS", clip_voice.DEFAULT_MODELS))
    try:
        separator = _separator(models)
        if separator is not None:
            with TemporaryDirectory(dir=folder) as name:
                tmp = Path(name)
                _separate(work / "preview.mp4", tmp, separator)
                for key in TRACKS:
                    (tmp / f"{key}.m4a").replace(folder / f"{key}.m4a")
    except (ImportError, OSError, RuntimeError, ValueError, ClipEngineError):
        LOG.warning("人声分离失败，使用原声", exc_info=True)


def _projection(prediction, times, confirmed, glossary):
    lines = [dict(row) for row in prediction["lines"]]
    if glossary:
        pattern = re.compile("|".join(re.escape(k) for k in sorted(glossary, key=len, reverse=True)))
        for row in lines:
            if row["origin"] == "matched":
                row["text"] = pattern.sub(lambda m: glossary[m.group()], row["text"])
    for row in lines:
        row["end_ms"] = min(round(times[-1]), row["end_ms"])
    lines = _apply_confirmed([r for r in lines if r["start_ms"] < r["end_ms"]], times, confirmed)
    for row in lines:
        if row["origin"] == "confirmed":
            row["is_speech"] = True
    return dict(engine=prediction["engine"], model=prediction["model"], revision=1,
                separated=prediction["separated"], ocr=bool(prediction.get("ocr")), lines=lines)


def analyze(work: Path, times: list[float], has_audio: bool, progress, terms: Path | None = None,
            *, provisional=None):
    """Use the laboratory pipeline for both source types, keeping its raw evidence isolated."""
    try:
        from app.services import clip_speech_pipeline, clip_local_speech
    except ImportError:
        clip_speech_pipeline = None
        clip_local_speech = None
    publish = lambda *_a, **_k: None

    if (
        clip_speech_pipeline is not None
        and clip_local_speech is not None
        and has_audio
        and (work / "index.json").is_file()
        and clip_local_speech.sense_ready()
    ):
        confirmed = _dictionary(work / "confirmed-lines.json", allow_silence=True)
        glossary = _dictionary(terms)

        def checkpoint(result):
            provisional(_projection(result, times, confirmed, glossary))

        progress(15)
        try:
            prediction = clip_speech_pipeline.analyze(
                work, prepare=_prepare_tracks, provisional=checkpoint if provisional else None)
        except (ImportError, OSError, RuntimeError, ValueError, ClipEngineError):
            LOG.warning("本地新版口播识别不可用，回退兼容流程", exc_info=True)
        else:
            progress(94)
            publish(work / "script-v2" / "prediction.json", prediction)
            return _projection(prediction, times, confirmed, glossary)
    return _legacy(work, times, has_audio, progress, terms)
