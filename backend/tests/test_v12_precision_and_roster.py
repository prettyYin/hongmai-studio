"""Unit tests for v1.2 HD+ASR two-step pipeline and Brand Persona Roster."""
from __future__ import annotations

from pathlib import Path
from unittest.mock import patch

from sqlalchemy import create_engine
from sqlalchemy.orm import sessionmaker

from app.models import Base, Brand
from app.services.v1_engine import persona_registry, pipeline
from app.services.v1_engine.taxonomy import ENGINE_VERSION, PERSONA_ROLE_LABELS


class _FakeAdapter:
    def __init__(self, responses: list[dict] | None = None):
        self.calls: list[dict] = []
        self._responses = list(responses or [])

    def complete_json(self, *, system_prompt, user_text, images=None, max_tokens=8192, temperature=0.1, reasoning_effort=None):
        self.calls.append({
            "user_text": user_text,
            "images_count": len(images or []),
            "reasoning_effort": reasoning_effort,
            "max_tokens": max_tokens,
        })
        if self._responses:
            return self._responses.pop(0)
        return {}


def test_engine_version_and_koc_role():
    assert ENGINE_VERSION == "v1.2-hd-asr"
    assert PERSONA_ROLE_LABELS["KOC"] == "KOC/种草达人"


def test_persona_crud_and_alias_speaker_matching():
    engine = create_engine("sqlite:///:memory:")
    Base.metadata.create_all(engine)
    Session = sessionmaker(bind=engine)
    with Session() as db:
        brand = Brand(code="SZT", name="三资堂", is_active=True)
        db.add(brand)
        db.commit()
        db.refresh(brand)

        p1 = persona_registry.create_or_enroll_persona(
            db, brand_id=brand.id, name="毛林林", persona_role="CELEBRITY", status="active",
        )
        assert p1["persona_role"] == "CELEBRITY"
        assert "aliases" not in p1 and "notes" not in p1

        updated = persona_registry.update_persona(db, p1["id"], status="expired")
        assert updated["status"] == "expired"

        roster = persona_registry.load_brand_roster(db, brand.id)
        shots = [
            {"index": 1, "start_frame": 0, "end_frame": 90, "start_sec": 0.0, "end_sec": 3.0},
            {"index": 2, "start_frame": 90, "end_frame": 180, "start_sec": 3.0, "end_sec": 6.0},
        ]
        speech_by_shot = {
            1: {"vo_text": "大家好我是毛林林", "speakers": ["2"], "cues": []},
            2: {"vo_text": "这款遮瑕很润", "speakers": ["2"], "cues": []},
        }
        hits = persona_registry.match_shots_against_roster(roster, None, shots, speech_by_shot)
        # Layer 4 (asr_name) removed: spoken mention alone must NOT trigger identity match
        assert hits == {}

        prompt_block = persona_registry.format_roster_for_prompt(roster, "12.16.1-毛林林.mp4")
        assert "毛林林" in prompt_block
        assert "授权已到期" in prompt_block

        assert persona_registry.delete_persona(db, p1["id"]) is True
        assert persona_registry.list_personas(db, brand.id) == []


def test_repair_spans_and_merge_short_silent_gap():
    shots = [
        {"index": 1, "start_frame": 0, "end_frame": 300, "start_sec": 0.0, "end_sec": 10.0},
        {"index": 2, "start_frame": 300, "end_frame": 332, "start_sec": 10.0, "end_sec": 11.07},
        {"index": 3, "start_frame": 332, "end_frame": 600, "start_sec": 11.07, "end_sec": 20.0},
    ]
    raw_fws = [
        {"start_shot": 1, "end_shot": 1, "fw_class": "FW_RECOMMEND", "persona": "胡3婷", "speaker_ids": ["4"], "audio_mode": "VOICEOVER"},
        {"start_shot": 2, "end_shot": 2, "fw_class": "FW_ONE_TAKE", "persona": "模特", "speaker_ids": [], "audio_mode": "BGM_ONLY"},
        {"start_shot": 3, "end_shot": 3, "fw_class": "FW_RECOMMEND", "persona": "胡3婷", "speaker_ids": ["4"], "audio_mode": "VOICEOVER"},
    ]
    speech = {
        1: {"vo_text": "上半段讲解", "speakers": ["4"]},
        2: {"vo_text": "", "speakers": []},
        3: {"vo_text": "下半段讲解", "speakers": ["4"]},
    }
    repaired = pipeline._repair_framework_spans(raw_fws, 3)
    merged = pipeline._merge_short_silent_gaps(repaired, shots, speech, max_gap_sec=2.0)
    assert len(merged) == 1
    assert merged[0]["start_shot"] == 1 and merged[0]["end_shot"] == 3


