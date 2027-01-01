"""Unit tests for v1.2 smart tiered matching, whole-framework rules, and Stage B-2 chunking."""
from __future__ import annotations

from pathlib import Path
from types import SimpleNamespace

from app.models import ClipAsset
from app.services import clip_candidates as match
from app.services import clip_originals, clip_whole
from app.services.v1_engine import pipeline


def _v1_asset(
    *,
    asset_id: int,
    source_id: int,
    spu_id: int = 1,
    kind: str = "shot",
    sg: str = "SG_DEMO",
    zone: str = "ZONE_UNDER_EYE",
    intent: str = "点涂抹开展示",
    policy: str = "FREE",
    audio_mode: str = "VOICEOVER",
    duration_ms: int = 2500,
    clean: bool = True,
    tags: list[str] | None = None,
    vo_text: str = "",
    fw_class: str = "FW_NARRATION",
    persona: str = "",
    persona_role: str = "GENERIC",
    reusability: str = "STANDALONE",
    has_festival: bool = False,
    festival_tag: str = "",
) -> ClipAsset:
    return ClipAsset(
        id=asset_id,
        source_id=source_id,
        spu_id=spu_id,
        revision_id=1,
        kind=kind,
        active=True,
        original=not clean,
        start_frame=0,
        end_frame=75,
        first_shot=1,
        last_shot=1,
        duration_ms=duration_ms,
        slices=[[1, 0, 75]],
        name=intent,
        display_name=intent,
        name_key=f"k{asset_id}",
        category=sg,
        subtype=zone,
        person=persona or None,
        usage_count=0,
        profile={
            "v1": True,
            "fw_class": fw_class,
            "sg_function": sg,
            "subject_zone": zone,
            "canonical_intent": intent,
            "slot_key": f"{sg}|{zone}|{intent}",
            "replace_policy": policy,
            "audio_mode": audio_mode,
            "action_tags": tags or [intent],
            "vo_text": vo_text,
            "clean_edition": clean,
            "persona": persona,
            "persona_role": persona_role,
            "reusability": reusability,
            "has_festival_timing": has_festival,
            "festival_tag": festival_tag,
        },
    )


def test_vo_aware_face_vs_hand_back_swap():
    target = match.View(_v1_asset(
        asset_id=1, source_id=10, kind="group", sg="SG_DEMO", zone="ZONE_UNDER_EYE",
        intent="眼下点涂抹开展示", tags=["点涂", "抹开", "遮瑕"],
    ))
    hand_cand = _v1_asset(
        asset_id=2, source_id=20, kind="shot", sg="SG_DEMO", zone="ZONE_HAND_ARM",
        intent="手背点涂抹开展示", tags=["点涂", "抹开", "水润"],
    )
    eye_cand = _v1_asset(
        asset_id=3, source_id=21, kind="shot", sg="SG_DEMO", zone="ZONE_UNDER_EYE",
        intent="眼下点涂拍开展示", tags=["点涂", "拍开", "遮瑕"],
    )
    pool = match.Pool([hand_cand, eye_cand])

    # Specific body part in VO -> lock zone, forbid hand-back
    strict_res = pool.find(target, keep=False, vo_text="你看点涂在眼下黑眼圈这里轻轻拍开")
    assert [v.asset.id for v in strict_res.choices] == [3]

    # Generic VO -> allow cross-zone (face <-> hand-back) AND L2 group <-> L1 shot!
    relaxed_res = pool.find(target, keep=False, vo_text="质地非常水润丝滑，一抹就开还不卡粉")
    assert [v.asset.id for v in relaxed_res.choices] == [3, 2]


