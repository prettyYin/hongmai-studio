"""Tests for general Stage A pan/missed-cut checks, L-Cut speech alignment, L2/L3 rules, and tree unwrapping."""
from __future__ import annotations

from types import SimpleNamespace

from app.services.clip_studio import Studio
from app.services.v1_engine.pipeline import (
    _apply_roster_authority,
    _enforce_bgm_and_face_invariants,
    _enforce_l2_group_boundaries,
    _frame_cut_metrics,
    _repair_framework_spans,
    _split_opening_or_ending_one_take,
    _verify_and_snap_missed_cut,
    run_stage_a_cuts,
)
from app.services.v1_engine.speech_cues import align_cues_to_shots


class _FakeAdapter:
    def __init__(self, response):
        self.response = response
        self.calls = 0

    def complete_json(self, **_kwargs):
        self.calls += 1
        return self.response


def test_frame_cut_metrics_distinguishes_hard_cut_from_pan_and_pulldown():
    hard_scores = [3.0, 3.2, 2.8, 3.0, 3.1, 3.3, 99.2, 0.2, 4.7, 5.3, 6.3, 4.3, 3.8]
    m_hard = _frame_cut_metrics(hard_scores, 6)
    assert m_hard["is_motion_plateau"] is False
    assert m_hard["is_hard_plateau"] is False
    assert m_hard["peak_to_med"] > 15.0

    # Continuous pan plateau (like 11.17 f=69)
    pan_scores = [42.2, 46.6, 48.3, 53.8, 56.0, 56.7, 52.5, 40.5, 53.5, 34.7, 49.8]
    m_pan = _frame_cut_metrics(pan_scores, 5)
    assert m_pan["is_motion_plateau"] is True
    assert m_pan["is_hard_plateau"] is True
    assert m_pan["peak_to_med"] < 2.5

    # Mild slow head-turn plateau (like 11.17 f=3529)
    head_turn = [9.8, 10.1, 10.6, 10.9, 11.3, 11.5, 18.6, 11.5, 10.8, 10.8, 10.3]
    m_turn = _frame_cut_metrics(head_turn, 6)
    assert m_turn["is_motion_plateau"] is True
    assert m_turn["is_hard_plateau"] is True

    # 24->30fps pulldown duplicate zeros interspersed inside a pan (like 12.31 f=9)
    pulldown_pan = [21.1, 25.6, 30.1, 40.4, 0.5, 29.2, 26.0, 24.4, 31.6, 0.2, 19.4]
    m_pull = _frame_cut_metrics(pulldown_pan, 5)
    assert m_pull["is_motion_plateau"] is True
    assert m_pull["is_hard_plateau"] is True
    assert m_pull["med_nb"] >= 20.0


def test_run_stage_a_auto_filters_hard_plateau_without_sending_to_vlm(monkeypatch, tmp_path):
    scores = [3.0] * 120
    # Real hard cut at frame 39
    scores[39] = 95.0
    # Continuous pan plateau around frame 69 (peak/med ~1.17, peak/max ~1.01)
    for i, val in enumerate([42.2, 46.6, 48.3, 53.8, 56.0, 56.7, 52.5, 40.5, 53.5, 34.7, 49.8], start=64):
        scores[i] = val

    info = {
        "fps": 30.0,
        "frame_count": 120,
        "duration_ms": 4000,
        "detection": {"scores": scores},
    }
    candidates = [
        {"frame": 39, "score": 95.0, "source": "peak"},
        {"frame": 69, "score": 56.7, "source": "peak"},
    ]

    seen_prompts: list[str] = []

    class _SpyAdapter:
        def complete_json(self, *, user_text, **_kwargs):
            seen_prompts.append(user_text)
            # Even if VLM tried to emit f=69, it was never sent in audit batch
            return {"kept_cuts": [{"frame": 69, "cut_type": "HARD_CUT"}], "filtered_cuts": [], "missed_cuts": []}

    monkeypatch.setattr("app.services.v1_engine.pipeline.build_candidate_sheets", lambda *_a, **_k: [])
    monkeypatch.setattr("app.services.v1_engine.pipeline.build_timeline_sheets", lambda *_a, **_k: ([], []))

    res = run_stage_a_cuts(
        tmp_path / "dummy.mp4",
        info,
        candidates,
        work_dir=tmp_path,
        adapter=_SpyAdapter(),
        max_workers=1,
    )
    assert res["cuts"] == [39]
    assert 69 not in res["cuts"]
    assert seen_prompts == []
    assert any(x["frame"] == 69 and x["rule_id"] == "FP_CAMERA_PAN" for x in res["fp_filtered_log"])