def test_stage_a_audits_all_60_candidates_without_truncation(tmp_path: Path):
    cands = [{"frame": (i + 1) * 30, "score": 50.0 + (i % 10)} for i in range(60)]
    info = {"fps": 30.0, "frame_count": 2000, "duration_ms": 66667, "has_audio": True}
    # 3 batches (22+22+16) + 1 timeline call = 4 calls
    adapter = _FakeAdapter([
        {"kept_cuts": [{"frame": 30, "cut_type": "HARD_CUT", "confidence": 0.9}], "filtered_cuts": []},
        {"kept_cuts": [{"frame": 900, "cut_type": "HARD_CUT", "confidence": 0.9}], "filtered_cuts": []},
        {"kept_cuts": [{"frame": 1650, "cut_type": "HARD_CUT", "confidence": 0.9}], "filtered_cuts": []},
        {"missed_cuts": [], "long_take_markers": []},
    ])
    with patch.object(pipeline, "build_candidate_sheets", return_value=[("image/jpeg", b"x")]), \
         patch.object(pipeline, "build_timeline_sheets", return_value=([("image/jpeg", b"y")], [])):
        res = pipeline.run_stage_a_cuts(tmp_path / "v.mp4", info, cands, adapter=adapter, max_workers=1)
    assert len(adapter.calls) == 4
    assert res["raw_candidate_count"] == 60
    assert res["cuts"] == [30, 900, 1650]


def test_stage_b_two_step_with_asr_backfill_and_roster_authority(tmp_path: Path):
    info = {"fps": 30.0, "frame_count": 600, "duration_ms": 20000, "has_audio": True}
    shots = [
        {"index": 1, "start_frame": 0, "end_frame": 300, "start_sec": 0.0, "end_sec": 10.0, "shot_type": "LONG_TAKE"},
        {"index": 2, "start_frame": 300, "end_frame": 600, "start_sec": 10.0, "end_sec": 20.0, "shot_type": "LONG_TAKE"},
    ]
    cues = [
        {"start_sec": 0.5, "end_sec": 5.0, "text": "大家好我是毛林林", "speaker": "1", "confidence": 0.96},
        {"start_sec": 10.5, "end_sec": 18.0, "text": "这一段眼下点涂非常服帖", "speaker": "1", "confidence": 0.95},
    ]

    class _RosterObj:
        name = "毛林林"
        persona_role = "CELEBRITY"
        face_embeddings = []
        voice_embeddings = []
        status = "active"

    adapter = _FakeAdapter([
        # B-1 response (low reasoning)
        {
            "frameworks": [{
                "start_shot": 1, "end_shot": 2,
                "fw_class": "FW_RECOMMEND", "fw_subform": "ENDORSE",
                "title": "毛林林遮瑕背书", "persona": "毛林林", "persona_role": "KOL",
                "audio_mode": "LIVE_SPEECH", "speaker_ids": ["1"], "confidence": 0.85,
            }]
        },
        # B-2 response
        {
            "groups": [{
                "sg_function": "SG_TRUST", "subject_zone": "ZONE_FACE",
                "canonical_intent": "持产品口播推荐", "replace_policy": "LOCKED",
                "title": "毛林林口播推荐", "shot_indices": [1, 2], "confidence": 0.92,
            }],
            "shot_details": [
                {"index": 1, "sg_function": "SG_TRUST", "subject_zone": "ZONE_FACE", "canonical_intent": "持产品口播推荐", "replace_policy": "LOCKED", "visual_summary": "正面口播介绍"},
                {"index": 2, "sg_function": "SG_DEMO", "subject_zone": "ZONE_UNDER_EYE", "canonical_intent": "眼下点涂拍开", "replace_policy": "LOCKED", "visual_summary": "眼下演示"},
            ],
        },
    ])

    with patch.object(pipeline, "load_speech_cues", return_value=cues), \
         patch.object(pipeline, "build_overview_storyboards", return_value=[("image/jpeg", b"o")]), \
         patch.object(pipeline, "build_shot_storyboards", return_value=[("image/jpeg", b"s")]):
        result = pipeline.run_stage_b_structure(
            tmp_path / "v.mp4", tmp_path, info, shots,
            brand_name="三资堂", spu_name="遮瑕液", video_name="test.mp4",
            brand_roster=[_RosterObj()], adapter=adapter, max_workers=1,
        )

    assert adapter.calls[0]["reasoning_effort"] == "low"
    assert adapter.calls[1]["reasoning_effort"] == "minimal"
    assert result.frameworks[0].persona == "毛林林"
    assert result.frameworks[0].persona_role == "CELEBRITY"
    assert "毛林林" in result.shots[0].vo_text
    assert "眼下点涂" in result.shots[1].vo_text