def test_viral_hook_cross_spu_pool_and_non_locked_recommend_insert():
    target = match.View(_v1_asset(
        asset_id=1, source_id=10, spu_id=1, sg="SG_HOOK", zone="ZONE_FACE",
        intent="颜值氛围", tags=["微笑", "氛围"],
    ))
    same_spu_hook = _v1_asset(
        asset_id=2, source_id=20, spu_id=1, sg="SG_HOOK", zone="ZONE_FACE",
        intent="猎奇反差", tags=["反差"],
    )
    other_spu_same_style = _v1_asset(
        asset_id=3, source_id=30, spu_id=9, sg="SG_HOOK", zone="ZONE_FACE",
        intent="颜值氛围", tags=["回眸", "自然光"],
    )
    other_spu_demo = _v1_asset(
        asset_id=4, source_id=31, spu_id=9, sg="SG_DEMO", zone="ZONE_FACE",
        intent="上脸涂抹", tags=["涂抹"],
    )
    rec_broll_free = _v1_asset(
        asset_id=5, source_id=40, spu_id=1, sg="SG_HOOK", zone="ZONE_FACE",
        intent="颜值氛围", policy="FREE", audio_mode="LIVE_SPEECH",
    )
    pool = match.Pool([same_spu_hook, other_spu_same_style, other_spu_demo, rec_broll_free])
    res = pool.find(target, keep=False, vo_text="我们化妆一定要注重底妆质感")
    ids = [v.asset.id for v in res.choices]
    # tier 0 (颜值氛围) comes before tier 1 (猎奇反差); inside tier 0 both same-SPU non-LOCKED LIVE_SPEECH insert (5) and cross-SPU (3) match!
    # non-SG_HOOK cross-SPU (4) is strictly excluded.
    assert 4 not in ids
    assert ids == [5, 3, 2]

    # Non-SG_HOOK target MUST stay strictly same-SPU
    demo_target = match.View(_v1_asset(asset_id=99, source_id=10, spu_id=1, sg="SG_DEMO", zone="ZONE_FACE", intent="上脸涂抹"))
    assert 4 not in [v.asset.id for v in pool.find(demo_target, keep=False).choices]


def test_space_fast_bounded_mode_on_30_replaceable_groups():
    import time
    from app.services.clip_combinations import Pick, Space, picture, recipe

    def _make_group(idx: int, n_cands: int, dur_us: int):
        st, ed = idx * 100, idx * 100 + 80
        picks = []
        for c in range(n_cands):
            aid = idx * 100 + c + 1
            repl = SimpleNamespace(
                asset_id=aid, source_id=100 + c, start_frame=0, end_frame=80,
                speed=1.0, name=f"c{aid}", segment=None, whole=None,
            )
            row = SimpleNamespace(
                start_frame=st, end_frame=ed, start_ms=idx * 3000.0, end_ms=idx * 3000.0 + dur_us / 1000.0,
                first_shot=idx + 1, last_shot=idx + 1, name=f"s{idx}", replacement=repl, reason="",
            )
            picks.append(Pick(row, f"v{aid}", frozenset({f"src/{c % 8}"}), 0))
        keep_row = SimpleNamespace(
            start_frame=st, end_frame=ed, start_ms=idx * 3000.0, end_ms=idx * 3000.0 + dur_us / 1000.0,
            first_shot=idx + 1, last_shot=idx + 1, name=f"s{idx}", replacement=None, reason="保留",
        )
        picks.append(Pick(keep_row, "", frozenset({f"orig/{idx}"}), dur_us))
        return picks

    # 1) Small space still uses exact DP
    small = [_make_group(i, 2, 1) for i in range(3)]
    for g in small:
        g[0].origins = frozenset({"same"})
        g[1].origins = frozenset({"other"})
        g[2].origins = frozenset({f"keep/{g[2].row.start_frame}"})
    s_small = Space(small, [])
    assert not s_small._approx
    assert s_small.capacity == {0: 6, 1: 12, 2: 6}
    first_small = next(s_small.generate(1))
    s_small2 = Space(small, [picture(first_small)])
    assert s_small2.capacity[1] == 11

    # 2) Large space: 30 replaceable groups × 12 shared candidates with distinct microsecond durations
    groups = [_make_group(i, 12, 1_500_000 + i * 117_333) for i in range(30)]
    t0 = time.perf_counter()
    space = Space(groups, [])
    elapsed = time.perf_counter() - t0
    assert space._approx
    assert elapsed < 0.5, f"Space init took too long: {elapsed:.3f}s"
    assert space.capacity
    assert min(space.capacity) < max(space.capacity)

    t1 = time.perf_counter()
    min_level = min(space.capacity)
    first = next(space.generate(min_level))
    assert sum(p.repeat for p in first) == min_level
    levels = sorted(space.capacity)[:3]
    batch = list(space.batch(first, levels, 5))
    assert len(batch) >= 1
    assert (time.perf_counter() - t1) < 0.5
    assert space.resolve(recipe(first)) is not None