def test_verify_and_snap_missed_cut_rejects_static_and_snaps_spike():
    # Static flat region (like 12.31 f=128 or 11.17 f=3573)
    flat = [3.5] * 100
    flat[50] = 6.0
    flat[52] = 4.0
    assert _verify_and_snap_missed_cut(52, flat, len(flat), radius=24) is None

    # Real spike offset by 11 frames (like 11.17 f=4308 -> 4297)
    offset = [2.0] * 100
    offset[39] = 53.8
    assert _verify_and_snap_missed_cut(50, offset, len(offset), radius=24) == 39


def test_align_cues_protects_lcut_silence_and_heals_legacy_tail_split():
    shots = [
        {"index": 1, "start_sec": 138.0, "end_sec": 140.37},
        {"index": 2, "start_sec": 140.37, "end_sec": 169.30},
    ]
    # Fresh intact cue spilling 0.49s into a 28.9s silent tail
    intact = [
        {"start_sec": 139.64, "end_sec": 140.86, "speaker": "3", "text": "而且性价比非常的高"},
    ]
    fake = _FakeAdapter({"splits": [{"id": 0, "parts": ["而且性价比", "非常的高"]}]})
    aligned = align_cues_to_shots(intact, shots, adapter=fake)
    assert len(aligned) == 1
    assert aligned[0]["text"] == "而且性价比非常的高"
    assert fake.calls == 0

    # Legacy cache already split into two adjacent cues before silence -> healed back
    legacy_split = [
        {"start_sec": 139.64, "end_sec": 140.37, "speaker": "3", "text": "而且性价比"},
        {"start_sec": 140.37, "end_sec": 140.86, "speaker": "3", "text": "非常的高"},
    ]
    healed = align_cues_to_shots(legacy_split, shots, adapter=fake)
    assert len(healed) == 1
    assert healed[0]["text"] == "而且性价比非常的高"
    assert healed[0]["start_sec"] == 139.64
    assert healed[0]["end_sec"] == 140.86


def test_align_cues_splits_clause_with_pause_and_respects_llm_keep_whole():
    shots = [
        {"index": 1, "start_sec": 0.0, "end_sec": 1.2},
        {"index": 2, "start_sec": 1.2, "end_sec": 3.0},
        {"index": 3, "start_sec": 3.0, "end_sec": 5.0},
    ]
    cues = [
        {
            "start_sec": 0.2,
            "end_sec": 2.4,
            "speaker": "1",
            "text": "真的爱了，三资堂睫毛膏",
            "words": [
                {"t": "真的", "s": 0.2, "e": 0.6},
                {"t": "爱了，", "s": 0.6, "e": 1.05},
                {"t": "三资堂", "s": 1.25, "e": 1.8},
                {"t": "睫毛膏", "s": 1.8, "e": 2.35},
            ],
        },
        {
            "start_sec": 2.45,
            "end_sec": 3.9,
            "speaker": "1",
            "text": "而且性价比非常的高",
            "words": [
                {"t": "而且", "s": 2.45, "e": 2.7},
                {"t": "性价比", "s": 2.7, "e": 2.98},
                {"t": "非常的", "s": 3.0, "e": 3.45},
                {"t": "高", "s": 3.45, "e": 3.85},
            ],
        },
        # Trailing anchor so cue[1] is NOT at EOF silence (tests LLM keep_whole directly)
        {"start_sec": 4.0, "end_sec": 4.8, "speaker": "1", "text": "快去试试"},
    ]
    fake = _FakeAdapter({"splits": [{"id": 0, "parts": ["而且性价比非常的高"]}]})
    aligned = align_cues_to_shots(cues, shots, adapter=fake)
    texts = [c["text"] for c in aligned]
    assert "真的爱了，" in texts[0]
    assert texts[1] == "三资堂睫毛膏"
    assert texts[2] == "而且性价比非常的高"
    # Short single-clause cue without pause/punctuation is kept whole directly without LLM call
    assert fake.calls == 0


