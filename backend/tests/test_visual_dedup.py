"""Tests for 0-token visual fingerprinting, ±15% duration dedup, and remix anti-repetition."""
from __future__ import annotations

from pathlib import Path
from types import SimpleNamespace

import cv2
import numpy as np

from app.models import ClipAsset
from app.schemas.clip_remix import Position, Replacement
from app.services import clip_candidates as match
from app.services import clip_whole
from app.services.clip_combinations import Pick, Space, durations, overlap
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


def _make_fw_asset(
    asset_id: int,
    source_id: int,
    shot_vgs: list[str],
    duration_ms: int,
    vo_text: str,
    *,
    fw_class: str = "FW_NARRATION",
) -> ClipAsset:
    return ClipAsset(
        id=asset_id,
        source_id=source_id,
        revision_id=1,
        spu_id=1,
        kind="framework",
        start_frame=0,
        end_frame=max(1, duration_ms // 33),
        first_shot=1,
        last_shot=len(shot_vgs),
        duration_ms=duration_ms,
        name="fw",
        display_name="fw",
        category="N段式口播",
        subtype="",
        active=True,
        original=True,
        profile={
            "v1": True,
            "fw_class": fw_class,
            "visual_group_id": "vgf_test",
            "shot_vg_sequence": list(shot_vgs),
            "vo_text": vo_text,
            "copies": [
                {"token": vg, "start": i * 100, "end": (i + 1) * 100, "offset": 0}
                for i, vg in enumerate(shot_vgs)
            ],
        },
    )


def test_framework_swap_one_short_hook_shot_is_not_folded():
    vo = "姐妹们你们化妆不遮黑眼圈真的很显老今天教你们用三资堂双头遮瑕液轻轻点涂拍开就好"
    fw_a = _make_fw_asset(1, 10, ["vg_hook_a", "vg_s1", "vg_s2", "vg_s3"], 40000, vo)
    fw_b = _make_fw_asset(2, 11, ["vg_hook_b", "vg_s1", "vg_s2", "vg_s3"], 40000, vo)
    assert visual_dedup.is_pure_framework_copy(fw_a, fw_b) is False
    assert visual_dedup._dedup_framework_bucket([fw_a, fw_b]) == []


def test_framework_changed_vo_text_is_not_folded():
    seq = ["vg_s1", "vg_s2", "vg_s3", "vg_s4"]
    fw_a = _make_fw_asset(1, 10, seq, 30000, "姐妹们这个遮瑕液遮黑眼圈太绝了早上涂完晚上不卡粉真的值得入手")
    fw_b = _make_fw_asset(2, 11, seq, 30000, "熬夜党必看这个三文鱼色泪沟遮瑕直接隐形性价比高到离谱快去试")
    assert visual_dedup.is_pure_framework_copy(fw_a, fw_b) is False
    assert visual_dedup._dedup_framework_bucket([fw_a, fw_b]) == []


def test_framework_pure_copy_is_folded_and_still_blocks_original_reverse_match():
    seq = ["vg_s1", "vg_s2", "vg_s3"]
    vo_a = "姐妹们你们看这个遮瑕液点涂在黑眼圈位置轻轻拍开就能遮得很干净"
    vo_b = "姐妹们你们看这个遮瑕液点涂在黑眼圈位置，轻轻拍开就能遮得很干净！"
    fw_a = _make_fw_asset(10, 1, seq, 30000, vo_a)
    fw_b = _make_fw_asset(11, 2, seq, 30600, vo_b)  # +2% duration, punctuation-only diff
    assert visual_dedup.is_pure_framework_copy(fw_a, fw_b) is True
    losers = visual_dedup._dedup_framework_bucket([fw_a, fw_b])
    assert len(losers) == 1
    loser, winner = losers[0]
    assert (loser.id, winner.id) == (10, 11)  # longer copy kept

    # Reverse match: original uses the folded copy's underlying shots -> canonical winner MUST be blocked (100% >= 50%)
    main_movie = SimpleNamespace(source=SimpleNamespace(id=1), times=[i * 100.0 for i in range(400)])
    winner_movie = SimpleNamespace(source=SimpleNamespace(id=2), times=[i * 100.0 for i in range(400)])
    proxy = SimpleNamespace(
        start=0, end=300,
        profile={
            "copies": [
                {"token": "vg_s1", "start": 0, "end": 100, "offset": 0},
                {"token": "vg_s2", "start": 100, "end": 200, "offset": 0},
                {"token": "vg_s3", "start": 200, "end": 300, "offset": 0},
            ]
        },
    )
    orig_copies = {"vg_s1": [(0, 100)], "vg_s2": [(100, 200)], "vg_s3": [(200, 300)]}
    ratio, _ms, _sd = clip_whole.framework_overlap_stats(proxy, winner_movie, main_movie, orig_copies)
    assert ratio >= clip_whole.WHOLE_OVERLAP_REJECT_RATIO
    assert ratio == 1.0


def _build_fake_studio_for_whole(main_movie, donor_candidates, orig_copies, entry):
    kept_row = Position(
        start_frame=entry.start, end_frame=entry.end,
        start_ms=main_movie.times[entry.start], end_ms=main_movie.times[entry.end],
        first_shot=entry.first, last_shot=entry.last,
        name="orig_fw", speech="", requires=[], reason="保留", replacement=None,
    )
    studio = SimpleNamespace(
        main=main_movie,
        scale=1000,
        nodes={f"{entry.start}-{entry.end}": entry},
        protected=(),
        locks={},
        copies=orig_copies,
        footage=SimpleNamespace(aliases={}),
        groups=[[Pick(kept_row, "", frozenset(), 0, whole=False)]],
        inputs=SimpleNamespace(
            assets={c.asset.id: c.asset for c in donor_candidates},
            resolve=lambda _v: [{"key": "dummy", "stamp": "1"}],
        ),
    )
    return studio


def test_whole_framework_overlap_50pct_rejects_across_entire_original(monkeypatch):
    # Original video has seg1 (0..100) + seg2 (100..300)
    # Candidate shares 10% with seg1 (vg_a) and 45% with seg2 (vg_b) -> total 55% >= 50% MUST be rejected
    entry = SimpleNamespace(kind="kol", first=1, last=1, start=0, end=100, data={"name": "达人推荐"})
    main_movie = SimpleNamespace(
        source=SimpleNamespace(id=1, stream_info={"width": 1080, "height": 1920, "has_audio": True}),
        times=[i * 100.0 for i in range(400)],
        ranges=[],
    )
    cand_movie = SimpleNamespace(
        source=SimpleNamespace(id=2, stream_info={"width": 1080, "height": 1920, "has_audio": True}),
        revision=SimpleNamespace(cuts=[20, 110]),
        times=[i * 100.0 for i in range(300)],
    )
    cand_asset = ClipAsset(
        id=501, source_id=2, revision_id=1, spu_id=1, kind="framework",
        start_frame=0, end_frame=200, first_shot=1, last_shot=3, duration_ms=20000,
        name="cand", display_name="cand", category="达人推荐", subtype="",
        active=True, original=True, usage_count=0,
        profile={
            "v1": True, "fw_class": "FW_RECOMMEND", "reusability": "STANDALONE",
            "visual_group_id": "vgf_55pct",
            "copies": [
                {"token": "vg_a", "start": 0, "end": 20, "offset": 0},    # 10% matches orig seg1
                {"token": "vg_b", "start": 20, "end": 110, "offset": 0},  # 45% matches orig seg2
                {"token": "vg_fresh", "start": 110, "end": 200, "offset": 0},
            ],
        },
    )
    cand = clip_whole.Segment(movie=cand_movie, span=(0, 200), kind="kol", asset=cand_asset)
    orig_copies = {"vg_a": [(0, 100)], "vg_b": [(100, 300)]}
    studio = _build_fake_studio_for_whole(main_movie, [cand], orig_copies, entry)

    def _fake_position(_inputs, _target, v, reason):
        repl = Replacement(
            asset_id=v.asset.id, source_id=v.asset.source_id, version=1,
            original_name="d.mp4", name="cand", original=True,
            segment=None, first_shot=1, last_shot=3,
            start_frame=v.start, end_frame=v.end, duration_ms=20000.0, speed=1.0,
            speech="", whole="kol",
        )
        return Position(
            start_frame=entry.start, end_frame=entry.end, start_ms=0.0, end_ms=10000.0,
            first_shot=1, last_shot=1, name="orig", speech="", requires=[], reason=reason, replacement=repl,
        )

    monkeypatch.setattr(clip_whole, "collect", lambda *_a, **_k: ({0: clip_whole.Segment(main_movie, (0, 100), "kol")}, [cand]))
    monkeypatch.setattr(clip_whole, "compatible", lambda *_a, **_k: True)
    monkeypatch.setattr(clip_whole.remix, "position", _fake_position)
    monkeypatch.setattr(clip_whole.remix, "_target", lambda *_a, **_k: None)

    clip_whole.integrate(studio)
    # Candidate MUST be rejected; only original kept pick remains
    assert len(studio.groups[0]) == 1
    assert studio.groups[0][0].row.replacement is None


def test_whole_framework_under_50pct_allows_any_duration_counts_true_repeat_and_ranks_behind_fresh(monkeypatch):
    # Original segment is 15s (150 frames @ 100ms/frame).
    # Cand A is 40s (400 frames) with 20% overlap (8s / 40s) -> ALLOWED (no duration limit!)
    # Cand B is 25s (250 frames) with 0% overlap -> ALLOWED and ranked strictly ahead of Cand A
    entry = SimpleNamespace(kind="kol", first=1, last=1, start=0, end=150, data={"name": "达人推荐"})
    main_movie = SimpleNamespace(
        source=SimpleNamespace(id=1, stream_info={"width": 1080, "height": 1920, "has_audio": True}),
        times=[i * 100.0 for i in range(300)],
        ranges=[],
    )
    movie_a = SimpleNamespace(source=SimpleNamespace(id=2), revision=SimpleNamespace(cuts=[80]), times=[i * 100.0 for i in range(450)])
    movie_b = SimpleNamespace(source=SimpleNamespace(id=3), revision=SimpleNamespace(cuts=[]), times=[i * 100.0 for i in range(300)])
    asset_a = ClipAsset(
        id=601, source_id=2, revision_id=1, spu_id=1, kind="framework",
        start_frame=0, end_frame=400, first_shot=1, last_shot=2, duration_ms=40000,
        name="cand_a", display_name="cand_a", category="达人推荐", subtype="",
        active=True, original=True, usage_count=0,
        profile={
            "v1": True, "fw_class": "FW_RECOMMEND", "reusability": "STANDALONE",
            "visual_group_id": "vgf_a",
            "copies": [
                {"token": "vg_shared", "start": 0, "end": 80, "offset": 0},   # 8s / 40s = 20%
                {"token": "vg_new_a", "start": 80, "end": 400, "offset": 0},
            ],
        },
    )
    asset_b = ClipAsset(
        id=602, source_id=3, revision_id=1, spu_id=1, kind="framework",
        start_frame=0, end_frame=250, first_shot=1, last_shot=1, duration_ms=25000,
        name="cand_b", display_name="cand_b", category="达人推荐", subtype="",
        active=True, original=True, usage_count=5,
        profile={
            "v1": True, "fw_class": "FW_RECOMMEND", "reusability": "STANDALONE",
            "visual_group_id": "vgf_b",
            "copies": [
                {"token": "vg_new_b", "start": 0, "end": 250, "offset": 0},
            ],
        },
    )
    cand_a = clip_whole.Segment(movie=movie_a, span=(0, 400), kind="kol", asset=asset_a)
    cand_b = clip_whole.Segment(movie=movie_b, span=(0, 250), kind="kol", asset=asset_b)
    orig_copies = {"vg_shared": [(0, 150)]}
    studio = _build_fake_studio_for_whole(main_movie, [cand_a, cand_b], orig_copies, entry)

    def _fake_position(_inputs, _target, v, reason):
        dur = float(v.asset.duration_ms)
        repl = Replacement(
            asset_id=v.asset.id, source_id=v.asset.source_id, version=1,
            original_name="d.mp4", name=v.asset.name, original=True,
            segment=None, first_shot=1, last_shot=1,
            start_frame=v.start, end_frame=v.end, duration_ms=dur, speed=1.0,
            speech="", whole="kol",
        )
        return Position(
            start_frame=entry.start, end_frame=entry.end, start_ms=0.0, end_ms=15000.0,
            first_shot=1, last_shot=1, name="orig", speech="", requires=[], reason=reason, replacement=repl,
        )

    monkeypatch.setattr(clip_whole, "collect", lambda *_a, **_k: ({0: clip_whole.Segment(main_movie, (0, 150), "kol")}, [cand_a, cand_b]))
    monkeypatch.setattr(clip_whole, "compatible", lambda *_a, **_k: True)
    monkeypatch.setattr(clip_whole.remix, "position", _fake_position)
    monkeypatch.setattr(clip_whole.remix, "_target", lambda *_a, **_k: None)

    clip_whole.integrate(studio)
    options = [p for p in studio.groups[0] if p.row.replacement is not None]
    assert [p.row.replacement.asset_id for p in options] == [602, 601]
    assert options[0].overlap_ratio == 0.0
    assert options[0].repeat == 0
    assert abs(options[1].overlap_ratio - 0.20) < 1e-6
    assert options[1].repeat == round(40000 * 0.20)


def test_batch_diversity_drills_down_to_framework_shot_durations():
    def _fw_pick(asset_id: int, vg_fw: str, shot_durs: tuple[tuple[object, int], ...]) -> Pick:
        repl = Replacement(
            asset_id=asset_id, source_id=asset_id, version=1,
            original_name=f"s{asset_id}.mp4", name=f"fw{asset_id}", original=True,
            segment=None, first_shot=1, last_shot=5,
            start_frame=0, end_frame=150, duration_ms=10000.0, speed=1.0,
            speech="", whole="kol",
        )
        row = Position(
            start_frame=0, end_frame=150, start_ms=0.0, end_ms=10000.0,
            first_shot=1, last_shot=5, name="orig", speech="", requires=[], reason="ok", replacement=repl,
        )
        return Pick(row, f"vis_{asset_id}", frozenset({f"whole/{asset_id}"}), 0, whole=True,
                    visual_key=vg_fw, shot_durations=shot_durs)

    p_a = _fw_pick(1, "vgf_a", ((("vg", "s1"), 2000), (("vg", "s2"), 2000), (("vg", "s3"), 2000), (("vg", "s4"), 2000), (("vg", "s5"), 2000)))
    p_a_prime = _fw_pick(2, "vgf_a_prime", ((("vg", "s1"), 2000), (("vg", "s2"), 2000), (("vg", "s3"), 2000), (("vg", "s4"), 2000), (("vg", "s6"), 2000)))
    p_b = _fw_pick(3, "vgf_b", ((("vg", "s7"), 2000), (("vg", "s8"), 2000), (("vg", "s9"), 2000), (("vg", "s10"), 2000), (("vg", "s11"), 2000)))

    assert abs(overlap(durations([p_a]), durations([p_a_prime])) - 0.80) < 1e-6
    assert overlap(durations([p_a]), durations([p_b])) == 0.0

    space = Space([[p_a, p_a_prime, p_b]], history=[])
    picked = list(space.batch([p_a], sorted(space.capacity), 2))
    assert len(picked) == 2
    assert picked[0][0].row.replacement.asset_id == 1
    assert picked[1][0].row.replacement.asset_id == 3  # picks fresh B over 80%-overlapping A'