def test_space_batch_hard_gate_40_percent_and_history_footage():
    from app.services.clip_combinations import (
        Pick,
        Space,
        decode_footage,
        durations,
        encode_footage,
        overlap,
        picture,
    )

    def _slot(idx: int, cands: list[str], dur_ms: int = 2000):
        st, ed = idx * 100, idx * 100 + 60
        picks = []
        for ci, tok in enumerate(cands):
            aid = idx * 100 + ci + 1
            repl = SimpleNamespace(
                asset_id=aid, source_id=100 + ci, start_frame=0, end_frame=60,
                speed=1.0, name=tok, segment=None, whole=None,
            )
            row = SimpleNamespace(
                start_frame=st, end_frame=ed, start_ms=idx * 2000.0, end_ms=idx * 2000.0 + dur_ms,
                first_shot=idx + 1, last_shot=idx + 1, name=f"s{idx}", replacement=repl, reason="",
            )
            picks.append(Pick(row, f"v-{tok}-{idx}", frozenset({f"src/{tok}"}), 0, slot_ms=float(dur_ms), visual_key=tok))
        keep_row = SimpleNamespace(
            start_frame=st, end_frame=ed, start_ms=idx * 2000.0, end_ms=idx * 2000.0 + dur_ms,
            first_shot=idx + 1, last_shot=idx + 1, name=f"s{idx}", replacement=None, reason="保留",
        )
        picks.append(Pick(keep_row, "", frozenset({f"orig/{idx}"}), dur_ms, slot_ms=float(dur_ms)))
        return picks

    # 3 variable slots where slot 0 has only 1 shared replacement? Better:
    # 2 disjoint candidate sets across 3 equal slots -> at most 2 mutually <= 40% timelines!
    # Plus 1 constant locked slot that must be ignored in overlap calculation.
    groups = [
        _slot(0, ["A0", "B0"]),
        _slot(1, ["A1", "B1"]),
        _slot(2, ["A2", "B2"]),
    ]
    # Add a fixed locked slot (len==1) with large duration so we verify fixed_ats excludes it
    fixed_row = SimpleNamespace(
        start_frame=900, end_frame=1500, start_ms=6000.0, end_ms=26000.0,
        first_shot=4, last_shot=4, name="locked", replacement=None, reason="锁定",
    )
    groups.append([Pick(fixed_row, "", frozenset({"locked"}), 20000, slot_ms=20000.0)])

    space = Space(groups, [], max_inter_overlap=0.40)
    assert "900" in space.fixed_ats

    # All-replacement level has 2^3 = 8 Cartesian timelines, but only 2 are mutually <= 40% overlap (0% overlap!)
    assert space.capacity[20000] == 8
    first = next(space.generate(20000))
    batch = list(space.batch(first, [20000], 10, max_overlap=0.40))
    assert len(batch) == 2
    d0 = durations(batch[0], fixed_ats=space.fixed_ats)
    d1 = durations(batch[1], fixed_ats=space.fixed_ats)
    assert "900" not in d0 and "900" not in d1
    assert overlap(d0, d1) <= 0.40

    # Round-trip encode/decode history footage
    encoded = encode_footage(d0)
    assert decode_footage(encoded) == d0

    # With batch[0] persisted as historical footage, batch[0] is blocked and only batch[1] remains!
    space_with_hist = Space(groups, [picture(batch[0])], history_footage=[encoded], max_inter_overlap=0.40)
    assert space_with_hist.conflicts_history(batch[0]) is True
    assert space_with_hist.conflicts_history(batch[1]) is False
    # Any 2-of-3 overlap timeline (66.7% > 40%) is also rejected against history!
    caps = space_with_hist.effective_capacities(first=batch[1], target=20000, max_overlap=0.40)
    cap_dict = dict(caps)
    assert cap_dict[20000] == 1

    # Verify effective_capacities is monotonically non-decreasing across repeat ceilings
    fresh_caps = space.effective_capacities(max_overlap=0.40)
    counts = [c for _, c in fresh_caps]
    assert counts == sorted(counts)
    assert counts[-1] >= 2