def test_align_cues_keeps_short_single_clauses_whole_and_splits_compound_long_cue():
    shots = [
        {"index": 1, "start_sec": 30.0, "end_sec": 32.53},
        {"index": 2, "start_sec": 32.53, "end_sec": 35.10},
        {"index": 3, "start_sec": 115.83, "end_sec": 116.56},
        {"index": 4, "start_sec": 116.56, "end_sec": 118.56},
        {"index": 5, "start_sec": 120.00, "end_sec": 125.00},
    ]
    cues = [
        {"start_sec": 31.48, "end_sec": 32.94, "speaker": "1", "text": "真的挑不出其他缺点了"},
        {"start_sec": 33.00, "end_sec": 34.00, "speaker": "1", "text": "我今年40岁了"},
        {"start_sec": 115.88, "end_sec": 117.08, "speaker": "2", "text": "就可以用用它哦"},
        {"start_sec": 117.10, "end_sec": 118.40, "speaker": "2", "text": "想要原生感放大眼睛"},
        # Long 16-char compound cue straddling cut 120.00? Put across 120.00
    ]
    fake = _FakeAdapter({"splits": []})
    aligned = align_cues_to_shots(cues, shots, adapter=fake)
    assert [c["text"] for c in aligned] == [
        "真的挑不出其他缺点了",
        "我今年40岁了",
        "就可以用用它哦",
        "想要原生感放大眼睛",
    ]
    assert fake.calls == 0

    # Long compound cue (>=14 chars) in continuous speech IS sent to LLM for semantic split
    long_shots = [
        {"index": 1, "start_sec": 0.0, "end_sec": 2.0},
        {"index": 2, "start_sec": 2.0, "end_sec": 4.0},
    ]
    long_cues = [
        {"start_sec": 0.0, "end_sec": 0.45, "speaker": "1", "text": "大家好"},
        {"start_sec": 0.5, "end_sec": 3.5, "speaker": "1", "text": "这款遮瑕液真的超级好用姐妹们快冲"},
        {"start_sec": 3.55, "end_sec": 5.2, "speaker": "1", "text": "我每天出门都在用"},
    ]
    fake_long = _FakeAdapter({"splits": [{"id": 0, "parts": ["这款遮瑕液真的超级好用", "姐妹们快冲"]}]})
    long_aligned = align_cues_to_shots(long_cues, long_shots, adapter=fake_long)
    assert fake_long.calls == 1
    assert [c["text"] for c in long_aligned[1:3]] == ["这款遮瑕液真的超级好用", "姐妹们快冲"]


def test_repair_framework_gaps_and_bgm_guard_keep_promo_spoken_shots():
    raw_fws_c = [
        {"start_shot": 1, "end_shot": 1, "fw_class": "FW_PROMO", "audio_mode": "LIVE_SPEECH", "speaker_ids": ["3"], "persona": "痞幼"},
        {"start_shot": 4, "end_shot": 4, "fw_class": "FW_ONE_TAKE", "audio_mode": "BGM_ONLY", "speaker_ids": [], "persona": "模特"},
    ]
    speech_c = {
        1: {"vo_text": "119.8已成过去", "speakers": ["3"]},
        2: {"vo_text": "49块9拍一发二", "speakers": ["3"]},
        3: {"vo_text": "我在直播间等你", "speakers": ["3"]},
        4: {"vo_text": "", "speakers": []},
    }
    faces_c = {1: "Face#G", 2: "Face#G", 3: "Face#G", 4: "Face#H"}
    repaired = _repair_framework_spans(raw_fws_c, 4, speech_by_shot=speech_c, face_clusters=faces_c)
    assert (repaired[0]["start_shot"], repaired[0]["end_shot"]) == (1, 3)
    assert (repaired[1]["start_shot"], repaired[1]["end_shot"]) == (4, 4)

    # Secondary BGM_ONLY spoken-prefix guard rescues spoken shots even if VLM already mis-assigned them
    mis = [
        {"start_shot": 1, "end_shot": 1, "fw_class": "FW_PROMO", "audio_mode": "LIVE_SPEECH", "speaker_ids": ["3"]},
        {"start_shot": 2, "end_shot": 4, "fw_class": "FW_ONE_TAKE", "audio_mode": "BGM_ONLY", "speaker_ids": []},
    ]
    guarded = _enforce_bgm_and_face_invariants(mis, [], speech_c, faces_c)
    assert (guarded[0]["start_shot"], guarded[0]["end_shot"]) == (1, 3)
    assert (guarded[1]["start_shot"], guarded[1]["end_shot"]) == (4, 4)