def test_narration_vs_recommend_boundary_and_roster_guard():
    prompt = pipeline._build_stage_b1_prompt({}, 20)
    assert "匿名人脸聚类" in prompt
    assert "有无出镜主讲人" in prompt
    assert "全程无口播 (`BGM_ONLY`) 的独立段落【严禁】归为 `FW_NARRATION`" in prompt

    class _Roster:
        name = "轩轩"
        persona_role = "KOL"
        aliases = []
        status = "active"

    # FW_NARRATION montage with 1 spliced hit MUST NOT be overwritten as KOL persona
    narration_fw = {
        "start_shot": 1, "end_shot": 10,
        "fw_class": "FW_NARRATION", "persona": "通用旁白", "persona_role": "GENERIC", "confidence": 0.9,
    }
    rec_fw = {
        "start_shot": 11, "end_shot": 20,
        "fw_class": "FW_RECOMMEND", "persona": "未知达人", "persona_role": "KOL", "confidence": 0.85,
    }
    hits = {
        3: {"name": "轩轩", "persona_role": "KOL", "source": "face+speaker", "score": 0.99, "status": "active"},
        12: {"name": "轩轩", "persona_role": "KOL", "source": "face+speaker", "score": 0.97, "status": "active"},
        14: {"name": "轩轩", "persona_role": "KOL", "source": "face+speaker", "score": 0.95, "status": "active"},
    }
    out = pipeline._apply_roster_authority([narration_fw, rec_fw], [_Roster()], hits)
    assert out[0]["persona"] == "通用旁白"
    assert out[0]["persona_role"] == "GENERIC"
    assert out[1]["persona"] == "轩轩"
    assert out[1]["persona_role"] == "KOL"

    # Sparse single hit on a 10-shot FW_RECOMMEND also does not lock
    sparse_hits = {
        12: {"name": "轩轩", "persona_role": "KOL", "source": "face", "score": 0.90, "status": "active"},
    }
    out_sparse = pipeline._apply_roster_authority([rec_fw], [_Roster()], sparse_hits)
    assert out_sparse[0]["persona"] == "未知达人"


def test_face_clustering_and_universal_framework_guardrails():
    # 1. Anonymous FaceCluster grouping + dominant_ratio
    embs = {
        1: [1.0, 0.0, 0.0, 0.0],
        2: [0.98, 0.1, 0.0, 0.0],
        3: [0.0, 1.0, 0.0, 0.0],
        4: [0.0, 0.0, 1.0, 0.0],
        5: [0.0, 0.0, 0.0, 1.0],
    }
    clusters = persona_registry.cluster_shot_faces(embs, threshold=0.80)
    assert clusters[1] == clusters[2] == "Face#A"
    assert clusters[3] == "Face#B"
    s_dom = persona_registry.summarize_span_faces([1, 2, 3], clusters)
    assert s_dom["dominant_face"] == "Face#A"
    assert abs(s_dom["dominant_ratio"] - (2 / 3)) < 1e-3

    # 2. Short intro title bridge merges into next framework; silent same-face outro merges into prev;
    #    different-face silent tail hook stays standalone as FW_ONE_TAKE (never FW_NARRATION).
    shots = [
        {"index": 1, "start_sec": 0.0, "end_sec": 2.6},
        {"index": 2, "start_sec": 2.6, "end_sec": 30.0},
        {"index": 3, "start_sec": 30.0, "end_sec": 38.4},
        {"index": 4, "start_sec": 38.4, "end_sec": 58.0},
    ]
    speech = {
        1: {"vo_text": "请学习新的手法", "speakers": ["3"]},
        2: {"vo_text": "今天教大家怎么画", "speakers": ["4"]},
        3: {"vo_text": "", "speakers": []},
        4: {"vo_text": "", "speakers": []},
    }
    fc = {1: "Face#F", 2: "Face#F", 3: "Face#F", 4: "Face#G"}
    raw_fws = [
        {"start_shot": 1, "end_shot": 1, "fw_class": "FW_NARRATION", "audio_mode": "VOICEOVER", "speaker_ids": ["3"]},
        {"start_shot": 2, "end_shot": 2, "fw_class": "FW_RECOMMEND", "audio_mode": "LIVE_SPEECH", "speaker_ids": ["4"]},
        {"start_shot": 3, "end_shot": 3, "fw_class": "FW_NARRATION", "audio_mode": "BGM_ONLY", "speaker_ids": []},
        {"start_shot": 4, "end_shot": 4, "fw_class": "FW_NARRATION", "audio_mode": "BGM_ONLY", "speaker_ids": []},
    ]
    step1 = pipeline._merge_short_intro_bridges(raw_fws, shots, fc, max_sec=5.0)
    assert len(step1) == 3 and step1[0]["start_shot"] == 1 and step1[0]["end_shot"] == 2
    step2 = pipeline._merge_same_face_silent_outro(step1, shots, speech, fc)
    assert len(step2) == 2 and step2[0]["start_shot"] == 1 and step2[0]["end_shot"] == 3
    step3 = pipeline._enforce_bgm_and_face_invariants(step2, shots, speech, fc)
    assert step3[0]["fw_class"] == "FW_RECOMMEND"
    assert step3[1]["fw_class"] == "FW_ONE_TAKE"


