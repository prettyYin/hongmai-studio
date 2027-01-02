"""品牌人物花名册（本地 YuNet 检测 + InsightFace ArcFace 512 维唯一人脸引擎 + 商业身份权威库 + 声纹联动）。

核心职责：
1. 品牌级人物档案 CRUD（三资堂 / 造物者跨品类共用），绑定官方商业身份：
   `CELEBRITY` (明星) / `KOL` (达人) / `KOC` (KOC/种草达人) / `UGC` (素人) / `EXPERT` (专家/主理人)
2. 零 token 本地 InsightFace ArcFace（`w600k_r50.onnx`, 512 维）作为唯一人脸特征引擎（无低维模型回退）
3. 拆片联合认人：
   - 第 1 层：ArcFace 512 维余弦相似度硬匹配（无角标也能认准！）
   - 第 2 层：FaceCluster 匿名簇整簇投票传播
   - 第 3 层：MediaKit 声纹说话人联动传播（特写/手部镜自动继承同声纹正脸命中的身份）
   - 第 4 层：花名册双向证伪（已录入肖像/声纹但本段未命中且低分时否决 VLM 猜名）
   - 第 5 层：文件名辅助提示（绝不单独硬套，仅作校验）
"""
from __future__ import annotations

import base64
import logging
import os
import re
import threading
from functools import lru_cache
from pathlib import Path
from typing import Any

import cv2
import numpy as np
from sqlalchemy import select

from app.models import ClipPersona
from app.services.v1_engine.taxonomy import PERSONA_ROLE_LABELS, normalize_persona_role

logger = logging.getLogger(__name__)

MAX_EMBEDDINGS_PER_PERSONA = 8
MAX_PORTRAIT_UPLOAD_COUNT = 5
FACE_EMBEDDING_DIM = 512
ARCFACE_MIN_FILE_BYTES = 150 * 1024 * 1024
FACE_MATCH_THRESHOLD = 0.45
FACE_PROPAGATE_THRESHOLD = 0.46
FACE_CLUSTER_THRESHOLD = 0.46
FACE_DEDUP_THRESHOLD = 0.92
MAX_VOICE_EMBEDDINGS_PER_PERSONA = 3
VOICE_EMBEDDING_DIM = 192
VOICE_MATCH_THRESHOLD = 0.65
VOICE_MATCH_MARGIN = 0.08
VOICE_DEDUP_THRESHOLD = 0.96
VOICE_SAMPLE_RATE = 16000
VOICE_MIN_ACTIVE_SEC = 1.8
VOICE_MODEL_FILENAME = "3dspeaker_speech_eres2netv2_sv_zh-cn_16k-common.onnx"
_cv_lock = threading.Lock()
_ort_lock = threading.Lock()
_voice_lock = threading.Lock()
_arcface_error_logged = False

# Standard InsightFace ArcFace 112x112 5-point reference landmarks
# Order: left_eye, right_eye, nose_tip, mouth_left, mouth_right
_ARCFACE_REF_112 = np.array(
    [
        [38.2946, 51.6963],
        [73.5318, 51.5014],
        [56.0252, 71.7366],
        [41.5493, 92.3655],
        [70.7299, 92.2041],
    ],
    dtype=np.float32,
)


def _model_root() -> Path:
    env_dir = os.getenv("CLIP_FACE_MODELS", "").strip()
    if env_dir:
        return Path(env_dir)
    return Path(__file__).resolve().parents[3] / "data" / "clip-lab" / "models"


@lru_cache(maxsize=1)
def _load_face_detector(root_str: str):
    """Load YuNet detector for bounding box + 5-point landmarks."""
    det_path = Path(root_str) / "face_detection_yunet_2023mar.onnx"
    if not det_path.is_file():
        return None
    return cv2.FaceDetectorYN.create(str(det_path), "", (320, 320), 0.72)


@lru_cache(maxsize=1)
def _load_arcface_net(model_path_str: str):
    """Load InsightFace ArcFace (w600k_r50.onnx) natively via OpenCV DNN as the sole embedding engine."""
    p = Path(model_path_str)
    if not p.is_file():
        return None
    try:
        net = cv2.dnn.readNetFromONNX(str(p))
        net.setPreferableBackend(cv2.dnn.DNN_BACKEND_OPENCV)
        net.setPreferableTarget(cv2.dnn.DNN_TARGET_CPU)
        return net
    except Exception:
        logger.error("OpenCV DNN 加载 InsightFace ArcFace 模型（%s）失败，不回退低维模型", p, exc_info=True)
        return None


def check_arcface_health() -> dict[str, Any]:
    """Validate YuNet + InsightFace ArcFace (w600k_r50.onnx, 512d) integrity."""
    root = _model_root()
    det_path = root / "face_detection_yunet_2023mar.onnx"
    arc_path = root / "w600k_r50.onnx"
    if not det_path.is_file():
        msg = f"缺少 YuNet 人脸检测模型：{det_path}"
        logger.error(msg)
        return {"ok": False, "engine": "none", "error": msg}
    if not arc_path.is_file():
        msg = f"本地 InsightFace ArcFace 模型（w600k_r50.onnx）缺失：{arc_path}"
        logger.error(msg)
        return {"ok": False, "engine": "none", "error": msg}
    size = arc_path.stat().st_size
    if size < ARCFACE_MIN_FILE_BYTES:
        msg = f"本地 InsightFace ArcFace 模型文件异常或损坏（仅 {size} 字节）：{arc_path}"
        logger.error(msg)
        return {"ok": False, "engine": "none", "error": msg}
    if _load_arcface_net(str(arc_path)) is None:
        msg = f"本地 InsightFace ArcFace 模型（w600k_r50.onnx）加载失败：{arc_path}"
        logger.error(msg)
        return {"ok": False, "engine": "none", "error": msg}
    return {
        "ok": True,
        "engine": "arcface_512",
        "embedding_dim": FACE_EMBEDDING_DIM,
        "model_path": str(arc_path),
        "size_bytes": size,
    }


def active_face_engine() -> str:
    root = _model_root()
    arc_path = root / "w600k_r50.onnx"
    det_path = root / "face_detection_yunet_2023mar.onnx"
    if (
        det_path.is_file()
        and arc_path.is_file()
        and arc_path.stat().st_size >= ARCFACE_MIN_FILE_BYTES
        and _load_arcface_net(str(arc_path)) is not None
    ):
        return "arcface_512"
    return "none"


def active_thresholds() -> tuple[float, float, float]:
    return FACE_MATCH_THRESHOLD, FACE_PROPAGATE_THRESHOLD, FACE_CLUSTER_THRESHOLD


def face_models_available() -> bool:
    return active_face_engine() == "arcface_512"