def test_apply_roster_authority_preserves_fw_promo_class():
    fws = [{
        "start_shot": 1,
        "end_shot": 3,
        "fw_class": "FW_PROMO",
        "fw_subform": "LIVE_HOOK",
        "persona": "出镜达人",
        "persona_role": "KOC",
        "audio_mode": "LIVE_SPEECH",
        "title": "直播福利促销",
    }]
    voice_hits = {"3": {"name": "痞幼", "persona_role": "KOL", "score": 0.88, "source": "voiceprint", "status": "active"}}
    speech = {
        1: {"vo_text": "119.8已成过去", "speakers": ["3"]},
        2: {"vo_text": "49块9拍一发二", "speakers": ["3"]},
        3: {"vo_text": "快进直播间", "speakers": ["3"]},
    }
    res = _apply_roster_authority(fws, [object()], {}, speaker_voice_hits=voice_hits, speech_by_shot=speech)
    assert res[0]["fw_class"] == "FW_PROMO"
    assert res[0]["persona"] == "痞幼"
    assert res[0]["persona_role"] == "KOL"


def test_enforce_l2_face_macro_split_and_demo_compare_merge():
    shots = [
        {"index": 21, "start_sec": 52.9, "end_sec": 59.7, "scene_score": 133.7},
        {"index": 22, "start_sec": 59.7, "end_sec": 61.2, "scene_score": 45.8},
        {"index": 27, "start_sec": 71.7, "end_sec": 77.9, "scene_score": 74.5},
        {"index": 28, "start_sec": 77.9, "end_sec": 81.7, "scene_score": 24.2},
        {"index": 29, "start_sec": 81.7, "end_sec": 84.1, "scene_score": 22.5},
        {"index": 30, "start_sec": 84.1, "end_sec": 88.9, "scene_score": 96.8},
        {"index": 50, "start_sec": 120.0, "end_sec": 122.0, "scene_score": 100.0},
        {"index": 51, "start_sec": 122.0, "end_sec": 124.0, "scene_score": 95.0},
    ]
    faces = {27: "Face#M", 28: "Face#M", 29: "Face#M"}
    details = {
        21: {"sg_function": "SG_DEMO", "subject_zone": "ZONE_EYE_LASH", "replace_policy": "FREE"},
        22: {"sg_function": "SG_COMPARE", "subject_zone": "ZONE_EYE_LASH", "replace_policy": "FREE"},
        27: {"sg_function": "SG_DEMO", "subject_zone": "ZONE_UNDER_EYE", "replace_policy": "GROUP_ONLY"},
        28: {"sg_function": "SG_DEMO", "subject_zone": "ZONE_UNDER_EYE", "replace_policy": "GROUP_ONLY"},
        29: {"sg_function": "SG_COMPARE", "subject_zone": "ZONE_FACE", "replace_policy": "FREE"},
        30: {"sg_function": "SG_DEMO", "subject_zone": "ZONE_EYE_LASH", "replace_policy": "FREE"},
        50: {"sg_function": "SG_DEMO", "subject_zone": "ZONE_EYE_LASH", "replace_policy": "FREE"},
        51: {"sg_function": "SG_COMPARE", "subject_zone": "ZONE_EYE_LASH", "replace_policy": "FREE"},
    }
    groups = [
        {"shot_indices": [21], "sg_function": "SG_DEMO", "subject_zone": "ZONE_EYE_LASH", "replace_policy": "FREE"},
        {"shot_indices": [22], "sg_function": "SG_COMPARE", "subject_zone": "ZONE_EYE_LASH", "replace_policy": "FREE"},
        {"shot_indices": [27, 28], "sg_function": "SG_DEMO", "subject_zone": "ZONE_UNDER_EYE", "replace_policy": "GROUP_ONLY"},
        {"shot_indices": [29], "sg_function": "SG_COMPARE", "subject_zone": "ZONE_FACE", "replace_policy": "FREE"},
        {"shot_indices": [29, 30], "sg_function": "SG_DEMO", "subject_zone": "ZONE_EYE_LASH", "replace_policy": "GROUP_ONLY"},
        {"shot_indices": [50], "sg_function": "SG_DEMO", "subject_zone": "ZONE_EYE_LASH", "replace_policy": "FREE"},
        {"shot_indices": [51], "sg_function": "SG_COMPARE", "subject_zone": "ZONE_EYE_LASH", "replace_policy": "FREE"},
    ]
    # Run macro/same-face closures without colliding duplicate 29
    res = _enforce_l2_group_boundaries(
        [groups[0], groups[1], groups[2], groups[3], groups[5], groups[6]],
        shots, faces, details, fw_class="FW_RECOMMEND", audio_mode="LIVE_SPEECH",
    )
    assert [g["shot_indices"] for g in res] == [[21, 22], [27, 28, 29], [50], [51]]
    assert res[0]["replace_policy"] == "GROUP_ONLY"
    assert res[1]["replace_policy"] == "GROUP_ONLY"
    assert details[29]["replace_policy"] == "GROUP_ONLY"
    # High-score unrelated macro cut (sc=95) MUST NOT merge
    assert res[2]["replace_policy"] == "FREE" and res[3]["replace_policy"] == "FREE"

    # Face -> NoFace hard cut (sc=96.8 >= 45) MUST split even when < 8s
    res_split = _enforce_l2_group_boundaries(
        [groups[4]], shots, faces, details, fw_class="FW_RECOMMEND", audio_mode="LIVE_SPEECH",
    )
    assert [g["shot_indices"] for g in res_split] == [[29], [30]]
    assert res_split[0]["replace_policy"] == "FREE" and res_split[1]["replace_policy"] == "FREE"


