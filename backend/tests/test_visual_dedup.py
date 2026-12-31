"""Tests for 0-token visual fingerprinting, ±15% duration dedup, and remix anti-repetition."""
from __future__ import annotations

from pathlib import Path
from types import SimpleNamespace

import cv2
import numpy as np

from app.models import ClipAsset
from app.schemas.clip_remix import Position, Replacement
from app.services import clip_candidates as match
from app.services.clip_combinations import Pick, Space
from app.services.v1_engine import visual_dedup


def _make_scene_frame(seed: int, t: float, *, mirror: bool = False, subtitle: bool = False, bright_shift: int = 0) -> np.ndarray:
    """Create a rich asymmetric synthetic 180x320 vertical video frame."""
    rng = np.random.default_rng(seed)
    h, w = 320, 180
    img = np.zeros((h, w, 3), dtype=np.uint8)
    # Textured background gradient
    base_color = rng.integers(30, 180, size=(3,), dtype=np.int32)
    yy, xx = np.mgrid[0:h, 0:w]
    img[:, :, 0] = np.clip(base_color[0] + (xx * 70 // w) - (yy * 30 // h), 0, 255)
    img[:, :, 1] = np.clip(base_color[1] + (yy * 60 // h), 0, 255)
    img[:, :, 2] = np.clip(base_color[2] + ((w - xx) * 55 // w), 0, 255)
    # Asymmetric geometric objects moving smoothly across time
    for k in range(7):
        cx = int(rng.integers(25, w - 25) + np.sin(t * (0.9 + k * 0.15) + k) * 14)
        cy = int(rng.integers(50, h - 90) + np.cos(t * (0.8 + k * 0.12) + k) * 10)
        rw = int(rng.integers(14, 34))
        rh = int(rng.integers(14, 34))
        color = tuple(int(c) for c in rng.integers(0, 255, size=3))
        if k % 2 == 0:
            cv2.rectangle(img, (cx - rw, cy - rh), (cx + rw, cy + rh), color, -1)
        else:
            cv2.circle(img, (cx, cy), min(rw, rh), color, -1)
    if mirror:
        img = cv2.flip(img, 1)
    if bright_shift:
        img = np.clip(img.astype(np.int16) + bright_shift, 0, 255).astype(np.uint8)
    if subtitle:
        # Burn heavy subtitle box in the bottom zone (y: 74%..92%) + top corner watermark
        cv2.rectangle(img, (8, int(h * 0.74)), (w - 8, int(h * 0.90)), (255, 255, 255), -1)
        cv2.putText(img, "SUBTITLE", (20, int(h * 0.84)), cv2.FONT_HERSHEY_SIMPLEX, 0.7, (0, 0, 0), 2)
        cv2.rectangle(img, (8, 8), (80, 32), (255, 0, 0), -1)
    return img


def _write_shot_video(path: Path, frames: list[np.ndarray], fps: float = 10.0) -> None:
    h, w = frames[0].shape[:2]
    fourcc = cv2.VideoWriter_fourcc(*"mp4v")
    writer = cv2.VideoWriter(str(path), fourcc, fps, (w, h))
    try:
        for fr in frames:
            writer.write(fr)
    finally:
        writer.release()


def test_visual_match_subclip_subtitle_mirror_and_negative(tmp_path: Path):
    fps = 10.0
    # Mother shot: 5.0s (50 frames)
    full_frames = [_make_scene_frame(101, i / fps) for i in range(50)]
    full_path = tmp_path / "full.mp4"
    _write_shot_video(full_path, full_frames, fps=fps)

    # Sub-clip: middle 2.4s (frames 12..36) with burned subtitles + slight brightness shift
    sub_frames = [_make_scene_frame(101, i / fps, subtitle=True, bright_shift=10) for i in range(12, 36)]
    sub_path = tmp_path / "sub.mp4"
    _write_shot_video(sub_path, sub_frames, fps=fps)

    # Mirrored sub-clip: frames 5..30 flipped horizontally + subtitles
    mir_frames = [_make_scene_frame(101, i / fps, mirror=True, subtitle=True) for i in range(5, 30)]
    mir_path = tmp_path / "mir.mp4"
    _write_shot_video(mir_path, mir_frames, fps=fps)

    # Unrelated scene
    other_frames = [_make_scene_frame(999, i / fps) for i in range(30)]
    other_path = tmp_path / "other.mp4"
    _write_shot_video(other_path, other_frames, fps=fps)

    # Blank black frames
    blank_frames = [np.zeros((320, 180, 3), dtype=np.uint8) for _ in range(30)]
    blank_path = tmp_path / "blank.mp4"
    _write_shot_video(blank_path, blank_frames, fps=fps)

    fp_full = visual_dedup.extract_source_visual_fp(full_path, tmp_path / "w_full", [], 50, fps)
    fp_sub = visual_dedup.extract_source_visual_fp(sub_path, tmp_path / "w_sub", [], 24, fps)
    fp_mir = visual_dedup.extract_source_visual_fp(mir_path, tmp_path / "w_mir", [], 25, fps)
    fp_other = visual_dedup.extract_source_visual_fp(other_path, tmp_path / "w_other", [], 30, fps)
    fp_blank = visual_dedup.extract_source_visual_fp(blank_path, tmp_path / "w_blank", [], 30, fps)

    assert visual_dedup.shots_visual_match(fp_full["shots"][0], fp_sub["shots"][0]) is not None
    mir_res = visual_dedup.shots_visual_match(fp_full["shots"][0], fp_mir["shots"][0])
    assert mir_res is not None and mir_res["mirrored"] is True
    assert visual_dedup.shots_visual_match(fp_full["shots"][0], fp_other["shots"][0]) is None
    assert len(fp_blank["shots"][0]["frames"]) == 0
    assert visual_dedup.shots_visual_match(fp_blank["shots"][0], fp_blank["shots"][0]) is None


def test_dedup_bucket_keeps_clean_and_distinct_durations():
    # Near-duplicate durations (2400ms vs 2550ms -> 5.9% diff <= 15%): keep clean winner
    a_raw = SimpleNamespace(id=1, duration_ms=2550, profile={"clean_edition": False})
    b_clean = SimpleNamespace(id=2, duration_ms=2400, profile={"clean_edition": True})
    # Distinct duration (5000ms -> 52% diff > 15%): keep active alongside b_clean
    c_long = SimpleNamespace(id=3, duration_ms=5000, profile={"clean_edition": True})

    losers = visual_dedup._dedup_bucket([a_raw, b_clean, c_long])
    assert len(losers) == 1
    assert losers[0][0].id == 1
    assert losers[0][1].id == 2


def test_pool_blocks_fake_self_replacement_by_visual_group():
    target = ClipAsset(
        id=10, source_id=1, spu_id=1, kind="shot", active=True, original=True,
        start_frame=0, end_frame=60, duration_ms=2000,
        profile={
            "v1": True, "sg_function": "SG_DEMO", "subject_zone": "ZONE_FACE",
            "canonical_intent": "上脸涂抹", "slot_key": "SG_DEMO|ZONE_FACE|上脸涂抹",
            "replace_policy": "FREE", "visual_group_id": "vg_same",
            "copies": [{"token": "vg_same", "start": 0, "end": 60, "offset": 0}],
        },
    )
    same_cand = ClipAsset(
        id=20, source_id=2, spu_id=1, kind="shot", active=True, original=False,
        start_frame=10, end_frame=90, duration_ms=2600,
        profile={
            "v1": True, "clean_edition": True, "sg_function": "SG_DEMO", "subject_zone": "ZONE_FACE",
            "canonical_intent": "上脸涂抹", "slot_key": "SG_DEMO|ZONE_FACE|上脸涂抹",
            "replace_policy": "FREE", "visual_group_id": "vg_same",
            "copies": [{"token": "vg_same", "start": 10, "end": 90, "offset": 0}],
        },
    )
    diff_cand = ClipAsset(
        id=30, source_id=3, spu_id=1, kind="shot", active=True, original=False,
        start_frame=0, end_frame=65, duration_ms=2150,
        profile={
            "v1": True, "clean_edition": True, "sg_function": "SG_DEMO", "subject_zone": "ZONE_FACE",
            "canonical_intent": "上脸涂抹", "slot_key": "SG_DEMO|ZONE_FACE|上脸涂抹",
            "replace_policy": "FREE", "visual_group_id": "vg_other",
            "copies": [{"token": "vg_other", "start": 0, "end": 65, "offset": 0}],
        },
    )
    pool = match.Pool([same_cand, diff_cand])
    res = pool.find(match.View(target), keep=False, duration=1)
    assert [v.asset.id for v in res.choices] == [30]


def _make_pick(start_frame: int, end_frame: int, *, asset_id: int | None, vg: str | None, source_id: int = 2) -> Pick:
    repl = None
    if asset_id is not None:
        repl = Replacement(
            asset_id=asset_id, source_id=source_id, version=1,
            original_name="donor.mp4", name="cand", original=False,
            segment=None, first_shot=1, last_shot=1,
            start_frame=0, end_frame=30, duration_ms=1000.0, speed=1.0,
            speech="",
        )
    row = Position(
        start_frame=start_frame, end_frame=end_frame, start_ms=start_frame * 33.0,
        end_ms=end_frame * 33.0, first_shot=1, last_shot=1,
        name="orig", speech="", requires=[], reason="ok", replacement=repl,
    )
    origins = frozenset({f"copy/{vg}"}) if vg else frozenset()
    visual = f"v_{asset_id}" if asset_id is not None else ""
    return Pick(row, visual, origins, 0 if repl else 100, visual_key=vg)


def test_space_enforces_limit_1_per_copy_visual_group_and_batch_diversity():
    # Two slots can both pick vg_shared (from two different sources/durations)
    g0 = [
        _make_pick(0, 30, asset_id=101, vg="vg_shared", source_id=2),
        _make_pick(0, 30, asset_id=None, vg="vg_orig_a", source_id=1),
    ]
    g1 = [
        _make_pick(30, 60, asset_id=102, vg="vg_shared", source_id=3),
        _make_pick(30, 60, asset_id=None, vg="vg_orig_b", source_id=1),
    ]
    # Retained original slot has vg_retained — candidate with vg_retained must be blocked
    g2 = [
        _make_pick(60, 90, asset_id=103, vg="vg_retained", source_id=4),
        _make_pick(60, 90, asset_id=None, vg="vg_orig_c", source_id=1),
    ]
    g3 = [
        _make_pick(90, 120, asset_id=None, vg="vg_retained", source_id=1),
    ]

    space = Space([g0, g1, g2, g3], history=[])
    assert space.capacity
    for lvl in space.capacity:
        for timeline in space.generate(lvl):
            used_vgs = [p.visual_key for p in timeline if p.row.replacement and p.visual_key]
            assert len(used_vgs) == len(set(used_vgs))
            assert "vg_retained" not in used_vgs
            assert used_vgs.count("vg_shared") <= 1

    # Batch diversity groups by ("vg", visual_key)
    p1 = _make_pick(0, 30, asset_id=201, vg="vg_same", source_id=2)
    p2 = _make_pick(0, 30, asset_id=202, vg="vg_same", source_id=3)
    assert p1.footage == ("vg", "vg_same")
    assert p1.footage == p2.footage