def test_sg_compat_groups_and_locked_live_speech():
    hook_target = match.View(_v1_asset(
        asset_id=1, source_id=10, sg="SG_HOOK", zone="ZONE_UNDER_EYE",
        intent="素颜黑眼圈对比", tags=["黑眼圈", "对比"],
    ))
    pain_cand = _v1_asset(
        asset_id=2, source_id=20, sg="SG_PAIN", zone="ZONE_UNDER_EYE",
        intent="熬夜黑眼圈显老", tags=["黑眼圈", "显老"],
    )
    proof_target = match.View(_v1_asset(
        asset_id=3, source_id=10, sg="SG_PROOF", zone="ZONE_FACE",
        intent="半脸遮瑕效果验证", tags=["遮瑕", "效果"],
    ))
    compare_cand = _v1_asset(
        asset_id=4, source_id=21, sg="SG_COMPARE", zone="ZONE_FACE",
        intent="半脸对比展示", tags=["对比", "遮瑕"],
    )
    locked_target = match.View(_v1_asset(
        asset_id=5, source_id=10, sg="SG_DEMO", zone="ZONE_FACE",
        intent="真人口播讲解", policy="LOCKED", audio_mode="LIVE_SPEECH",
    ))
    pool = match.Pool([pain_cand, compare_cand])

    assert [v.asset.id for v in pool.find(hook_target, keep=False, vo_text="黑眼圈太重").choices] == [2]
    assert [v.asset.id for v in pool.find(proof_target, keep=False, vo_text="看看遮瑕效果").choices] == [4]
    assert pool.find(locked_target, keep=False).choices == []


def test_whole_framework_same_class_and_festival_and_context_rules():
    main_range = clip_originals.OriginalRangeItem(
        kind="kol", fw_class="FW_RECOMMEND", first_shot=1, last_shot=5,
        start_frame=0, end_frame=150, persona="毛林林", persona_role="CELEBRITY",
        has_festival_timing=False,
    )
    main = SimpleNamespace(
        source=SimpleNamespace(id=1, stream_info={"width": 1080, "height": 1920, "has_audio": True}),
        ranges=[main_range],
    )
    entry = SimpleNamespace(kind="kol", start=0, end=150)

    def _cand(kind, fw_class, role, persona="达人A", reusable="STANDALONE", festival=False, ftag=""):
        movie = SimpleNamespace(source=SimpleNamespace(stream_info={"width": 1080, "height": 1920, "has_audio": True}))
        asset = _v1_asset(
            asset_id=9, source_id=2, kind="framework", fw_class=fw_class,
            persona=persona, persona_role=role, clean=False,
            reusability=reusable, has_festival=festival, festival_tag=ftag,
        )
        return SimpleNamespace(movie=movie, span=(0, 150), kind=kind, asset=asset)

    # KOL <-> Celebrity inside FW_RECOMMEND allowed
    assert clip_whole.compatible(main, entry, _cand("kol", "FW_RECOMMEND", "KOL"), []) is True
    # Different framework class blocked under same_class mode
    assert clip_whole.compatible(main, entry, _cand("one_take", "FW_ONE_TAKE", "UGC"), []) is False
    # Context-bound blocked
    assert clip_whole.compatible(main, entry, _cand("kol", "FW_RECOMMEND", "KOL", reusable="CONTEXT_BOUND"), []) is False
    # Festival candidate blocked on evergreen target
    assert clip_whole.compatible(main, entry, _cand("kol", "FW_RECOMMEND", "KOL", festival=True, ftag="双十一"), []) is False