def test_split_recommend_trailing_one_take_only_when_distinct_and_silent():
    shots = [
        {"index": 1, "start_sec": 0.0, "end_sec": 5.0},
        {"index": 2, "start_sec": 5.0, "end_sec": 12.0},
        {"index": 3, "start_sec": 12.0, "end_sec": 40.9},
    ]
    fws = [{"start_shot": 1, "end_shot": 3, "fw_class": "FW_RECOMMEND", "persona": "徐艺洋", "persona_role": "CELEBRITY", "audio_mode": "LIVE_SPEECH"}]
    speech = {
        1: {"vo_text": "这款很好用", "speakers": ["3"], "cues": [{"start_sec": 0.0, "end_sec": 4.0}]},
        2: {"vo_text": "性价比很高", "speakers": ["3"], "cues": [{"start_sec": 5.0, "end_sec": 11.9}]},
        3: {"vo_text": "非常的高", "speakers": ["3"], "cues": [{"start_sec": 12.0, "end_sec": 12.49}]},
    }
    faces = {1: "Face#A", 2: "Face#A", 3: "Face#B"}
    out = _split_opening_or_ending_one_take(fws, shots, speech, faces, min_sec=8.0)
    assert len(out) == 2
    assert out[0]["fw_class"] == "FW_RECOMMEND" and out[0]["end_shot"] == 2
    assert out[1]["fw_class"] == "FW_ONE_TAKE" and out[1]["start_shot"] == 3 and out[1]["audio_mode"] == "BGM_ONLY"

    # Same speaker talking continuously in trailing shot -> MUST NOT split
    speech_talking = {
        **speech,
        3: {"vo_text": "我每天出门都会刷这个睫毛膏特别自然持久", "speakers": ["3"], "cues": [{"start_sec": 12.0, "end_sec": 28.0}]},
    }
    out2 = _split_opening_or_ending_one_take(fws, shots, speech_talking, faces, min_sec=8.0)
    assert len(out2) == 1


