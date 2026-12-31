"""Local, in-memory comparison of presenters using the sole InsightFace ArcFace 512d engine."""
from __future__ import annotations

from functools import lru_cache
import logging

import cv2
import numpy as np

from app.services.clip_lab_storage import media_path
from app.services.clip_library_media import stamp
from app.services.v1_engine import persona_registry

logger = logging.getLogger(__name__)


@lru_cache(maxsize=128)
def _samples(path: str, signature: str, points: tuple[int, ...]) -> list[np.ndarray]:
    if not persona_registry.face_models_available():
        logger.error("InsightFace ArcFace 模型不可用，跳过整段防重人比对（不回退低维模型）")
        return []
    capture = cv2.VideoCapture(path)
    result: list[np.ndarray] = []
    try:
        for ms in points:
            capture.set(cv2.CAP_PROP_POS_MSEC, ms)
            ok, image = capture.read()
            if not ok or image is None:
                continue
            extracted = persona_registry._detect_primary_face_feature(image, min_width_ratio=0.17)
            if extracted is None:
                continue
            vec = np.asarray(extracted[0], dtype=np.float32).ravel()
            norm = float(np.linalg.norm(vec))
            if norm > 1e-8:
                result.append(vec / norm)
    finally:
        capture.release()
    return result


def samples(movie, span) -> list[np.ndarray]:
    # Never propagate the identities of cutaway models to the presenter.
    path = media_path(movie.source.work_key) / "preview.mp4"
    a, b = (movie.times[x] for x in span)
    cuts = [movie.times[x] for x in movie.revision.cuts if span[0] < x < span[1]]
    points = [a + min(1100, ((cuts or [b])[0] - a) * 0.52), b - min(1100, (b - (cuts or [a])[-1]) * 0.52)]
    try:
        return _samples(str(path), stamp(path), tuple(round(x) for x in points))
    except (OSError, cv2.error, AttributeError):
        return []


def same(a: list[np.ndarray], b: list[np.ndarray]) -> bool:
    th = persona_registry.FACE_MATCH_THRESHOLD
    return any(x.size == y.size and float(x @ y) >= th for x in a for y in b)