def test_split_opening_or_ending_one_take_8s_threshold():
    shots = [
        {"index": 1, "start_sec": 0.0, "end_sec": 12.0},   # >= 8s distinct face -> split
        {"index": 2, "start_sec": 12.0, "end_sec": 18.5},  # 6.5s
        {"index": 3, "start_sec": 18.5, "end_sec": 22.0},  # 3.5s
        {"index": 4, "start_sec": 22.0, "end_sec": 31.0},  # >= 8s distinct face -> split
    ]
    speech = {
        1: {"vo_text": "幸亏没买", "speakers": ["1"]},
        2: {"vo_text": "黑眼圈痛点", "speakers": ["2"]},
        3: {"vo_text": "眼下遮瑕", "speakers": ["2"]},
        4: {"vo_text": "总结亮相", "speakers": ["3"]},
    }
    fc = {1: "Face#A", 2: "Face#B", 3: "Face#C", 4: "Face#D"}
    fws = [{"start_shot": 1, "end_shot": 4, "fw_class": "FW_NARRATION", "audio_mode": "VOICEOVER", "persona": "通用旁白", "persona_role": "GENERIC"}]
    out = pipeline._split_opening_or_ending_one_take(fws, shots, speech, fc, min_sec=8.0)
    assert len(out) == 3
    assert out[0]["fw_class"] == "FW_ONE_TAKE" and out[0]["start_shot"] == 1 and out[0]["end_shot"] == 1
    assert out[1]["fw_class"] == "FW_NARRATION" and out[1]["start_shot"] == 2 and out[1]["end_shot"] == 3
    assert out[2]["fw_class"] == "FW_ONE_TAKE" and out[2]["start_shot"] == 4 and out[2]["end_shot"] == 4

    # 6.5s opening shot (< 8.0s) MUST stay inside FW_NARRATION
    short_shots = [
        {"index": 1, "start_sec": 0.0, "end_sec": 6.5},
        {"index": 2, "start_sec": 6.5, "end_sec": 10.0},
    ]
    short_fws = [{"start_shot": 1, "end_shot": 2, "fw_class": "FW_NARRATION", "audio_mode": "VOICEOVER", "persona": "通用旁白", "persona_role": "GENERIC"}]
    short_out = pipeline._split_opening_or_ending_one_take(short_fws, short_shots, speech, {1: "Face#A", 2: "Face#B"}, min_sec=8.0)
    assert len(short_out) == 1 and short_out[0]["fw_class"] == "FW_NARRATION"


