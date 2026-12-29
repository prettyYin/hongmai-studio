"""轻量级时间轴口播提取（可选增强，无模型时优雅降级，绝不阻塞主流程）。"""
from __future__ import annotations

import json
import logging
from pathlib import Path

logger = logging.getLogger(__name__)


def load_speech_cues(work_dir: Path) -> list[dict]:
    """Read cached speech cues if present."""
    path = work_dir / "speech_cues.json"
    if not path.is_file():
        return []
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
        return data if isinstance(data, list) else []
    except (OSError, ValueError):
        return []


def extract_speech_cues(source_path: Path, work_dir: Path, info: dict) -> list[dict]:
    """Extract timestamped speech cues if an optional local ASR backend is installed.

    When no ASR backend or speech model is available, gracefully returns an empty list;
    the multimodal Stage B model reads on-screen captions directly from the storyboard
    contact sheets and classifies audio mode accurately.
    """
    cache = work_dir / "speech_cues.json"
    if cache.is_file():
        return load_speech_cues(work_dir)
    if not info.get("has_audio"):
        cache.write_text("[]", encoding="utf-8")
        return []

    # Optional faster-whisper hook for future high-VRAM server migration
    try:
        from faster_whisper import WhisperModel  # type: ignore
    except ImportError:
        cache.write_text("[]", encoding="utf-8")
        return []

    wav_path = work_dir / "_asr_16k.wav"
    try:
        from app.services.clip_engine import _run, _tool

        _run([
            _tool("ffmpeg"), "-hide_banner", "-v", "error", "-nostdin", "-y",
            "-i", str(source_path.resolve()), "-vn", "-ac", "1", "-ar", "16000",
            str(wav_path),
        ])
        model = WhisperModel("small", device="auto", compute_type="default")
        segments, _ = model.transcribe(str(wav_path), language="zh", vad_filter=True)
        cues = [
            {
                "start_sec": round(float(seg.start), 2),
                "end_sec": round(float(seg.end), 2),
                "text": str(seg.text).strip(),
            }
            for seg in segments
            if str(seg.text).strip()
        ]
        cache.write_text(json.dumps(cues, ensure_ascii=False, indent=2), encoding="utf-8")
        return cues
    except Exception:
        logger.warning("可选 ASR 提取失败，已优雅降级为视觉字幕驱动", exc_info=True)
        cache.write_text("[]", encoding="utf-8")
        return []
    finally:
        wav_path.unlink(missing_ok=True)