def _align_arcface_112(image: np.ndarray, face: np.ndarray) -> np.ndarray | None:
    if len(face) < 14:
        return None
    lm = np.array(
        [
            [face[4], face[5]],
            [face[6], face[7]],
            [face[8], face[9]],
            [face[10], face[11]],
            [face[12], face[13]],
        ],
        dtype=np.float32,
    )
    mat, _ = cv2.estimateAffinePartial2D(lm, _ARCFACE_REF_112, method=cv2.LMEDS)
    if mat is None:
        return None
    return cv2.warpAffine(image, mat, (112, 112), borderValue=0.0)


def _extract_arcface_embedding(image: np.ndarray, face: np.ndarray) -> list[float] | None:
    root = _model_root()
    arc_path = root / "w600k_r50.onnx"
    if not arc_path.is_file():
        return None
    net = _load_arcface_net(str(arc_path))
    if net is None:
        return None
    aligned = _align_arcface_112(image, face)
    if aligned is None or aligned.size == 0:
        return None
    blob = cv2.dnn.blobFromImage(aligned, 1.0 / 127.5, (112, 112), (127.5, 127.5, 127.5), swapRB=True)
    with _ort_lock:
        net.setInput(blob)
        raw = net.forward()
    feat = np.asarray(raw, dtype=np.float32).ravel()
    norm = float(np.linalg.norm(feat))
    if feat.size == 0 or norm < 1e-8 or not np.isfinite(feat).all():
        return None
    feat = feat / norm
    return [round(float(x), 6) for x in feat.tolist()]


def cosine_similarity(a: list[float] | np.ndarray, b: list[float] | np.ndarray) -> float:
    va = np.asarray(a, dtype=np.float32).ravel()
    vb = np.asarray(b, dtype=np.float32).ravel()
    if va.size == 0 or va.size != vb.size:
        return 0.0
    na = float(np.linalg.norm(va))
    nb = float(np.linalg.norm(vb))
    if na < 1e-8 or nb < 1e-8:
        return 0.0
    return float(np.dot(va, vb) / (na * nb))


def _encode_avatar(image: np.ndarray, face: np.ndarray) -> str:
    h, w = image.shape[:2]
    x, y, fw, fh = [float(v) for v in face[:4]]
    pad = max(fw, fh) * 0.35
    cx, cy = x + fw / 2.0, y + fh / 2.0
    half = max(fw, fh) / 2.0 + pad
    x1 = max(0, int(round(cx - half)))
    y1 = max(0, int(round(cy - half)))
    x2 = min(w, int(round(cx + half)))
    y2 = min(h, int(round(cy + half)))
    crop = image[y1:y2, x1:x2]
    if crop.size == 0:
        return ""
    small = cv2.resize(crop, (112, 112), interpolation=cv2.INTER_AREA)
    ok, buf = cv2.imencode(".jpg", small, [int(cv2.IMWRITE_JPEG_QUALITY), 82])
    if not ok:
        return ""
    return "data:image/jpeg;base64," + base64.b64encode(bytes(buf)).decode("ascii")


def _detect_primary_face_feature(image: np.ndarray, *, min_width_ratio: float = 0.14) -> tuple[list[float], str, float] | None:
    """Thread-safe YuNet detection + InsightFace ArcFace 512d extraction (no fallback engine)."""
    global _arcface_error_logged
    if not face_models_available():
        if not _arcface_error_logged:
            logger.error("InsightFace ArcFace 512 维模型不可用，跳过人脸特征提取（不回退低维模型）")
            _arcface_error_logged = True
        return None
    try:
        with _cv_lock:
            detector = _load_face_detector(str(_model_root()))
            if detector is None:
                return None
            h, w = image.shape[:2]
            if h < 40 or w < 40:
                return None
            scale = min(1.0, 640.0 / max(h, w))
            resized = cv2.resize(image, (max(1, round(w * scale)), max(1, round(h * scale))), interpolation=cv2.INTER_AREA)
            detector.setInputSize((resized.shape[1], resized.shape[0]))
            _, faces = detector.detect(resized)
            if faces is None or len(faces) == 0:
                return None
            face = max(faces, key=lambda f: float(f[2]) * float(f[3]))
            min_dim = min(resized.shape[0], resized.shape[1])
            if float(face[2]) < min_width_ratio * min_dim:
                return None
            score = float(face[14]) if len(face) > 14 else 0.9
            avatar = _encode_avatar(resized, face)
            arc_vec = _extract_arcface_embedding(resized, face)
            if arc_vec is None or len(arc_vec) != FACE_EMBEDDING_DIM:
                return None
            return arc_vec, avatar, score
    except Exception:
        logger.error("ArcFace 人脸特征提取异常", exc_info=True)
        return None


def extract_portrait_from_bytes(image_bytes: bytes) -> dict[str, Any]:
    """Validate an uploaded portrait image and extract ArcFace 512d embedding + avatar preview."""
    if not image_bytes:
        return {"ok": False, "reason": "图片内容为空"}
    health = check_arcface_health()
    if not health["ok"]:
        return {
            "ok": False,
            "reason": "本地 InsightFace ArcFace 模型（w600k_r50.onnx）缺失或加载失败，请检查模型文件后重试",
        }
    arr = np.frombuffer(image_bytes, dtype=np.uint8)
    image = cv2.imdecode(arr, cv2.IMREAD_COLOR)
    if image is None or image.size == 0:
        return {"ok": False, "reason": "无法解码图片格式（仅支持 JPG/PNG/WebP）"}
    h, w = image.shape[:2]
    if h < 80 or w < 80:
        return {"ok": False, "reason": f"图片分辨率过小（{w}x{h}）"}
    gray = cv2.cvtColor(image, cv2.COLOR_BGR2GRAY)
    blur = float(cv2.Laplacian(gray, cv2.CV_64F).var())
    if blur < 18.0:
        return {"ok": False, "reason": "图片过于模糊，请上传更清晰的正面照"}
    res = _detect_primary_face_feature(image, min_width_ratio=0.10)
    if res is None:
        return {"ok": False, "reason": "未检测到清晰正脸（请避免遮挡/过远/纯侧脸）"}
    vec, avatar, score = res
    if score < 0.72:
        return {"ok": False, "reason": f"正脸置信度偏低（{score:.2f}），建议更换正面光线充足的照片"}
    return {
        "ok": True,
        "reason": "检测到清晰正脸",
        "embedding": vec,
        "embedding_dim": len(vec),
        "avatar_b64": avatar,
        "score": round(score, 3),
        "engine": active_face_engine(),
    }