def test_enforce_l2_group_boundaries_face_and_policy():
    shots = [
        {"index": 1, "start_sec": 0.0, "end_sec": 3.0},
        {"index": 2, "start_sec": 3.0, "end_sec": 5.0},   # faceless insert
        {"index": 3, "start_sec": 5.0, "end_sec": 8.0},   # Face#A returns -> stay grouped
        {"index": 4, "start_sec": 8.0, "end_sec": 11.0},  # Face#B -> split!
        {"index": 5, "start_sec": 11.0, "end_sec": 12.5}, # faceless insert after Face#B
        {"index": 6, "start_sec": 12.5, "end_sec": 15.0}, # Face#C -> split!
    ]
    fc = {1: "Face#A", 3: "Face#A", 4: "Face#B", 6: "Face#C"}
    sds = {
        1: {"index": 1, "sg_function": "SG_DEMO", "subject_zone": "ZONE_UNDER_EYE", "canonical_intent": "眼下点涂拍开", "replace_policy": "GROUP_ONLY"},
        2: {"index": 2, "sg_function": "SG_DEMO", "subject_zone": "ZONE_UNDER_EYE", "canonical_intent": "眼下点涂拍开", "replace_policy": "GROUP_ONLY"},
        3: {"index": 3, "sg_function": "SG_DEMO", "subject_zone": "ZONE_UNDER_EYE", "canonical_intent": "眼下点涂拍开", "replace_policy": "GROUP_ONLY"},
        4: {"index": 4, "sg_function": "SG_PAIN", "subject_zone": "ZONE_UNDER_EYE", "canonical_intent": "黑眼圈痛点", "replace_policy": "GROUP_ONLY"},
        5: {"index": 5, "sg_function": "SG_PAIN", "subject_zone": "ZONE_UNDER_EYE", "canonical_intent": "黑眼圈痛点", "replace_policy": "GROUP_ONLY"},
        6: {"index": 6, "sg_function": "SG_HOOK", "subject_zone": "ZONE_FACE", "canonical_intent": "遮瑕效果亮相", "replace_policy": "GROUP_ONLY"},
    }
    groups = [{"sg_function": "SG_DEMO", "subject_zone": "ZONE_UNDER_EYE", "canonical_intent": "眼下点涂拍开", "replace_policy": "GROUP_ONLY", "shot_indices": [1, 2, 3, 4, 5, 6]}]
    res = pipeline._enforce_l2_group_boundaries(groups, shots, fc, sds)
    assert [g["shot_indices"] for g in res] == [[1, 2, 3], [4, 5], [6]]
    assert res[0]["replace_policy"] == "GROUP_ONLY"
    assert res[1]["sg_function"] == "SG_PAIN" and res[1]["replace_policy"] == "GROUP_ONLY"
    # Single-shot unit MUST normalize GROUP_ONLY -> FREE
    assert res[2]["sg_function"] == "SG_HOOK" and res[2]["replace_policy"] == "FREE"
    assert sds[6]["replace_policy"] == "FREE"


def test_narration_never_locked_one_take_always_locked_and_face_leak_stripped():
    shots = [
        {"index": 1, "start_sec": 0.0, "end_sec": 2.5},
        {"index": 2, "start_sec": 2.5, "end_sec": 5.0},
        {"index": 3, "start_sec": 5.0, "end_sec": 7.5},
    ]
    sds = {
        1: {"index": 1, "sg_function": "SG_HOOK", "subject_zone": "ZONE_FACE", "canonical_intent": "颜值氛围", "replace_policy": "LOCKED"},
        2: {"index": 2, "sg_function": "SG_DEMO", "subject_zone": "ZONE_FACE", "canonical_intent": "上脸涂抹", "replace_policy": "LOCKED"},
        3: {"index": 3, "sg_function": "SG_DEMO", "subject_zone": "ZONE_FACE", "canonical_intent": "上脸涂抹", "replace_policy": "LOCKED"},
    }
    groups = [
        {"sg_function": "SG_HOOK", "subject_zone": "ZONE_FACE", "canonical_intent": "颜值氛围", "replace_policy": "LOCKED", "shot_indices": [1]},
        {"sg_function": "SG_DEMO", "subject_zone": "ZONE_FACE", "canonical_intent": "上脸涂抹", "replace_policy": "LOCKED", "shot_indices": [2, 3]},
    ]
    # FW_NARRATION forces unlocked (1-shot -> FREE, 2-shot -> GROUP_ONLY)
    out_nar = pipeline._enforce_l2_group_boundaries(groups, shots, {}, sds, fw_class="FW_NARRATION", audio_mode="VOICEOVER")
    assert out_nar[0]["replace_policy"] == "FREE"
    assert sds[1]["replace_policy"] == "FREE"
    assert out_nar[1]["replace_policy"] == "GROUP_ONLY"
    assert sds[2]["replace_policy"] == "GROUP_ONLY" and sds[3]["replace_policy"] == "GROUP_ONLY"

    # FW_ONE_TAKE / FW_DRAMA / FW_INTERVIEW force LOCKED
    sds_ot = {1: {"index": 1, "replace_policy": "FREE"}}
    out_ot = pipeline._enforce_l2_group_boundaries(
        [{"sg_function": "SG_HOOK", "replace_policy": "FREE", "shot_indices": [1]}],
        shots[:1], {}, sds_ot, fw_class="FW_ONE_TAKE", audio_mode="BGM_ONLY",
    )
    assert out_ot[0]["replace_policy"] == "LOCKED"
    assert sds_ot[1]["replace_policy"] == "LOCKED"

    # Strip Face#X / FaceX leaks
    assert pipeline._strip_face_cluster_leak("FaceD街边正面感慨过去") == "街边正面感慨过去"
    assert pipeline._strip_face_cluster_leak("[Face#A] 妆后微笑正面表达") == "妆后微笑正面表达"
    assert pipeline._strip_face_cluster_leak("室内女生展示Face#B产品") == "室内女生展示产品"


