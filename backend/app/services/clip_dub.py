"""Local, reference-conditioned Chinese narration. Raw prompts never leave memory."""
from __future__ import annotations

import io
import os
import wave
from functools import lru_cache
from pathlib import Path
from tempfile import TemporaryDirectory
from threading import Lock

import numpy as np

from app.services import clip_engine as engine, clip_voice, clip_remix, clip_library_media as media
from app.services.clip_dialogue import spoken, words
from app.services.clip_lab_storage import media_path

RATE = 48000
PACKAGE = "sherpa-onnx-zipvoice-distill-int8-zh-en-emilia"
_inference = Lock()


def models():
    return Path(os.environ.get("CLIP_VOICE_MODELS", clip_voice.DEFAULT_MODELS))


@lru_cache(maxsize=1)
def synthesizer(root):
    import sherpa_onnx as sherpa
    folder = root / PACKAGE
    files = dict(tokens=folder/"tokens.txt", encoder=folder/"encoder.int8.onnx",
                 decoder=folder/"decoder.int8.onnx", vocoder=root/"vocos_24khz.onnx", lexicon=folder/"lexicon.txt")
    if not all(f.is_file() for f in files.values()):
        raise ValueError("本地 ZipVoice 模型不完整，请安装配音模型后重试")
    config = sherpa.OfflineTtsConfig(model=sherpa.OfflineTtsModelConfig(
        zipvoice=sherpa.OfflineTtsZipvoiceModelConfig(**{k: str(p) for k, p in files.items()}),
        provider="cpu", num_threads=4))
    if not config.validate():
        raise ValueError("本地配音模型配置无效")
    return sherpa.OfflineTts(config)


def decode(path, start=0, end=None, *, channels=1, rate=RATE, speed=1.):
    args = [engine._tool("ffmpeg"), "-nostdin", "-v", "error", "-ss", f"{start/1000:.7f}",
            "-i", str(path), "-vn"]
    if end is not None:
        args.extend(["-t", f"{(end-start)/1000:.7f}"])
    if speed != 1.:
        args.extend(["-af", f"atempo={speed:.7f}"])
    raw = engine._run([*args, "-ac", str(channels), "-ar", str(rate), "-f", "f32le", "-"])
    return np.frombuffer(raw, dtype="<f4").reshape((-1, channels)) if channels > 1 else np.frombuffer(raw, "<f4")


def encode(samples, rate=RATE):
    buf = io.BytesIO()
    with wave.open(buf, "wb") as file:
        file.setparams((samples.shape[1] if samples.ndim == 2 else 1, 2, rate, 0, "NONE", ""))
        file.writeframes((samples.clip(-1, 1)*32767).astype("<i2").tobytes())
    return buf.getvalue()


def rms(x):
    return float(np.sqrt(np.mean(x*x))) if x.size else 0.


@lru_cache(maxsize=2)
def extractor(path):
    import sherpa_onnx as sherpa
    if not path.is_file():
        raise ValueError("本地声纹模型缺失")
    return sherpa.SpeakerEmbeddingExtractor(sherpa.SpeakerEmbeddingExtractorConfig(model=str(path), num_threads=2))


def embedding(x, model=clip_voice.CAM):
    model = extractor(models()/model)
    stream = model.create_stream()
    stream.accept_waveform(16000, np.ascontiguousarray(x))
    stream.input_finished()
    if not model.is_ready(stream):
        raise ValueError("可用人声过短，请选择另一句清晰原声")
    v = np.asarray(model.compute(stream))
    return v/max(1.e-8, np.linalg.norm(v))