def extract_face_samples_from_span(
    video_path: Path,
    start_frame: int,
    end_frame: int,
    *,
    max_samples: int = 3,
    probe_points: int = 6,
) -> list[tuple[list[float], str]]:
    """Sample clear, diverse face embeddings from `[start_frame, end_frame)` of a video."""
    if not video_path.is_file() or not face_models_available():
        return []
    span = max(1, int(end_frame) - int(start_frame))
    n_pts = min(probe_points, max(1, span))
    if n_pts == 1:
        indices = [int(start_frame) + span // 2]
    else:
        indices = sorted(set(
            int(start_frame) + int(round((i + 0.5) * span / n_pts))
            for i in range(n_pts)
        ))

    cap = cv2.VideoCapture(str(video_path))
    if not cap.isOpened():
        return []
    collected: list[tuple[list[float], str, float]] = []
    try:
        for idx in indices:
            cap.set(cv2.CAP_PROP_POS_FRAMES, max(0, min(int(end_frame) - 1, idx)))
            ok, img = cap.read()
            if not ok or img is None:
                continue
            res = _detect_primary_face_feature(img)
            if res is None:
                continue
            vec, avatar, conf = res
            if any(cosine_similarity(vec, prev_v) > FACE_DEDUP_THRESHOLD for prev_v, _, _ in collected):
                continue
            collected.append((vec, avatar, conf))
            if len(collected) >= max_samples:
                break
    finally:
        cap.release()
    collected.sort(key=lambda x: x[2], reverse=True)
    return [(v, a) for v, a, _ in collected]


def _persona_dict(p: ClipPersona) -> dict[str, Any]:
    embs = p.face_embeddings or []
    voice_embs = getattr(p, "voice_embeddings", None) or []
    dim = len(embs[0]) if embs and isinstance(embs[0], list) else 0
    return {
        "id": p.id,
        "brand_id": p.brand_id,
        "name": p.name,
        "persona_role": p.persona_role,
        "persona_role_label": PERSONA_ROLE_LABELS.get(p.persona_role, p.persona_role),
        "sample_count": len(embs),
        "max_samples": MAX_EMBEDDINGS_PER_PERSONA,
        "voice_count": len(voice_embs),
        "max_voice_samples": MAX_VOICE_EMBEDDINGS_PER_PERSONA,
        "voice_engine": "3dspeaker_eres2netv2_192",
        "embedding_dim": dim,
        "face_engine": active_face_engine(),
        "avatar_b64": p.avatar_b64 or "",
        "status": p.status or "active",
        "usage_count": int(p.usage_count or 0),
    }


_voice_extractor_cache: dict[str, Any] = {}


def _load_voice_extractor(model_path_str: str):
    """Load local 3D-Speaker ERes2NetV2 (192d) via sherpa_onnx natively on CPU."""
    if model_path_str in _voice_extractor_cache:
        return _voice_extractor_cache[model_path_str]
    p = Path(model_path_str)
    if not p.is_file():
        logger.warning("本地声纹模型缺失：%s", p)
        return None
    try:
        import sherpa_onnx

        cfg = sherpa_onnx.SpeakerEmbeddingExtractorConfig(
            model=str(p),
            num_threads=4,
            provider="cpu",
        )
        extractor = sherpa_onnx.SpeakerEmbeddingExtractor(cfg)
        _voice_extractor_cache[model_path_str] = extractor
        return extractor
    except Exception:
        logger.error("加载本地 3D-Speaker ERes2NetV2 声纹模型失败：%s", p, exc_info=True)
        return None


def voice_models_available() -> bool:
    return (_model_root() / VOICE_MODEL_FILENAME).is_file()


def _decode_audio_16k_mono(input_path: Path, *, max_sec: float = 180.0) -> np.ndarray | None:
    """Decode any audio/video file to 16kHz mono float32 PCM in a single ffmpeg pass."""
    if not input_path.is_file():
        return None
    import subprocess
    from app.services import clip_engine

    try:
        ffmpeg = clip_engine._tool("ffmpeg")
        cmd = [
            ffmpeg, "-v", "error", "-nostdin",
            "-i", str(input_path),
            "-t", f"{max_sec:.2f}",
            "-vn", "-ac", "1", "-ar", str(VOICE_SAMPLE_RATE),
            "-f", "f32le", "-",
        ]
        raw = subprocess.check_output(cmd, timeout=60)
        if not raw:
            return None
        pcm = np.frombuffer(raw, dtype=np.float32).copy()
        peak = float(np.max(np.abs(pcm))) if pcm.size else 0.0
        if peak > 1e-6:
            pcm /= peak
        return pcm
    except Exception as exc:
        logger.warning("解码音频失败 %s: %s", input_path, exc)
        return None


def _trim_active_speech(pcm16k: np.ndarray, *, max_sec: float = 20.0) -> np.ndarray:
    """Energy-gate leading/trailing silence (20ms frames, ±100ms padding) without distorting timbre."""
    if pcm16k.size == 0:
        return pcm16k
    win = int(VOICE_SAMPLE_RATE * 0.02)  # 320 samples (20ms)
    n_frames = pcm16k.size // win
    if n_frames <= 0:
        return pcm16k[: int(VOICE_SAMPLE_RATE * max_sec)]
    shaped = pcm16k[: n_frames * win].reshape(n_frames, win)
    rms = np.sqrt(np.mean(shaped * shaped, axis=1))
    p90 = float(np.percentile(rms, 90))
    thresh = max(0.008, 0.20 * p90)
    active = rms >= thresh
    if not np.any(active):
        return np.zeros(0, dtype=np.float32)
    # Dilate active mask by ±5 frames (±100ms) for natural transitions
    pad = 5
    dilated = active.copy()
    for offset in range(1, pad + 1):
        dilated[:-offset] |= active[offset:]
        dilated[offset:] |= active[:-offset]
    chunks = shaped[dilated].reshape(-1)
    cap = int(VOICE_SAMPLE_RATE * max_sec)
    return chunks[:cap].astype(np.float32)


def extract_voice_embedding_from_pcm(pcm16k: np.ndarray) -> list[float] | None:
    """Extract L2-normalized 192d ERes2NetV2 voiceprint from 16kHz mono float32 PCM."""
    min_samples = int(VOICE_SAMPLE_RATE * VOICE_MIN_ACTIVE_SEC)
    if pcm16k is None or pcm16k.size < min_samples:
        return None
    model_path = _model_root() / VOICE_MODEL_FILENAME
    extractor = _load_voice_extractor(str(model_path))
    if extractor is None:
        return None
    with _voice_lock:
        try:
            stream = extractor.create_stream()
            stream.accept_waveform(VOICE_SAMPLE_RATE, pcm16k.astype(np.float32).tolist())
            stream.input_finished()
            if not extractor.is_ready(stream):
                return None
            raw = np.asarray(extractor.compute(stream), dtype=np.float32).ravel()
        except Exception:
            logger.error("ERes2NetV2 声纹特征提取失败", exc_info=True)
            return None
    norm = float(np.linalg.norm(raw))
    if raw.size == 0 or norm < 1e-8 or not np.isfinite(raw).all():
        return None
    vec = raw / norm
    return [round(float(x), 6) for x in vec.tolist()]


def extract_voice_from_bytes(raw_bytes: bytes, filename: str = "sample.mp3") -> dict[str, Any]:
    """Decode an uploaded audio/video clip, trim silence, and extract a 192d voiceprint."""
    if not raw_bytes:
        return {"ok": False, "reason": "文件内容为空"}
    if not voice_models_available():
        return {"ok": False, "reason": f"本地声纹模型缺失（{VOICE_MODEL_FILENAME}）"}
    import importlib.util
    if importlib.util.find_spec("sherpa_onnx") is None:
        return {"ok": False, "reason": "本地声纹运行库 sherpa-onnx 未安装，请执行 uv pip install sherpa-onnx==2.0.4"}
    from tempfile import TemporaryDirectory

    ext = Path(filename or "sample.mp3").suffix.lower()
    if ext not in (".mp3", ".wav", ".m4a", ".mp4", ".mov", ".aac", ".ogg", ".flac", ".webm"):
        ext = ".mp3"
    with TemporaryDirectory(prefix="hm-voice-") as tmp_dir:
        tmp_path = Path(tmp_dir) / f"input{ext}"
        tmp_path.write_bytes(raw_bytes)
        pcm = _decode_audio_16k_mono(tmp_path, max_sec=90.0)
    if pcm is None or pcm.size == 0:
        return {"ok": False, "reason": "无法解码音轨（请上传含清晰人声的 MP3/WAV/M4A/MP4）"}
    trimmed = _trim_active_speech(pcm, max_sec=25.0)
    active_sec = trimmed.size / float(VOICE_SAMPLE_RATE)
    if active_sec < 2.0:
        return {"ok": False, "reason": f"有效人声过短（仅 {active_sec:.1f} 秒，建议上传 8~20 秒清晰口播）"}
    vec = extract_voice_embedding_from_pcm(trimmed)
    if vec is None:
        return {"ok": False, "reason": "声纹特征提取失败，请更换更清晰的口播片段"}
    return {
        "ok": True,
        "embedding": vec,
        "duration_sec": round(active_sec, 1),
        "engine": "3dspeaker_eres2netv2_192",
        "reason": f"入库成功（有效人声 {active_sec:.1f} 秒）",
    }


def upload_persona_voices(
    db,
    persona_id: int,
    files: list[tuple[str, bytes]],
) -> dict[str, Any]:
    persona = db.get(ClipPersona, persona_id)
    if persona is None:
        raise ValueError("人物档案不存在")
    if not files:
        raise ValueError("请至少选择一段音频或视频文件")
    embs = list(getattr(persona, "voice_embeddings", None) or [])
    added = 0
    details: list[dict[str, Any]] = []
    for fname, raw in files[:MAX_VOICE_EMBEDDINGS_PER_PERSONA]:
        res = extract_voice_from_bytes(raw, fname)
        if not res["ok"]:
            details.append({"filename": fname, "ok": False, "reason": res["reason"]})
            continue
        vec = res["embedding"]
        if any(cosine_similarity(vec, prev) > VOICE_DEDUP_THRESHOLD for prev in embs):
            details.append({"filename": fname, "ok": False, "reason": "与已有音色高度重复，已跳过"})
            continue
        if len(embs) >= MAX_VOICE_EMBEDDINGS_PER_PERSONA:
            embs.pop(0)
        embs.append(vec)
        added += 1
        details.append({
            "filename": fname,
            "ok": True,
            "duration_sec": res["duration_sec"],
            "engine": res["engine"],
            "reason": res["reason"],
        })
    persona.voice_embeddings = list(embs)
    db.commit()
    db.refresh(persona)
    return {
        "persona": _persona_dict(persona),
        "added_samples": added,
        "results": details,
    }


def clear_persona_voices(db, persona_id: int) -> dict[str, Any]:
    persona = db.get(ClipPersona, persona_id)
    if persona is None:
        raise ValueError("人物档案不存在")
    persona.voice_embeddings = []
    db.commit()
    db.refresh(persona)
    return _persona_dict(persona)


def match_speakers_against_roster_voices(
    roster: list[Any],
    video_path: Path | None,
    speech_cues: list[dict[str, Any]],
    *,
    threshold: float = VOICE_MATCH_THRESHOLD,
    min_margin: float = VOICE_MATCH_MARGIN,
    raw_scores_out: dict[str, dict[str, float]] | None = None,
) -> dict[str, dict[str, Any]]:
    """Match MediaKit speaker clusters in one video against roster ERes2NetV2 voiceprints."""
    with_voices = [p for p in roster if (getattr(p, "voice_embeddings", None) or [])]
    if not with_voices or video_path is None or not video_path.is_file() or not speech_cues:
        return {}
    if not voice_models_available():
        return {}

    cues_by_spk: dict[str, list[tuple[float, float]]] = {}
    for cue in speech_cues:
        if not isinstance(cue, dict) or cue.get("suppressed_bgm"):
            continue
        spk = str(cue.get("speaker") or "").strip()
        if not spk or spk == "unknown":
            continue
        st = float(cue.get("start_sec") or 0.0)
        ed = float(cue.get("end_sec") or st)
        if ed - st >= 0.4:
            cues_by_spk.setdefault(spk, []).append((st, ed))
    if not cues_by_spk:
        return {}

    pcm = _decode_audio_16k_mono(video_path, max_sec=600.0)
    if pcm is None or pcm.size == 0:
        return {}

    hits: dict[str, dict[str, Any]] = {}
    for spk, segs in cues_by_spk.items():
        chunks: list[np.ndarray] = []
        total_sec = 0.0
        for st, ed in segs:
            take_dur = min(ed - st, max(0.0, 20.0 - total_sec))
            if take_dur < 0.4:
                continue
            a = max(0, int(round(st * VOICE_SAMPLE_RATE)))
            b = min(pcm.size, int(round((st + take_dur) * VOICE_SAMPLE_RATE)))
            if b - a > 0:
                chunks.append(pcm[a:b])
                total_sec += (b - a) / float(VOICE_SAMPLE_RATE)
            if total_sec >= 20.0:
                break
        if not chunks or total_sec < VOICE_MIN_ACTIVE_SEC:
            continue
        vec = extract_voice_embedding_from_pcm(np.concatenate(chunks))
        if not vec:
            continue
        per_persona: list[tuple[float, Any]] = []
        for p in with_voices:
            p_best = max(
                (cosine_similarity(vec, v_emb) for v_emb in (getattr(p, "voice_embeddings", None) or [])),
                default=-1.0,
            )
            if p_best > -1.0:
                per_persona.append((p_best, p))
                if raw_scores_out is not None:
                    raw_scores_out.setdefault(spk, {})[str(p.name)] = round(float(p_best), 4)
        if not per_persona:
            continue
        per_persona.sort(key=lambda x: x[0], reverse=True)
        best_score, best_p = per_persona[0]
        second_score = per_persona[1][0] if len(per_persona) >= 2 else -1.0
        margin_ok = len(per_persona) < 2 or (best_score - second_score) >= min_margin
        if best_score >= threshold and margin_ok:
            logger.info(
                "声纹命中说话人 Speaker %s -> %s（分数 %.3f，第二名 %.3f，阈值 %.2f）",
                spk, best_p.name, best_score, second_score if len(per_persona) >= 2 else 0.0, threshold,
            )
            hits[spk] = {
                "name": str(best_p.name),
                "persona_role": str(best_p.persona_role),
                "score": round(best_score, 3),
                "source": "voiceprint",
                "status": str(getattr(best_p, "status", "active") or "active"),
            }
        elif best_score >= threshold:
            logger.info(
                "声纹候选分差过小未命中 Speaker %s -> %s（分数 %.3f，第二名 %.3f，最小分差 %.2f）",
                spk, best_p.name, best_score, second_score, min_margin,
            )
    return hits


def upload_persona_portraits(
    db,
    persona_id: int,
    images: list[tuple[str, bytes]],
) -> dict[str, Any]:
    persona = db.get(ClipPersona, persona_id)
    if persona is None:
        raise ValueError("人物档案不存在")
    if not images:
        raise ValueError("请至少选择一张肖像照片")
    health = check_arcface_health()
    if not health["ok"]:
        raise ValueError("本地 InsightFace ArcFace 模型（w600k_r50.onnx）缺失或加载失败，请检查模型文件后重试")
    batch = images[:MAX_PORTRAIT_UPLOAD_COUNT]
    details: list[dict[str, Any]] = []
    # Strictly retain only 512d ArcFace embeddings (never mix heterogeneous vectors)
    embs = [list(v) for v in (persona.face_embeddings or []) if isinstance(v, list) and len(v) == FACE_EMBEDDING_DIM]
    added = 0
    for fname, raw in batch:
        res = extract_portrait_from_bytes(raw)
        if not res["ok"]:
            details.append({"filename": fname, "ok": False, "reason": res["reason"]})
            continue
        vec = res["embedding"]
        if any(cosine_similarity(vec, prev) > FACE_DEDUP_THRESHOLD for prev in embs):
            details.append({"filename": fname, "ok": False, "reason": "与已有样本高度重复，已跳过"})
            continue
        if len(embs) >= MAX_EMBEDDINGS_PER_PERSONA:
            # Replace oldest sample so manual portrait uploads always take effect
            embs.pop(0)
        embs.append(vec)
        added += 1
        if not persona.avatar_b64 or added == 1:
            persona.avatar_b64 = res["avatar_b64"]
        details.append({
            "filename": fname,
            "ok": True,
            "score": res["score"],
            "engine": res["engine"],
            "reason": f"入库成功（{res['embedding_dim']}维）",
        })
    persona.face_embeddings = embs
    db.commit()
    db.refresh(persona)
    return {
        "persona": _persona_dict(persona),
        "added_samples": added,
        "results": details,
    }


def clear_persona_portraits(db, persona_id: int) -> dict[str, Any]:
    persona = db.get(ClipPersona, persona_id)
    if persona is None:
        raise ValueError("人物档案不存在")
    persona.face_embeddings = []
    persona.avatar_b64 = None
    db.commit()
    db.refresh(persona)
    return _persona_dict(persona)


def load_brand_roster(db, brand_id: int) -> list[ClipPersona]:
    return list(
        db.scalars(
            select(ClipPersona)
            .where(ClipPersona.brand_id == brand_id)
            .order_by(ClipPersona.usage_count.desc(), ClipPersona.id)
        ).all()
    )


def list_personas(db, brand_id: int) -> list[dict[str, Any]]:
    return [_persona_dict(p) for p in load_brand_roster(db, brand_id)]


def create_or_enroll_persona(
    db,
    *,
    brand_id: int,
    name: str,
    persona_role: str = "KOC",
    status: str = "active",
    source_path: Path | None = None,
    start_frame: int | None = None,
    end_frame: int | None = None,
) -> dict[str, Any]:
    clean_name = str(name or "").strip()[:64]
    if not clean_name:
        raise ValueError("人物姓名不能为空")
    role = normalize_persona_role(persona_role)
    if role == "GENERIC":
        role = "KOC"
    clean_status = "expired" if str(status or "").strip().lower() == "expired" else "active"

    existing = db.scalar(
        select(ClipPersona).where(ClipPersona.brand_id == brand_id, ClipPersona.name == clean_name)
    )
    if existing is None:
        persona = ClipPersona(
            brand_id=brand_id,
            name=clean_name,
            persona_role=role,
            face_embeddings=[],
            avatar_b64=None,
            status=clean_status,
            usage_count=0,
        )
        db.add(persona)
        db.flush()
    else:
        persona = existing
        persona.persona_role = role
        persona.status = clean_status

    added_samples = 0
    if source_path is not None and start_frame is not None and end_frame is not None and end_frame > start_frame:
        samples = extract_face_samples_from_span(source_path, start_frame, end_frame, max_samples=3)
        embs = list(persona.face_embeddings or [])
        for vec, avatar in samples:
            if len(embs) >= MAX_EMBEDDINGS_PER_PERSONA:
                break
            if any(cosine_similarity(vec, prev) > FACE_DEDUP_THRESHOLD for prev in embs):
                continue
            embs.append(vec)
            added_samples += 1
            if not persona.avatar_b64 and avatar:
                persona.avatar_b64 = avatar
        persona.face_embeddings = embs
    db.commit()
    db.refresh(persona)
    out = _persona_dict(persona)
    out["added_samples"] = added_samples
    return out


def update_persona(
    db,
    persona_id: int,
    *,
    name: str | None = None,
    persona_role: str | None = None,
    status: str | None = None,
    source_path: Path | None = None,
    start_frame: int | None = None,
    end_frame: int | None = None,
) -> dict[str, Any]:
    persona = db.get(ClipPersona, persona_id)
    if persona is None:
        raise ValueError("人物档案不存在")
    if name is not None and name.strip():
        clean_name = name.strip()[:64]
        dup = db.scalar(
            select(ClipPersona).where(
                ClipPersona.brand_id == persona.brand_id,
                ClipPersona.name == clean_name,
                ClipPersona.id != persona.id,
            )
        )
        if dup is not None:
            raise ValueError(f"当前品牌花名册中已存在「{clean_name}」")
        persona.name = clean_name
    if persona_role is not None:
        role = normalize_persona_role(persona_role)
        if role != "GENERIC":
            persona.persona_role = role
    if status is not None:
        persona.status = "expired" if str(status).strip().lower() == "expired" else "active"

    added_samples = 0
    if source_path is not None and start_frame is not None and end_frame is not None and end_frame > start_frame:
        samples = extract_face_samples_from_span(source_path, start_frame, end_frame, max_samples=2)
        embs = list(persona.face_embeddings or [])
        for vec, avatar in samples:
            if len(embs) >= MAX_EMBEDDINGS_PER_PERSONA:
                break
            if any(cosine_similarity(vec, prev) > FACE_DEDUP_THRESHOLD for prev in embs):
                continue
            embs.append(vec)
            added_samples += 1
            if not persona.avatar_b64 and avatar:
                persona.avatar_b64 = avatar
        persona.face_embeddings = embs
    db.commit()
    db.refresh(persona)
    out = _persona_dict(persona)
    out["added_samples"] = added_samples
    return out


def delete_persona(db, persona_id: int) -> bool:
    persona = db.get(ClipPersona, persona_id)
    if persona is None:
        return False
    db.delete(persona)
    db.commit()
    return True


def harvest_face_sample_if_matched(
    db,
    brand_id: int,
    persona_name: str,
    video_path: Path,
    start_frame: int,
    end_frame: int,
) -> bool:
    """Silently enrich an existing roster persona with 1 diverse face sample on human confirm."""
    clean = str(persona_name or "").strip()
    if not clean or end_frame <= start_frame:
        return False
    persona = db.scalar(
        select(ClipPersona).where(
            ClipPersona.brand_id == brand_id,
            ClipPersona.name == clean,
        )
    )
    if persona is None:
        return False
    embs = list(persona.face_embeddings or [])
    persona.usage_count = int(persona.usage_count or 0) + 1
    if len(embs) >= MAX_EMBEDDINGS_PER_PERSONA:
        return False
    samples = extract_face_samples_from_span(video_path, start_frame, end_frame, max_samples=1, probe_points=4)
    if not samples:
        return False
    vec, avatar = samples[0]
    if any(cosine_similarity(vec, prev) > FACE_DEDUP_THRESHOLD for prev in embs):
        return False
    embs.append(vec)
    persona.face_embeddings = embs
    if not persona.avatar_b64 and avatar:
        persona.avatar_b64 = avatar
    return True


def resolve_persona_by_name(roster: list[Any], raw_name: str) -> Any | None:
    """Exact match against roster standard name."""
    target = str(raw_name or "").strip().casefold()
    if not target:
        return None
    for p in roster:
        if str(getattr(p, "name", "")).strip().casefold() == target:
            return p
    return None


def _cluster_label(idx: int) -> str:
    if 0 <= idx < 26:
        return f"Face#{chr(ord('A') + idx)}"
    return f"Face#{idx + 1}"


def extract_shot_face_embeddings(
    video_path: Path | None,
    shots: list[dict[str, Any]],
) -> dict[int, list[float]]:
    """Extract one primary ArcFace 512d embedding per shot in a single VideoCapture pass."""
    if video_path is None or not video_path.is_file() or not shots:
        return {}
    if not face_models_available():
        logger.error("InsightFace ArcFace 模型不可用，拆片已跳过本地人脸向量层并降级为「声纹 + VLM 视觉 + 别名」")
        return {}
    cap = cv2.VideoCapture(str(video_path))
    if not cap.isOpened():
        return {}
    out: dict[int, list[float]] = {}
    try:
        for shot in shots:
            ix = int(shot["index"])
            a = int(shot["start_frame"])
            b = max(a + 1, int(shot["end_frame"]))
            dur = float(shot.get("end_sec", 0.0) or 0.0) - float(shot.get("start_sec", 0.0) or 0.0)
            span = b - a
            if dur >= 2.5 and span >= 6:
                probes = sorted({
                    min(b - 1, max(a, a + int(span * 0.25))),
                    min(b - 1, max(a, a + span // 2)),
                    min(b - 1, max(a, a + int(span * 0.75))),
                })
            else:
                probes = [min(b - 1, max(a, a + span // 2))]
            best_vec: list[float] | None = None
            best_conf = -1.0
            for fr in probes:
                cap.set(cv2.CAP_PROP_POS_FRAMES, fr)
                ok, img = cap.read()
                if not ok or img is None:
                    continue
                extracted = _detect_primary_face_feature(img)
                if extracted is None:
                    continue
                vec, _avatar, conf = extracted
                if conf > best_conf:
                    best_conf = conf
                    best_vec = vec
            if best_vec is not None:
                out[ix] = best_vec
    finally:
        cap.release()
    return out


def cluster_shot_faces(
    shot_embeddings: dict[int, list[float]],
    *,
    threshold: float | None = None,
) -> dict[int, str]:
    """Deterministic greedy centroid clustering assigning anonymous Face#A/B/... labels."""
    if not shot_embeddings:
        return {}
    if threshold is None:
        _, _, threshold = active_thresholds()
    clusters: list[tuple[str, np.ndarray, int]] = []
    assignments: dict[int, str] = {}
    for ix in sorted(shot_embeddings):
        vec = np.asarray(shot_embeddings[ix], dtype=np.float32).ravel()
        norm = float(np.linalg.norm(vec))
        if norm < 1e-8:
            continue
        vec = vec / norm
        best_pos = -1
        best_sim = -1.0
        for pos, (_label, centroid, _cnt) in enumerate(clusters):
            if centroid.size != vec.size:
                continue
            sim = float(np.dot(vec, centroid))
            if sim > best_sim:
                best_sim = sim
                best_pos = pos
        if best_pos >= 0 and best_sim >= threshold:
            label, centroid, cnt = clusters[best_pos]
            merged = centroid * cnt + vec
            m_norm = float(np.linalg.norm(merged))
            if m_norm >= 1e-8:
                merged = merged / m_norm
            clusters[best_pos] = (label, merged, cnt + 1)
            assignments[ix] = label
        else:
            label = _cluster_label(len(clusters))
            clusters.append((label, vec, 1))
            assignments[ix] = label
    return assignments


def summarize_span_faces(shot_indices: list[int], face_clusters: dict[int, str]) -> dict[str, Any]:
    counts: dict[str, int] = {}
    for ix in shot_indices:
        lbl = face_clusters.get(int(ix))
        if lbl:
            counts[lbl] = counts.get(lbl, 0) + 1
    total = sum(counts.values())
    if total == 0:
        return {
            "face_shot_count": 0,
            "unique_faces": 0,
            "dominant_face": None,
            "dominant_count": 0,
            "dominant_ratio": 0.0,
            "counts": {},
        }
    dom_face, dom_cnt = max(counts.items(), key=lambda kv: kv[1])
    return {
        "face_shot_count": total,
        "unique_faces": len(counts),
        "dominant_face": dom_face,
        "dominant_count": dom_cnt,
        "dominant_ratio": round(dom_cnt / total, 4),
        "counts": counts,
    }


def _contiguous_speaker_runs(
    shots: list[dict[str, Any]],
    speech_by_shot: dict[int, dict[str, Any]],
    *,
    max_silent_bridge: int = 2,
) -> list[tuple[str, list[dict[str, Any]]]]:
    """Group consecutive shots sharing the same primary speaker, bridging <=2 silent shots flanked by that speaker."""
    ordered = sorted(shots, key=lambda s: int(s["index"]))
    if not ordered:
        return []
    prim: list[str] = []
    for shot in ordered:
        ix = int(shot["index"])
        spks = (speech_by_shot.get(ix) or {}).get("speakers") or []
        s0 = str(spks[0]) if spks else ""
        prim.append("" if (not s0 or s0 == "unknown") else s0)

    # Bridge short silent gaps flanked on both sides by the same non-empty speaker
    resolved = list(prim)
    n = len(ordered)
    i = 0
    while i < n:
        if resolved[i]:
            i += 1
            continue
        j = i
        while j < n and not resolved[j]:
            j += 1
        gap = j - i
        if 0 < gap <= max_silent_bridge and i > 0 and j < n and resolved[i - 1] and resolved[i - 1] == resolved[j]:
            for k in range(i, j):
                resolved[k] = resolved[i - 1]
        i = j

    runs: list[tuple[str, list[dict[str, Any]]]] = []
    cur_spk = ""
    cur_shots: list[dict[str, Any]] = []
    for shot, spk in zip(ordered, resolved):
        if not spk:
            if cur_shots:
                runs.append((cur_spk, cur_shots))
                cur_spk = ""
                cur_shots = []
            continue
        if spk == cur_spk:
            cur_shots.append(shot)
        else:
            if cur_shots:
                runs.append((cur_spk, cur_shots))
            cur_spk = spk
            cur_shots = [shot]
    if cur_shots:
        runs.append((cur_spk, cur_shots))
    return runs


def match_shots_against_roster(
    roster: list[Any],
    video_path: Path | None,
    shots: list[dict[str, Any]],
    speech_by_shot: dict[int, dict[str, Any]],
    *,
    threshold: float | None = None,
    propagate_threshold: float | None = None,
    shot_embeddings: dict[int, list[float]] | None = None,
    face_clusters: dict[int, str] | None = None,
    lip_motion_by_shot: dict[int, dict[str, Any]] | None = None,
    raw_voice_scores_by_speaker: dict[str, dict[str, float]] | None = None,
) -> dict[int, dict[str, Any]]:
    """3-layer biometric identity resolution: ArcFace 512d + FaceCluster voting + local speaker propagation."""
    if not roster or not shots:
        return {}
    auto_match_th, auto_prop_th, _ = active_thresholds()
    if threshold is None:
        threshold = auto_match_th
    if propagate_threshold is None:
        propagate_threshold = auto_prop_th

    hits: dict[int, dict[str, Any]] = {}
    with_embs = [p for p in roster if (getattr(p, "face_embeddings", None) or [])]
    embs: dict[int, list[float]] = dict(shot_embeddings) if shot_embeddings is not None else {}

    # Layer 1: Local YuNet + InsightFace ArcFace 512d cosine similarity (no fallback engine)
    if with_embs:
        if shot_embeddings is None:
            embs = extract_shot_face_embeddings(video_path, shots)
        for shot in shots:
            ix = int(shot["index"])
            vec = embs.get(ix)
            if not vec:
                continue
            best_p = None
            best_score = -1.0
            for p in with_embs:
                for emb in (getattr(p, "face_embeddings", None) or []):
                    sc = cosine_similarity(vec, emb)
                    if sc > best_score:
                        best_score = sc
                        best_p = p
            if best_p is not None and best_score >= threshold:
                hits[ix] = {
                    "name": str(best_p.name),
                    "persona_role": str(best_p.persona_role),
                    "score": round(best_score, 3),
                    "source": "face",
                    "status": str(getattr(best_p, "status", "active") or "active"),
                }

    # Layer 2: FaceCluster whole-cluster voting propagation (boosts profile/makeup/dim-light shots)
    if face_clusters and hits:
        cluster_votes: dict[str, dict[str, tuple[float, int, Any]]] = {}
        for ix, hit in hits.items():
            cl = face_clusters.get(ix)
            if not cl:
                continue
            p_obj = next((p for p in roster if str(p.name) == hit["name"]), None)
            if p_obj is None:
                continue
            bucket = cluster_votes.setdefault(cl, {})
            prev_sc, prev_cnt, _ = bucket.get(hit["name"], (0.0, 0, p_obj))
            bucket[hit["name"]] = (max(prev_sc, float(hit["score"])), prev_cnt + 1, p_obj)
        for cl, votes in cluster_votes.items():
            ordered_v = sorted(votes.items(), key=lambda kv: (kv[1][1], kv[1][0]), reverse=True)
            best_name, (best_sc, cnt, p_obj) = ordered_v[0]
            has_conflict = len(ordered_v) > 1 and ordered_v[1][1][1] >= cnt
            if not has_conflict and (cnt >= 2 or best_sc >= max(propagate_threshold, 0.45)):
                for ix, shot_cl in face_clusters.items():
                    if shot_cl == cl and ix not in hits:
                        hits[ix] = {
                            "name": best_name,
                            "persona_role": str(p_obj.persona_role),
                            "score": round(best_sc, 3),
                            "source": "face+cluster",
                            "status": str(getattr(p_obj, "status", "active") or "active"),
                        }

    # Layer 3: Local contiguous-run speaker propagation (NO_FACE macro/closeup shots only).
    # Guards against voiceover montages that splice in a cameo celebrity shot:
    #   1) Strictly scoped to one contiguous speaker run (never crosses another speaker's segment).
    #   2) Denominator counts ACTIVE talking faces only (silent B-roll models don't dilute dominance).
    #   3) Requires >=60% active-face dominance AND (>=2 active hits OR >=30% of run duration).
    #   4) Voiceprint veto (<0.50) when the persona has enrolled voice embeddings.
    #   5) Never overwrites shots that already have another detected face embedding.
    has_lip_map = lip_motion_by_shot is not None
    lip_map = lip_motion_by_shot or {}
    voice_scores_map = raw_voice_scores_by_speaker or {}

    def _is_active_face(ix: int) -> bool:
        if ix not in embs:
            return False
        if has_lip_map:
            return (lip_map.get(ix) or {}).get("status") == "ACTIVE"
        return True

    for spk, run_shots in _contiguous_speaker_runs(shots, speech_by_shot):
        run_dur_sec = sum(
            max(0.0, float(s.get("end_sec", 0.0) or 0.0) - float(s.get("start_sec", 0.0) or 0.0))
            for s in run_shots
        )
        total_active_faces = sum(1 for s in run_shots if _is_active_face(int(s["index"])))
        if total_active_faces <= 0:
            continue

        run_votes: dict[str, tuple[float, int, float, Any]] = {}
        for shot in run_shots:
            ix = int(shot["index"])
            hit = hits.get(ix)
            if not hit or hit["score"] < propagate_threshold:
                continue
            if hit.get("source") not in ("face", "face+cluster"):
                continue
            if not _is_active_face(ix):
                continue
            p_obj = next((p for p in roster if str(p.name) == hit["name"]), None)
            if p_obj is None:
                continue
            s_dur = max(0.0, float(shot.get("end_sec", 0.0) or 0.0) - float(shot.get("start_sec", 0.0) or 0.0))
            prev_sc, prev_cnt, prev_dur, _ = run_votes.get(hit["name"], (0.0, 0, 0.0, p_obj))
            run_votes[hit["name"]] = (max(prev_sc, float(hit["score"])), prev_cnt + 1, prev_dur + s_dur, p_obj)

        if not run_votes:
            continue
        best_name, (best_sc, active_cnt, active_dur, p_obj) = max(
            run_votes.items(), key=lambda kv: (kv[1][1], kv[1][0]),
        )

        # Guard A: Voiceprint veto when persona has enrolled voice embeddings
        if getattr(p_obj, "voice_embeddings", None):
            spk_scores = voice_scores_map.get(spk) or {}
            if best_name in spk_scores and float(spk_scores[best_name]) < 0.50:
                continue

        # Guard B: Active-face dominance (>=60%)
        if (active_cnt / total_active_faces) < 0.60:
            continue

        # Guard C: Minimum speaking evidence (>=2 active shots OR >=30% of run duration)
        if active_cnt < 2 and not (run_dur_sec > 0.0 and (active_dur / run_dur_sec) >= 0.30):
            continue

        for shot in run_shots:
            ix = int(shot["index"])
            if ix in hits or ix in embs:
                continue
            hits[ix] = {
                "name": best_name,
                "persona_role": str(p_obj.persona_role),
                "score": round(best_sc, 3),
                "source": "face+speaker",
                "status": str(getattr(p_obj, "status", "active") or "active"),
            }

    return hits


def compute_raw_face_max_by_name(
    roster: list[Any],
    shot_embeddings: dict[int, list[float]] | None,
    start_shot: int,
    end_shot: int,
) -> dict[str, float]:
    """Compute raw max ArcFace cosine similarity per enrolled roster persona in `[start_shot, end_shot]`."""
    if not roster or not shot_embeddings:
        return {}
    out: dict[str, float] = {}
    for p in roster:
        embs = getattr(p, "face_embeddings", None) or []
        if not embs:
            continue
        pname = str(getattr(p, "name", "") or "").strip()
        if not pname:
            continue
        best = -1.0
        saw = False
        for ix in range(int(start_shot), int(end_shot) + 1):
            vec = shot_embeddings.get(ix)
            if not vec:
                continue
            saw = True
            for emb in embs:
                sc = cosine_similarity(vec, emb)
                if sc > best:
                    best = sc
        if saw:
            out[pname] = round(float(best), 4)
    return out


def verify_roster_claim(
    brand_roster: list[Any],
    claimed_name: str,
    face_hits: dict[int, dict[str, Any]],
    speaker_voice_hits: dict[str, dict[str, Any]],
    start_shot: int,
    end_shot: int,
    speech_by_shot: dict[int, dict[str, Any]] | None = None,
    *,
    raw_face_max_by_name: dict[str, float] | None = None,
    raw_voice_max_by_name: dict[str, float] | None = None,
    min_face_reject: float = 0.35,
    min_voice_reject: float = 0.55,
) -> dict[str, Any]:
    """Bidirectionally falsify a VLM-claimed roster persona name against enrolled biometrics.

    Returns `{"verified": bool, "rejected": bool, "reason": str}`:
    - Not in roster or no enrolled face/voice embeddings: cannot falsify -> `rejected=False`.
    - Positive face or voiceprint hit inside `[start_shot, end_shot]` -> `verified=True`.
    - Enrolled with face and/or voice, zero hits inside span, and every measured score is below
      rejection threshold (`face < min_face_reject` and `voice < min_voice_reject`) -> `rejected=True`.
    """
    matched = resolve_persona_by_name(brand_roster, claimed_name)
    if matched is None:
        return {"verified": False, "rejected": False, "reason": ""}
    pname = str(getattr(matched, "name", "") or "").strip()
    has_face = bool(getattr(matched, "face_embeddings", None) or [])
    has_voice = bool(getattr(matched, "voice_embeddings", None) or [])
    if not has_face and not has_voice:
        return {"verified": False, "rejected": False, "reason": ""}

    target_cf = pname.casefold()
    st_s, ed_s = int(start_shot), int(end_shot)
    for ix in range(st_s, ed_s + 1):
        fh = face_hits.get(ix)
        if fh and str(fh.get("name") or "").strip().casefold() == target_cf:
            return {"verified": True, "rejected": False, "reason": ""}
        if speech_by_shot:
            for spk in (speech_by_shot.get(ix) or {}).get("speakers") or []:
                vh = speaker_voice_hits.get(str(spk))
                if vh and str(vh.get("name") or "").strip().casefold() == target_cf:
                    return {"verified": True, "rejected": False, "reason": ""}

    face_raw = (raw_face_max_by_name or {}).get(pname)
    voice_raw = (raw_voice_max_by_name or {}).get(pname)
    if has_face and face_raw is not None and float(face_raw) >= float(min_face_reject):
        return {"verified": False, "rejected": False, "reason": ""}
    if has_voice and voice_raw is not None and float(voice_raw) >= float(min_voice_reject):
        return {"verified": False, "rejected": False, "reason": ""}

    return {
        "verified": False,
        "rejected": True,
        "reason": "花名册双向证伪：已录入肖像/声纹但本段未命中",
    }


def format_roster_for_prompt(roster: list[Any], video_name: str = "") -> str:
    if not roster:
        return ""
    lines = []
    name_hints = []
    v_low = (video_name or "").casefold()
    for p in roster[:60]:
        name = str(getattr(p, "name", "")).strip()
        role = str(getattr(p, "persona_role", "KOC"))
        role_zh = PERSONA_ROLE_LABELS.get(role, role)
        status_str = " [授权已到期]" if getattr(p, "status", "active") == "expired" else ""
        lines.append(f"- {name} | {role}({role_zh}){status_str}")
        if v_low and name and name.casefold() in v_low:
            name_hints.append(f"{name}({role_zh})")
    block = "\n".join(lines)
    if name_hints:
        block += f"\n文件名可能涉及的花名册人物（仅作辅助核对，严禁无画面/声纹证据硬套）：{'、'.join(dict.fromkeys(name_hints))}"
    return block
