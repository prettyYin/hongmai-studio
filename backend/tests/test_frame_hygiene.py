"""Tests for opening cover frame removal, edge black-frame detection, audio/video split rendering."""
from __future__ import annotations

import hashlib
import json
import subprocess
import wave
from pathlib import Path

import cv2
import numpy as np
import pytest
from sqlalchemy import create_engine, select
from sqlalchemy.orm import sessionmaker

from app.config import settings
from app.models import (
    Base,
    Brand,
    BrandSpu,
    ClipAsset,
    ClipFrameworkRevision,
    ClipRevision,
    ClipSource,
    Role,
    User,
)
from app.schemas.clip_remix import Position, RemixPlan
from app.seed import seed_database
from app.services import clip_engine, clip_remix_media
from app.services.v1_engine import catalog_v1, clean_v1, frame_hygiene, pipeline
from app.services.v1_engine.taxonomy import V1AnalysisResult


def _colored_frame(w: int, h: int, bgr: tuple[int, int, int], *, stripe_x: int | None = None) -> np.ndarray:
    img = np.zeros((h, w, 3), dtype=np.uint8)
    img[:, :] = bgr
    if stripe_x is not None:
        x0 = max(0, stripe_x % w)
        img[:, x0:min(w, x0 + 18)] = (240, 240, 240)
    return img


def _write_mp4(
    path: Path,
    frames: list[np.ndarray],
    *,
    fps: int = 25,
    audio_segments: list[tuple[int, float | None]] | None = None,
) -> Path:
    """Write an MP4 from BGR frames with optional per-segment sine/silence audio."""
    ffmpeg = clip_engine._tool("ffmpeg")
    h, w = frames[0].shape[:2]
    rgb_bytes = b"".join(cv2.cvtColor(f, cv2.COLOR_BGR2RGB).tobytes() for f in frames)
    audio_args: list[str] = []
    wav_path = path.with_suffix(".wav")
    try:
        if audio_segments is not None:
            chunks = []
            for n_frames, hz in audio_segments:
                n_samples = round(n_frames * 48000 / fps)
                if hz is None:
                    chunks.append(np.zeros(n_samples, dtype="<i2"))
                else:
                    t = np.arange(n_samples, dtype=np.float64) / 48000.0
                    chunks.append((np.sin(2.0 * np.pi * hz * t) * 14000).astype("<i2"))
            pcm = np.concatenate(chunks)
            with wave.open(str(wav_path), "wb") as wf:
                wf.setparams((1, 2, 48000, 0, "NONE", "not compressed"))
                wf.writeframes(pcm.tobytes())
            audio_args = ["-i", str(wav_path), "-c:a", "aac", "-b:a", "128k"]
        subprocess.run(
            [
                ffmpeg, "-v", "error", "-y",
                "-f", "rawvideo", "-pix_fmt", "rgb24", "-video_size", f"{w}x{h}",
                "-framerate", str(fps), "-i", "pipe:0",
                *audio_args,
                "-c:v", "libx264", "-preset", "ultrafast", "-g", "12", "-pix_fmt", "yuv420p",
                "-movflags", "+faststart", "-f", "mp4", str(path),
            ],
            input=rgb_bytes,
            capture_output=True,
            check=True,
            timeout=60,
        )
    finally:
        wav_path.unlink(missing_ok=True)
    return path


def _make_sample_v1_result(frame_count: int, shots: list[tuple[int, int]], *, hygiene: dict | None = None) -> V1AnalysisResult:
    fps = 25.0
    shot_objs = []
    for idx, (a, b) in enumerate(shots, 1):
        shot_objs.append({
            "index": idx,
            "start_frame": a,
            "end_frame": b,
            "start_sec": round(a / fps, 3),
            "end_sec": round(b / fps, 3),
            "sg_function": "SG_DEMO",
            "subject_zone": "ZONE_FACE",
            "canonical_intent": f"动作演示{idx}",
            "replace_policy": "FREE",
            "action_tags": ["动作演示"],
            "visual_summary": f"镜头{idx}",
            "vo_text": "",
            "confidence": 0.9,
        })
    return V1AnalysisResult.model_validate({
        "schema_version": "1.2.0",
        "fps": fps,
        "frame_count": frame_count,
        "duration_sec": frame_count / fps,
        "frameworks": [{
            "id": "F1",
            "fw_class": "FW_NARRATION",
            "fw_subform": "FAST_PITCH",
            "title": "测试框架",
            "start_frame": 0,
            "end_frame": frame_count,
            "start_sec": 0.0,
            "end_sec": frame_count / fps,
            "groups": [{
                "id": "G1.1",
                "sg_function": "SG_DEMO",
                "subject_zone": "ZONE_FACE",
                "canonical_intent": "动作演示",
                "replace_policy": "FREE",
                "title": "演示组",
                "start_frame": 0,
                "end_frame": frame_count,
                "start_sec": 0.0,
                "end_sec": frame_count / fps,
                "shot_indices": list(range(1, len(shots) + 1)),
            }],
        }],
        "shots": shot_objs,
        "hygiene": hygiene,
    })