def test_stage_b2_chunks_long_framework_and_retries_json_error(monkeypatch, tmp_path: Path):
    calls: list[dict] = []

    class FakeAdapter:
        def __init__(self):
            self.failed_once = False

        def complete_json(self, *, system_prompt, user_text, images=None, max_tokens=8192, temperature=0.1, reasoning_effort=None):
            calls.append({"user_text": user_text, "max_tokens": max_tokens, "temperature": temperature})
            if "全覆盖概览故事板" in user_text or "共 40 个物理镜头" in user_text:
                return {
                    "frameworks": [{
                        "start_shot": 1, "end_shot": 40,
                        "fw_class": "FW_RECOMMEND", "fw_subform": "DEEP_REVIEW",
                        "title": "长段达人推荐", "persona": "测试达人", "persona_role": "KOL",
                        "audio_mode": "LIVE_SPEECH", "visual_pack": "口播", "reusability": "STANDALONE",
                        "confidence": 0.9, "boundary_reason": "测试",
                    }]
                }
            # Simulate one JSON truncation error on the first B-2 chunk
            if not self.failed_once:
                self.failed_once = True
                raise ValueError("无法解析模型返回的 JSON：Expecting ',' delimiter（位置 17599）")
            # Parse requested range Sxx–Syy
            import re
            m = re.search(r"S(\d+)–S(\d+)", user_text)
            a, b = int(m.group(1)), int(m.group(2))
            return {
                "groups": [{
                    "sg_function": "SG_DEMO", "subject_zone": "ZONE_FACE",
                    "canonical_intent": "演示上妆", "replace_policy": "FREE",
                    "shot_indices": list(range(a, b + 1)), "confidence": 0.9,
                }],
                "shot_details": [
                    {"index": ix, "sg_function": "SG_DEMO", "subject_zone": "ZONE_FACE", "canonical_intent": "演示上妆"}
                    for ix in range(a, b + 1)
                ],
            }

    monkeypatch.setattr(pipeline, "build_overview_storyboards", lambda *a, **k: [])
    monkeypatch.setattr(pipeline, "build_shot_storyboards", lambda *a, **k: [])
    monkeypatch.setattr(pipeline, "extract_speech_cues", lambda *a, **k: [])

    shots = [
        {"index": i, "start_frame": (i - 1) * 30, "end_frame": i * 30, "start_sec": float(i - 1), "end_sec": float(i), "shot_type": "HARD_CUT"}
        for i in range(1, 41)
    ]
    info = {"fps": 30.0, "frame_count": 1200, "duration_ms": 40000, "width": 1080, "height": 1920, "has_audio": False}
    result = pipeline.run_stage_b_structure(
        tmp_path / "dummy.mp4", tmp_path, info, shots,
        brand_name="三资堂", spu_name="遮瑕膏", video_name="test_40.mp4",
        adapter=FakeAdapter(),
    )
    assert len(result.shots) == 40
    assert len(result.frameworks) == 1
    assert any(c["max_tokens"] == 10240 for c in calls)
    # Must have retried with compact halved sub-chunks after the JSON error
    assert len(calls) >= 5