def test_b2_voiceover_masks_vo_text_but_backfills_real_asr(tmp_path: Path):
    shots = [
        {"index": 1, "start_frame": 0, "end_frame": 75, "start_sec": 0.0, "end_sec": 2.5, "shot_type": "HARD_CUT", "confidence": 0.9},
    ]
    info = {"fps": 30.0, "frame_count": 75, "duration_ms": 2500, "has_audio": True}
    cues = [{"start_sec": 0.0, "end_sec": 2.4, "text": "以前过的都是什么苦日子", "speaker_id": "1"}]

    class _CaptureAdapter:
        def __init__(self):
            self.calls = []

        def complete_json(self, *, system_prompt, user_text, images, **kwargs):
            self.calls.append({"system": system_prompt, "user": user_text})
            if len(self.calls) == 1:
                return {"frameworks": [{"start_shot": 1, "end_shot": 1, "fw_class": "FW_NARRATION", "fw_subform": "FAST_PITCH", "title": "旁白段", "persona": "通用旁白", "persona_role": "GENERIC", "audio_mode": "VOICEOVER", "confidence": 0.9}]}
            return {
                "groups": [{"sg_function": "SG_HOOK", "subject_zone": "ZONE_FACE", "canonical_intent": "颜值氛围", "replace_policy": "LOCKED", "title": "完妆微笑", "shot_indices": [1], "action_tags": ["微笑"]}],
                "shot_details": [{"index": 1, "sg_function": "SG_HOOK", "subject_zone": "ZONE_FACE", "canonical_intent": "颜值氛围", "replace_policy": "LOCKED", "visual_summary": "FaceD街边完妆微笑", "vo_text": ""}],
            }

    adapter = _CaptureAdapter()
    with patch.object(pipeline, "build_overview_storyboards", return_value=[("image/jpeg", b"o")]), \
         patch.object(pipeline, "build_shot_storyboards", return_value=[("image/jpeg", b"s")]), \
         patch.object(persona_registry, "extract_shot_face_embeddings", return_value={}):
        res = pipeline.run_stage_b_structure(
            tmp_path / "v.mp4", tmp_path, info, shots,
            brand_name="三资堂", spu_name="遮瑕液", video_name="t.mp4",
            adapter=adapter, max_workers=1, preloaded_speech_cues=cues,
        )
    # B-2 MUST NOT see the voiceover text "苦日子"
    assert "苦日子" not in adapter.calls[1]["user"]
    assert "已屏蔽后期配音台词" in adapter.calls[1]["user"]
    # Real ASR vo_text IS still backfilled into the final shot
    assert "苦日子" in res.shots[0].vo_text
    # LOCKED is stripped to FREE & FaceD leak is stripped
    assert res.shots[0].replace_policy == "FREE"
    assert "FaceD" not in res.shots[0].visual_summary
    assert res.shots[0].canonical_intent == "颜值氛围"