def test_is_pure_black_anti_false_positive_and_bottom_crop():
    w, h = 180, 320
    # 1. Pure black frame -> True
    pure_black = np.zeros((h, w, 3), dtype=np.uint8)
    assert frame_hygiene.is_pure_black_frame(pure_black) is True

    # 2. Pure black with bright white compliance disclaimer in bottom 10% -> STILL True
    with_disclaimer = np.zeros((h, w, 3), dtype=np.uint8)
    cv2.putText(with_disclaimer, "FILING NO 123456", (8, h - 10), cv2.FONT_HERSHEY_SIMPLEX, 0.55, (255, 255, 255), 2)
    assert frame_hygiene.is_pure_black_frame(with_disclaimer) is True

    # 3. Black background with bright white title card text in center -> False
    title_card = np.zeros((h, w, 3), dtype=np.uint8)
    cv2.putText(title_card, "TITLE", (35, h // 2), cv2.FONT_HERSHEY_SIMPLEX, 1.3, (255, 255, 255), 4)
    assert frame_hygiene.is_pure_black_frame(title_card) is False

    # 4. Dark night scene (mean ~22, textured) -> False
    rng = np.random.default_rng(7)
    dark_scene = np.clip(rng.normal(24, 12, size=(h, w, 3)), 0, 255).astype(np.uint8)
    assert frame_hygiene.is_pure_black_frame(dark_scene) is False


def test_l1_fast_opening_cover_and_dedupe_exemption(tmp_path: Path):
    # 3 identical static cover frames (bright crimson) -> hard cut to live moving green/blue scene
    cover = _colored_frame(120, 200, (30, 30, 210), stripe_x=40)
    frames = [cover.copy() for _ in range(3)]
    for i in range(47):
        frames.append(_colored_frame(120, 200, (40, 180, 60), stripe_x=i * 5))
    video = _write_mp4(tmp_path / "l1_cover.mp4", frames, fps=25)

    res = frame_hygiene.detect_opening_cover(video, None, fps=25.0)
    assert res["fast_cover_end_frame"] == 3
    assert res["vlm_candidate_frame"] is None

    # _dedupe_cuts MUST preserve protected frame 3 even though min_gap=4
    kept = pipeline._dedupe_cuts([3, 5, 25], frame_count=50, min_gap=4, protected_early_cuts={3})
    assert 3 in kept
    assert 5 not in kept
    assert 25 in kept


def test_l2_opening_cover_candidate_and_dynamic_opening_safe(tmp_path: Path):
    # 25 static frames (1.0s @ 25fps) -> hard cut to different scene
    cover = _colored_frame(120, 200, (200, 160, 30), stripe_x=20)
    static_frames = [cover.copy() for _ in range(25)]
    for i in range(45):
        static_frames.append(_colored_frame(120, 200, (50, 60, 220), stripe_x=i * 6))
    static_vid = _write_mp4(tmp_path / "l2_static.mp4", static_frames, fps=25)

    probe_static = frame_hygiene.detect_opening_cover(static_vid, None, fps=25.0)
    assert probe_static["fast_cover_end_frame"] == 0
    assert probe_static["vlm_candidate_frame"] == 25

    # Dynamic live-action opening (strong frame-to-frame motion) -> NO candidate
    dyn_frames = []
    for i in range(25):
        c = (int((i * 19) % 255), int((i * 37) % 255), int((i * 11) % 255))
        dyn_frames.append(_colored_frame(120, 200, c, stripe_x=i * 15))
    for i in range(45):
        dyn_frames.append(_colored_frame(120, 200, (30, 180, 90), stripe_x=i * 5))
    dyn_vid = _write_mp4(tmp_path / "l2_dynamic.mp4", dyn_frames, fps=25)

    probe_dyn = frame_hygiene.detect_opening_cover(dyn_vid, None, fps=25.0)
    assert probe_dyn["fast_cover_end_frame"] == 0
    assert probe_dyn["vlm_candidate_frame"] is None


def test_edge_black_scan_ignores_mid_shot_black(tmp_path: Path):
    black = np.zeros((160, 90, 3), dtype=np.uint8)
    green = _colored_frame(90, 160, (40, 180, 60))
    blue = _colored_frame(90, 160, (200, 90, 40))

    # Shot 1 [0, 30): 3 black head + 10 green + 3 mid-shot black + 11 green + 3 black tail
    # Shot 2 [30, 45): 15 full-shot black
    # Shot 3 [45, 70): 25 clean blue
    frames = (
        [black] * 3 + [green] * 10 + [black] * 3 + [green] * 11 + [black] * 3
        + [black] * 15
        + [blue] * 25
    )
    video = _write_mp4(tmp_path / "edge_black.mp4", frames, fps=25)
    spans = frame_hygiene.detect_edge_black_spans(video, cuts=[30, 45], frame_count=len(frames))

    assert spans == [
        {"start_frame": 0, "end_frame": 3, "kind": "head_black"},
        {"start_frame": 27, "end_frame": 45, "kind": "full_shot_black"},
    ]
    # Mid-shot black frames [13, 16) MUST NOT be flagged
    assert all(not (s["start_frame"] <= 14 < s["end_frame"]) for s in spans)


def test_material_clean_and_catalog_shrink_and_drop(tmp_path: Path, monkeypatch: pytest.MonkeyPatch):
    monkeypatch.setattr(settings, "CLIP_MEDIA_ROOT", str(tmp_path))
    db_file = tmp_path / "hyg.db"
    engine = create_engine(f"sqlite:///{db_file.as_posix()}", connect_args={"check_same_thread": False}, future=True)
    Base.metadata.create_all(bind=engine)
    Session = sessionmaker(bind=engine, autoflush=False, autocommit=False)
    db = Session()
    try:
        seed_database(db)
        brand = db.scalar(select(Brand).where(Brand.code == "CENSTO"))
        assert brand is not None
        spu = BrandSpu(brand_id=brand.id, name="眉笔", sort_order=1, is_active=True)
        db.add(spu)
        db.flush()
        role = db.scalar(select(Role).where(Role.code == "operation_specialist"))
        user = User(username="hyg_u", display_name="测试", password_hash="x", is_active=True, is_deleted=False)
        user.roles.append(role)
        user.brands.append(brand)
        db.add(user)
        db.flush()

        # Shots:
        #   S1 [0, 3)   -> pure opening cover (dropped!)
        #   S2 [3, 28)  -> head_black [3, 6) -> shrunk to [6, 28)
        #   S3 [28, 40) -> full_shot_black [28, 40) (dropped!)
        #   S4 [40, 45) -> tail_black [43, 45) -> remaining 3 frames (< 4) (dropped!)
        #   S5 [45, 70) -> clean -> [45, 70)
        hygiene = frame_hygiene.build_hygiene_meta(
            opening_cover_end_frame=3,
            opening_cover_method="fast_visual",
            black_spans=[
                {"start_frame": 3, "end_frame": 6, "kind": "head_black", "has_audio": False, "rms_db": -90.0, "duration_ms": 120, "action": "cut"},
                {"start_frame": 28, "end_frame": 40, "kind": "full_shot_black", "has_audio": False, "rms_db": -90.0, "duration_ms": 480, "action": "cut"},
                {"start_frame": 43, "end_frame": 45, "kind": "tail_black", "has_audio": False, "rms_db": -90.0, "duration_ms": 80, "action": "cut"},
            ],
        )
        v1_res = _make_sample_v1_result(70, [(0, 3), (3, 28), (28, 40), (40, 45), (45, 70)], hygiene=hygiene)

        # clean_v1 collects ONLY [6, 28) and [45, 70)
        assert clean_v1.collect_replaceable_ranges(v1_res) == [(6, 28), (45, 70)]

        # catalog_v1 drops cover/full-black/<4f shots and shrinks group/framework bounds
        src_key = f"Originals/{brand.id}/{spu.id}/mat.video"
        (tmp_path / src_key).parent.mkdir(parents=True, exist_ok=True)
        (tmp_path / src_key).write_bytes(b"fake")
        src = ClipSource(
            destination="material",
            platform_code="kuaishou",
            brand_id=brand.id,
            spu_id=spu.id,
            original_name="mat.mp4",
            content_sha256=hashlib.sha256(b"mat").hexdigest(),
            storage_key=src_key,
            size_bytes=4,
            stream_info={"frame_count": 70, "has_audio": False, "fps": 25.0},
            created_by=user.id,
            version=1,
        )
        db.add(src)
        db.flush()
        rev = ClipRevision(source_id=src.id, version=1, kind="confirmed", cuts=[3, 28, 40, 45], created_by=user.id)
        db.add(rev)
        db.flush()
        db.add(ClipFrameworkRevision(
            source_id=src.id, user_id=user.id, version=1, revision_id=rev.id,
            kind="confirmed", payload=v1_res.model_dump(),
        ))
        db.commit()

        count = catalog_v1.sync_source_assets(db, src, rev, v1_res, clean_segments=[])
        assert count > 0
        shots = list(
            db.scalars(
                select(ClipAsset).where(
                    ClipAsset.source_id == src.id,
                    ClipAsset.kind == "shot",
                    ClipAsset.active.is_(True),
                ).order_by(ClipAsset.start_frame)
            )
        )
        assert [(s.start_frame, s.end_frame, s.first_shot) for s in shots] == [
            (6, 28, 1),
            (45, 70, 2),
        ]
        fw = db.scalar(
            select(ClipAsset).where(
                ClipAsset.source_id == src.id,
                ClipAsset.kind == "framework",
                ClipAsset.active.is_(True),
            )
        )
        assert fw is not None and (fw.start_frame, fw.end_frame) == (6, 70)
    finally:
        db.close()
        engine.dispose()


def test_original_render_voice_video_split_cut_and_cover(tmp_path: Path, monkeypatch: pytest.MonkeyPatch):
    monkeypatch.setattr(settings, "CLIP_MEDIA_ROOT", str(tmp_path))

    # Build a 100-frame (4.00s @ 25fps) source:
    #   [0, 35)  green + 440Hz tone
    #   [35, 50) pure black + SILENCE (15 frames = 600ms -> action="cut")
    #   [50, 53) pure black + 440Hz tone (3 frames = 120ms -> action="cover")
    #   [53, 100) blue + 440Hz tone
    black = np.zeros((128, 72, 3), dtype=np.uint8)
    green = _colored_frame(72, 128, (40, 190, 70))
    blue = _colored_frame(72, 128, (210, 90, 40))
    frames = [green] * 35 + [black] * 15 + [black] * 3 + [blue] * 47
    src_key = "Originals/1/1/hyg_orig.video"
    src_abs = tmp_path / src_key
    src_abs.parent.mkdir(parents=True, exist_ok=True)
    _write_mp4(
        src_abs,
        frames,
        fps=25,
        audio_segments=[(35, 440.0), (15, None), (3, 440.0), (47, 440.0)],
    )
    info = clip_engine._index(src_abs)
    work_key = "FrameIndexes/1/wk1"
    work_abs = tmp_path / work_key
    work_abs.mkdir(parents=True, exist_ok=True)
    (work_abs / "index.json").write_text(json.dumps(info), encoding="utf-8")

    # Classify using real FFmpeg audio RMS probe
    raw_spans = [
        {"start_frame": 35, "end_frame": 50, "kind": "tail_black"},
        {"start_frame": 50, "end_frame": 53, "kind": "head_black"},
    ]
    classified = frame_hygiene.classify_black_spans_audio(src_abs, info, raw_spans)
    assert classified[0]["action"] == "cut" and classified[0]["has_audio"] is False
    assert classified[1]["action"] == "cover" and classified[1]["has_audio"] is True

    src = ClipSource(
        id=1,
        destination="benchmark",
        platform_code="kuaishou",
        brand_id=1,
        spu_id=1,
        original_name="hyg_orig.mp4",
        content_sha256="x",
        storage_key=src_key,
        work_key=work_key,
        size_bytes=src_abs.stat().st_size,
        stream_info={k: info[k] for k in ("width", "height", "fps", "duration_ms", "frame_count", "has_audio")},
        created_by=1,
        version=1,
    )
    plan = RemixPlan(
        source_id=1,
        original_name="hyg_orig.mp4",
        version=1,
        has_audio=True,
        trial=False,
        positions=[
            Position(first_shot=1, last_shot=1, start_frame=0, end_frame=50, start_ms=0.0, end_ms=2000.0, name="s1", speech="", requires=[], reason="保留", replacement=None),
            Position(first_shot=2, last_shot=2, start_frame=50, end_frame=100, start_ms=2000.0, end_ms=4000.0, name="s2", speech="", requires=[], reason="保留", replacement=None),
        ],
        replaced=0,
        status="unchanged",
        token="0" * 64,
    )
    out_dir = tmp_path / "out"
    out_dir.mkdir(parents=True, exist_ok=True)
    full, proxy = out_dir / "movie.mp4", out_dir / "preview.mp4"
    count = clip_remix_media.render(
        src, plan, [], full, proxy, lambda _p: None, main=None, inputs=None, result={}, black_spans=classified,
    )
    # 100 original frames - 15 cut silent black frames = 85 frames (3.40s); 3 audible cover frames stay!
    assert count == 85
    out_info = clip_engine._index(full)
    assert abs(out_info["duration_ms"] - 3400) <= 60

    # Verify ZERO pure black frames remain anywhere in rendered output
    cap = cv2.VideoCapture(str(full))
    try:
        black_count = 0
        read_n = 0
        while True:
            ok, img = cap.read()
            if not ok:
                break
            read_n += 1
            if frame_hygiene.is_pure_black_frame(img):
                black_count += 1
        assert read_n == 85
        assert black_count == 0
    finally:
        cap.release()