def prompt(movie, edit, samples):
    # Match individual cues, not the speaker's face or a group label.
    lines = movie.lines
    i = edit["index"]
    ref = edit.get("reference")
    chosen = i if ref is None else ref
    def audio(n):
        line = lines[n]
        return samples[round(line["start_ms"]*16):round(line["end_ms"]*16)]
    candidates = [n for n, l in enumerate(lines) if spoken(l) and len(audio(n)) >= 8000 and rms(audio(n)) > .005]
    if chosen not in candidates:
        raise ValueError("该句人声太短或不清晰，请试听并指定同一说话人的参考句")
    focus = audio(chosen)
    anchor = embedding(focus)
    if len(focus) >= 48000:
        left, right = embedding(focus[:len(focus)//2]), embedding(focus[len(focus)//2:])
        if left @ right < .25:
            raise ValueError("句内可能有多人讲话，请核对声源")
    if ref is not None and i in candidates and embedding(audio(i)) @ anchor < .15:
        raise ValueError("参考声与原句差异过大，请核对说话人")
    # Search adjacent utterances first. Fall back to the same section, then the same source.
    section = next((r for r in movie.ranges if movie.times[r.start_frame] <= lines[chosen]["start_ms"]
                    < movie.times[r.end_frame]), None)
    def order(n):
        at = lines[n]["start_ms"]
        local = not section or movie.times[section.start_frame] <= at < movie.times[section.end_frame]
        return (abs(n-chosen) > 2, not local, abs(n-chosen))
    matches = [chosen]
    length = len(focus)
    for n in sorted(candidates, key=order):
        if length >= 16000*4:
            break
        if chosen == n or len(audio(n))+length > 16000*9:
            continue
        similarity = float(embedding(audio(n)) @ anchor)
        if similarity < (.42 if abs(n-chosen) <= 2 else .57):
            continue
        if similarity < .58 and embedding(focus, clip_voice.ERES) @ embedding(audio(n), clip_voice.ERES) < .40:
            continue
        matches.append(n)
        length += len(audio(n))
    if length < 16000*1.8:
        raise ValueError("同一说话人的清晰样本不足，请试听并选择参考句")
    matches.sort()
    return np.concatenate([audio(n) for n in matches]), "，".join(words(lines[n]) for n in matches)


def synthesize(text, ref, transcript):
    import sherpa_onnx as sherpa
    config = sherpa.GenerationConfig()
    config.reference_audio = ref
    config.reference_sample_rate = 16000
    config.reference_text = transcript
    config.num_steps = 4
    audio = synthesizer(models()).generate(text, config)
    samples = np.asarray(audio.samples, dtype=np.float32)
    if len(samples) < audio.sample_rate*.12 or not np.isfinite(samples).all() or rms(samples) < .001:
        raise ValueError("未合成有效人声，请检查文案和参考声")
    # Trim outer silence only. Do not truncate a short consonant at either end.
    active = np.flatnonzero(abs(samples) > .008*abs(samples).max())
    margin = int(audio.sample_rate*.015)
    return samples[max(0, active[0]-margin):active[-1]+margin], audio.sample_rate


def window(movie, edit, vocals):
    a, b = edit["start_ms"], edit["end_ms"]
    limit = min(b+300, movie.times[-1])
    for r in movie.ranges:
        for f in (r.start_frame, r.end_frame):
            if movie.times[f] >= b:
                limit = min(limit, movie.times[f])
    for n, line in enumerate(movie.lines):
        if spoken(line) and n != edit["index"] and line["end_ms"] > a:
            if line["start_ms"] < b:
                raise ValueError("口播时间重叠，请复核原稿")
            limit = min(limit, line["start_ms"])
    # A transcription gap may contain speech. Only borrow measured quiet time.
    end = b
    while end+10 <= limit and rms(vocals[round(end*16):round((end+10)*16)]) < .006:
        end += 10
    return end


def fit(raw, rate, available, target, level, temp):
    duration = len(raw)*1000/rate
    speed = min(1.15, max(.9, duration/target))
    if duration > 1.15*available:
        raise ValueError(f"新配音约 {duration/1000:.2f} 秒，最多可用 {available/1000:.2f} 秒，请缩短文案")
    path = temp/"raw.wav"
    path.write_bytes(encode(raw, rate))
    voice = decode(path, speed=speed)
    if len(voice) > round(available*48):
        # atempo is frame-based. Account for its rounding without clipping final syllables.
        speed = min(1.15, speed*len(voice)/(available*48)*1.01)
        voice = decode(path, speed=speed)
    if len(voice) > round(available*48):
        raise ValueError("配音超出可用时长，请缩短文案")
    if not rms(voice):
        raise ValueError("新配音为空")
    return voice*min(12., level/rms(voice), .98/np.max(abs(voice)))


_stem_lock = Lock()


def ensure_stems(work: Path) -> tuple[Path, Path]:
    """Ensure local vocals/music stems exist under work/script-v1 via offline Spleeter."""
    folder = work / "script-v1"
    files = (folder / "vocals.m4a", folder / "music.m4a")
    if all(file.is_file() for file in files):
        return files
    with _stem_lock:
        if all(file.is_file() for file in files):
            return files
        from app.services import clip_script
        folder.mkdir(parents=True, exist_ok=True)
        preview = work / "preview.mp4"
        if not preview.is_file():
            raise ValueError("缺少预览视频，无法生成人声与伴奏分轨")
        separator = clip_script._separator(models())
        if separator is None:
            raise ValueError("本地人声分离模型（sherpa-onnx-spleeter-2stems-fp16）缺失，无法分离伴奏与人声")
        with TemporaryDirectory(dir=folder) as name:
            tmp = Path(name)
            clip_script._separate(preview, tmp, separator)
            for key in ("vocals", "music"):
                (tmp / f"{key}.m4a").replace(folder / f"{key}.m4a")
    if not all(file.is_file() for file in files):
        raise ValueError("人声或伴奏分轨生成失败，请检查音频轨道")
    return files


def tracks(movie):
    return ensure_stems(media_path(movie.source.work_key))


def mix_stamp(movie):
    preview = media_path(movie.source.work_key)/"preview.mp4"
    return [media.stamp(path) for path in (*tracks(movie), preview)]


def prepare(movie, edit):
    vocals, _ = tracks(movie)
    a, b = edit["start_ms"], edit["end_ms"]
    key = clip_remix.digest(["zipvoice-2", movie.source.content_sha256, edit, mix_stamp(movie)])
    dest = media_path(f"Cache/remix-speech/{movie.source.id}/{key}.wav")
    with _inference:
        if not dest.exists():
            dest.parent.mkdir(exist_ok=True, parents=True)
            with TemporaryDirectory(dir=dest.parent) as folder:
                tmp = Path(folder)
                samples = decode(vocals, rate=16000)
                original = samples[round(a*16):round(b*16)]
                if rms(original) < .003:
                    raise ValueError("该句没有足够清晰的人声")
                end = window(movie, edit, samples)
                ref, transcript = prompt(movie, edit, samples)
                voice, rate = synthesize(edit["text"], ref, transcript)
                fitted = fit(voice, rate, end-a, b-a, rms(original), tmp)
                file = tmp/"speech.wav"
                file.write_bytes(encode(fitted))
                file.replace(dest)
    with wave.open(str(dest)) as reader:
        return dest, reader.getnframes()/48


def mix(movie, edit, path):
    vocals, music = tracks(movie)
    a, b = edit["start_ms"], edit["end_ms"]
    voice = decode(path)
    size = max(round((b-a)*48), len(voice))
    end = a+size/48
    bg = decode(music, a, end, channels=2)
    if len(bg) < size-240:
        raise ValueError("背景音轨不完整，请核对分轨")
    bg = np.pad(bg[:size], ((0, max(0, size-len(bg))), (0, 0)))
    old = decode(vocals, a, end)
    n = min(len(old), size)
    center = bg[:n].mean(axis=1)
    if rms(center) > .18*rms(old) and abs(float(center @ old[:n])) > .64*n*rms(center)*rms(old[:n]):
        raise ValueError("背景中仍检测到原人声，请复核分轨")
    bg[:len(voice)] += voice[:, None]
    if not np.isfinite(bg).all() or np.mean(abs(bg) > 1.) > .01:
        raise ValueError("混音响度异常，请复核配音")
    fade = min(240, size//2)
    original = decode(media_path(movie.source.work_key)/"preview.mp4", a, end, channels=2)
    if len(original) >= size and fade:
        ramp = np.linspace(0, 1, fade)[:, None]
        bg[:fade] = bg[:fade]*ramp+original[:fade]*(1-ramp)
        bg[-fade:] = bg[-fade:]*(1-ramp)+original[size-fade:size]*ramp
    return bg


def audition(movie, edit, mode, others=(), bounds=None):
    a, b = edit["start_ms"], edit["end_ms"]
    preview = media_path(movie.source.work_key)/"preview.mp4"
    if mode == "original":
        return encode(decode(preview, a, b, channels=2))
    path, _ = prepare(movie, edit)
    if mode == "voice":
        return path.read_bytes()
    lo, hi = bounds or (0, movie.times[-1])
    first, last = max(lo, a-1800), min(hi, b+1800)
    sound = decode(preview, first, last, channels=2).copy()
    for other in others:
        if other["place"] != edit["place"] or other["start_ms"] >= last or other["end_ms"] <= first:
            continue
        segment = mix(movie, other, prepare(movie, other)[0])
        start = round((other["start_ms"]-first)*48)
        lo, hi = max(0, start), min(len(sound), start+len(segment))
        sound[lo:hi] = segment[lo-start:hi-start]
    return encode(sound)