def test_speech_three_layer_correction_and_follow_original_captions(tmp_path: Path):
    from types import SimpleNamespace
    from app.services import clip_captions
    from app.services.v1_engine import speech_cues

    # 1) Layer 1 deterministic glossary correction preserves timestamps & speakers
    raw = [
        {"start_sec": 0.0, "end_sec": 2.0, "speaker": "1", "text": "三芝堂遮暇液太好用了，山文鱼色不卡分"},
        {"start_sec": 2.0, "end_sec": 4.0, "speaker": "1", "text": "三字堂小慢腰睫毛打底高不苍英腿"},
    ]
    fixed1 = speech_cues.apply_glossary_corrections(raw)
    assert fixed1[0]["text"] == "三资堂遮瑕液太好用了，三文鱼色不卡粉"
    assert fixed1[1]["text"] == "三资堂小蛮腰睫毛打底膏不苍蝇腿"
    assert fixed1[0]["start_sec"] == 0.0 and fixed1[0]["speaker"] == "1"

    # 2) Layer 2 LLM proofreader keeps timestamps, applies valid fixes, rejects wild rewrites
    class _ProofAdapter:
        def complete_json(self, **kwargs):
            return {
                "fixes": [
                    {"i": 0, "t": "三资堂遮瑕液太好用了，三文鱼色不卡粉"},
                    {"i": 1, "t": "完全乱改的超级长废话句子完全乱改的超级长废话句子完全乱改的超级长废话句子"},
                ]
            }

    fixed2 = speech_cues.proofread_speech_cues(
        [{"start_sec": 0.0, "end_sec": 2.0, "speaker": "2", "text": "三姿堂遮暇液太好用了，三文于色不卡分"},
         {"start_sec": 2.0, "end_sec": 3.0, "speaker": "2", "text": "很服帖"}],
        brand_name="三资堂", spu_name="遮瑕膏", adapter=_ProofAdapter(),
    )
    assert len(fixed2) == 2
    assert fixed2[0]["text"] == "三资堂遮瑕液太好用了，三文鱼色不卡粉"
    assert fixed2[1]["text"] == "很服帖"  # wild rewrite rejected

    # 3) Follow-original captions: no-subtitle original skips ASS; burned-subtitle original uses style without crashing
    main_no_sub = SimpleNamespace(
        source=SimpleNamespace(id=1, work_key="dummy"),
        revision=SimpleNamespace(id=1),
        lines=[{"start_ms": 500.0, "end_ms": 2000.0, "text": "三资堂真好用", "origin": "speech", "is_speech": True}],
    )
    pos = SimpleNamespace(start_ms=0.0, end_ms=3000.0, start_frame=0, replacement=SimpleNamespace(whole=None))
    plan = SimpleNamespace(positions=[pos])

    with patch.object(clip_captions, "_framework_subtitle_spans", return_value=[(0.0, 5000.0, False, {})]):
        painted, has_cap = clip_captions.prepare(main_no_sub, plan, [], tmp_path, 1080, 1920, lambda *_: None)
        assert painted == {} and has_cap is False

    work_dir = tmp_path / "work"
    work_dir.mkdir()
    with patch.object(clip_captions, "_framework_subtitle_spans", return_value=[
        (0.0, 5000.0, True, {"position_y_ratio": 0.68, "font_size_level": "large", "text_color": "#FFE600", "outline_color": "#111111", "has_bg_box": False}),
    ]), patch.object(clip_captions, "media_path", return_value=work_dir):
        painted2, has_cap2 = clip_captions.prepare(main_no_sub, plan, [], tmp_path, 1080, 1920, lambda *_: None)
        assert painted2 == {} and has_cap2 is True
        ass_text = (tmp_path / "voice.ass").read_text(encoding="utf-8")
        assert "三资堂真好用" in ass_text
        assert "&H00E6FF&" in ass_text  # #FFE600 -> BGR 00E6FF
        assert "\\pos(540," in ass_text


    # 3. Anchor-speaker rule: heavy B-roll splicing (< 55% dominant face) MUST NOT downgrade FW_RECOMMEND
    m_fws = [{"start_shot": 1, "end_shot": 5, "fw_class": "FW_RECOMMEND", "audio_mode": "LIVE_SPEECH", "persona": "X", "persona_role": "KOL"}]
    m_shots = [{"index": i, "start_sec": float(i - 1), "end_sec": float(i)} for i in range(1, 6)]
    m_sp = {i: {"vo_text": "卖点", "speakers": ["1"]} for i in range(1, 6)}
    m_fc = {1: "Face#A", 2: "Face#B", 3: "Face#C", 4: "Face#A", 5: "Face#D"}
    kept = pipeline._enforce_bgm_and_face_invariants(m_fws, m_shots, m_sp, m_fc)
    assert kept[0]["fw_class"] == "FW_RECOMMEND"
    assert kept[0]["persona_role"] == "KOL"