def test_enforce_l2_boundaries_product_demo_longshot_and_locked_merge():
    shots = [
        {"index": 34, "start_sec": 98.9, "end_sec": 101.0},
        {"index": 35, "start_sec": 101.0, "end_sec": 102.0},
        {"index": 38, "start_sec": 111.0, "end_sec": 114.4},
        {"index": 39, "start_sec": 114.4, "end_sec": 123.7},
        {"index": 41, "start_sec": 129.0, "end_sec": 131.4},
        {"index": 42, "start_sec": 131.4, "end_sec": 134.6},
        {"index": 43, "start_sec": 134.6, "end_sec": 136.4},
    ]
    faces = {38: "Face#X", 41: "Face#G", 42: "Face#G", 43: "Face#G"}
    details = {
        34: {"sg_function": "SG_PRODUCT", "subject_zone": "ZONE_PRODUCT", "replace_policy": "GROUP_ONLY"},
        35: {"sg_function": "SG_DEMO", "subject_zone": "ZONE_EYE_LASH", "replace_policy": "GROUP_ONLY"},
        38: {"sg_function": "SG_DEMO", "subject_zone": "ZONE_EYE_LASH", "replace_policy": "GROUP_ONLY"},
        39: {"sg_function": "SG_DEMO", "subject_zone": "ZONE_EYE_LASH", "replace_policy": "GROUP_ONLY"},
        41: {"sg_function": "SG_TRUST", "subject_zone": "ZONE_EYE_LASH", "replace_policy": "LOCKED"},
        42: {"sg_function": "SG_TRUST", "subject_zone": "ZONE_PRODUCT", "replace_policy": "LOCKED"},
        43: {"sg_function": "SG_TRUST", "subject_zone": "ZONE_FACE", "replace_policy": "LOCKED"},
    }
    groups = [
        {"shot_indices": [34, 35], "sg_function": "SG_DEMO", "subject_zone": "ZONE_EYE_LASH", "replace_policy": "GROUP_ONLY"},
        {"shot_indices": [38, 39], "sg_function": "SG_DEMO", "subject_zone": "ZONE_EYE_LASH", "replace_policy": "GROUP_ONLY"},
        {"shot_indices": [41], "sg_function": "SG_TRUST", "subject_zone": "ZONE_EYE_LASH", "replace_policy": "LOCKED"},
        {"shot_indices": [42, 43], "sg_function": "SG_TRUST", "subject_zone": "ZONE_PRODUCT", "replace_policy": "LOCKED"},
    ]
    res = _enforce_l2_group_boundaries(groups, shots, faces, details, fw_class="FW_RECOMMEND", audio_mode="LIVE_SPEECH")
    assert [g["shot_indices"] for g in res] == [[34], [35], [38], [39], [41, 42, 43]]
    assert res[0]["replace_policy"] == "FREE"
    assert res[-1]["replace_policy"] == "LOCKED"


def test_studio_tree_unwraps_redundant_same_span_child():
    s1 = SimpleNamespace(kind="shot", first=1, last=1, start=0, end=128, data={"name": "第1镜"}, children=[])
    s2 = SimpleNamespace(kind="shot", first=2, last=2, start=128, end=488, data={"name": "第2镜"}, children=[])
    dup_grp = SimpleNamespace(kind="demo", first=1, last=2, start=0, end=488, data={"name": "第1~2镜"}, children=[s1, s2])
    fw_node = SimpleNamespace(kind="one_take", first=1, last=2, start=0, end=488, data={"name": "一镜到底"}, children=[dup_grp])

    single_shot = SimpleNamespace(kind="shot", first=3, last=3, start=488, end=900, data={"name": "第3镜"}, children=[])
    fw_leaf = SimpleNamespace(kind="one_take", first=3, last=3, start=488, end=900, data={"name": "单镜一镜"}, children=[single_shot])

    studio = Studio.__new__(Studio)
    studio.main = SimpleNamespace(
        times=[i * 33 for i in range(901)],
        speech=lambda *_a, **_k: "",
    )
    studio.groups = []
    studio.locks = {}
    studio.entries = [dup_grp, single_shot]
    studio.ranges = [
        SimpleNamespace(start_frame=0, end_frame=488, kind="one_take"),
        SimpleNamespace(start_frame=488, end_frame=900, kind="one_take"),
    ]
    studio.nodes = {"0-488": fw_node, "488-900": fw_leaf}

    tree = studio.tree()
    assert len(tree) == 2
    # Redundant [0-488] wrapper removed -> directly exposes s1, s2
    assert [c["key"] for c in tree[0]["children"]] == ["0-128", "128-488"]
    # Single-shot framework becomes clean leaf
    assert tree[1]["children"] == []