def test_portrait_validation_and_cluster_voting_and_fast_pipeline(tmp_path: Path):
    import cv2
    import numpy as np

    # 1. Portrait validation rejects blank/blurry image cleanly
    blank = np.full((200, 200, 3), 120, dtype=np.uint8)
    ok, buf = cv2.imencode(".jpg", blank)
    assert ok
    res_blank = persona_registry.extract_portrait_from_bytes(bytes(buf))
    assert res_blank["ok"] is False

    # 2. FaceCluster whole-cluster voting propagates identity across same anonymous cluster
    class _P:
        name = "肖涵"
        persona_role = "CELEBRITY"
        aliases = []
        status = "active"
        face_embeddings = [[1.0, 0.0, 0.0, 0.0]]

    shots = [{"index": i, "start_frame": (i - 1) * 30, "end_frame": i * 30} for i in range(1, 5)]
    # Shots 1 & 2 strongly match 肖涵; Shot 3 is marginal (in same cluster Face#A); Shot 4 is Face#B
    embs = {
        1: [0.95, 0.1, 0.0, 0.0],
        2: [0.92, 0.15, 0.0, 0.0],
        3: [0.20, 0.95, 0.0, 0.0],
        4: [0.0, 0.0, 1.0, 0.0],
    }
    fc = {1: "Face#A", 2: "Face#A", 3: "Face#A", 4: "Face#B"}
    hits = persona_registry.match_shots_against_roster(
        [_P()], None, shots, {}, threshold=0.50, propagate_threshold=0.50,
        shot_embeddings=embs, face_clusters=fc,
    )
    assert hits[1]["name"] == "肖涵" and hits[1]["source"] == "face"
    assert hits[3]["name"] == "肖涵" and hits[3]["source"] == "face+cluster"
    assert 4 not in hits

    # 3. Stage A passes through isolated high-score hard cut without sending to VLM
    class _FakeStageA:
        def __init__(self):
            self.calls = []
        def complete_json(self, *, system_prompt, user_text, images=None, max_tokens=4096, temperature=0.05, reasoning_effort=None):
            self.calls.append({"user_text": user_text, "reasoning_effort": reasoning_effort})
            return {"kept_cuts": [], "missed_cuts": [], "filtered_cuts": [], "long_take_markers": []}

    fake_a = _FakeStageA()
    cands = [{"frame": 100, "score": 88.0}, {"frame": 200, "score": 32.0}]
    info = {"fps": 30.0, "frame_count": 300, "duration_ms": 10000, "width": 1080, "height": 1920, "has_audio": False}
    with patch.object(pipeline, "build_candidate_sheets", return_value=[]), \
         patch.object(pipeline, "build_timeline_sheets", return_value=([], [])):
        st_a = pipeline.run_stage_a_cuts(tmp_path / "d.mp4", info, cands, adapter=fake_a)
    assert 100 in st_a["cuts"]
    assert all(c["reasoning_effort"] == "minimal" for c in fake_a.calls)


def test_no_sface_fallback_when_arcface_missing(tmp_path: Path, monkeypatch):
    # Point model root to an empty folder (even if SFace were present, ArcFace is sole engine)
    monkeypatch.setenv("CLIP_FACE_MODELS", str(tmp_path))
    assert persona_registry.active_face_engine() == "none"
    assert persona_registry.face_models_available() is False
    health = persona_registry.check_arcface_health()
    assert health["ok"] is False

    # Portrait upload strictly rejects with clear ArcFace error
    res = persona_registry.extract_portrait_from_bytes(b"fake")
    assert res["ok"] is False
    assert "ArcFace" in res["reason"]

    # Pipeline shot embedding skips cleanly (no crash), and ASR alias matching still works
    shots = [{"index": 1, "start_frame": 0, "end_frame": 30, "start_sec": 0.0, "end_sec": 1.0}]
    assert persona_registry.extract_shot_face_embeddings(tmp_path / "missing.mp4", shots) == {}

    class _P:
        name = "毛林林"
        persona_role = "CELEBRITY"
        status = "active"
        face_embeddings = []

    hits = persona_registry.match_shots_against_roster(
        [_P()], None, shots, {1: {"vo_text": "大家好我是毛林林", "speakers": ["1"]}},
    )
    # Layer 4 (asr_name) removed per spec: no match without face/voice evidence
    assert hits == {}




