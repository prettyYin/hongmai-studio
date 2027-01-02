"""Tests for 0-token roster voiceprint matching, anchor-speaker rule, and Face#X sanitization."""
from __future__ import annotations

from types import SimpleNamespace

import numpy as np

from app.services.v1_engine import persona_registry, pipeline


def _make_fw(start_shot: int, end_shot: int, fw_class: str = "FW_NARRATION", **extra):
    base = {
        "start_shot": start_shot,
        "end_shot": end_shot,
        "fw_class": fw_class,
        "fw_subform": "LISTICLE" if fw_class == "FW_NARRATION" else "ENDORSE",
        "title": "测试框架",
        "persona": "通用旁白" if fw_class == "FW_NARRATION" else "出镜达人",
        "persona_role": "GENERIC" if fw_class == "FW_NARRATION" else "KOC",
        "audio_mode": "VOICEOVER" if fw_class == "FW_NARRATION" else "LIVE_SPEECH",
        "confidence": 0.85,
        "reasons": [],
        "doubts": [],
    }
    base.update(extra)
    return base


def test_strip_face_cluster_leak_handles_anonymous_prefix():
    assert pipeline._strip_face_cluster_leak("匿名人脸 Face#L（素人主讲）") == "素人主讲"
    assert pipeline._strip_face_cluster_leak("Face#L新手无手法眼下遮瑕实操教学") == "新手无手法眼下遮瑕实操教学"
    assert pipeline._strip_face_cluster_leak("[Face:Face#A] 展示") == "展示"


def test_voiceprint_hit_promotes_narration_to_recommend_and_binds_persona():
    roster = [SimpleNamespace(name="何泓姗", persona_role="CELEBRITY", status="active")]
    voice_hits = {
        "2": {"name": "何泓姗", "persona_role": "CELEBRITY", "score": 0.94, "source": "voiceprint", "status": "active"}
    }
    speech_by_shot = {ix: {"speakers": ["2"], "vo_text": "无粉遮瑕"} for ix in range(1, 6)}
    fws = [_make_fw(1, 5, "FW_NARRATION")]
    out = pipeline._apply_roster_authority(
        fws, roster, {}, speaker_voice_hits=voice_hits, speech_by_shot=speech_by_shot
    )
    assert out[0]["fw_class"] == "FW_RECOMMEND"
    assert out[0]["persona"] == "何泓姗"
    assert out[0]["persona_role"] == "CELEBRITY"
    assert out[0]["audio_mode"] == "LIVE_SPEECH"
    assert any("声纹命中" in r for r in out[0]["reasons"])


def test_voiceprint_hit_preserves_protected_classes():
    roster = [SimpleNamespace(name="肖涵", persona_role="CELEBRITY", status="expired")]
    voice_hits = {
        "1": {"name": "肖涵", "persona_role": "CELEBRITY", "score": 0.91, "source": "voiceprint", "status": "expired"}
    }
    speech_by_shot = {1: {"speakers": ["1"], "vo_text": "你们看我这黑眼圈"}}
    for protected in ("FW_ONE_TAKE", "FW_DRAMA"):
        out = pipeline._apply_roster_authority(
            [_make_fw(1, 1, protected)], roster, {}, speaker_voice_hits=voice_hits, speech_by_shot=speech_by_shot
        )
        assert out[0]["fw_class"] == protected
        assert out[0]["persona"] == "肖涵"
        assert out[0]["persona_role"] == "CELEBRITY"
        assert any("授权已到期" in d for d in out[0]["doubts"])
    # FW_INTERVIEW features rotating passersby and must keep its original persona
    out_iv = pipeline._apply_roster_authority(
        [_make_fw(1, 1, "FW_INTERVIEW")], roster, {}, speaker_voice_hits=voice_hits, speech_by_shot=speech_by_shot
    )
    assert out_iv[0]["fw_class"] == "FW_INTERVIEW"
    assert out_iv[0]["persona"] == "出镜达人"


def test_no_mechanical_face_ratio_downgrade_but_silent_still_converts():
    shots = [{"index": i, "start_sec": (i - 1) * 2.0, "end_sec": i * 2.0} for i in range(1, 7)]
    speech = {i: {"vo_text": "实操讲解", "speakers": ["2"]} for i in range(1, 7)}
    # 4 unique faces across 6 shots -> dominant_ratio = 2/6 = 33% (< 55%)
    face_clusters = {1: "Face#A", 2: "Face#B", 3: "Face#C", 4: "Face#D", 5: "Face#A", 6: "Face#B"}
    fws = [_make_fw(1, 6, "FW_RECOMMEND")]
    out = pipeline._enforce_bgm_and_face_invariants(fws, shots, speech, face_clusters)
    assert out[0]["fw_class"] == "FW_RECOMMEND"

    silent_speech = {i: {"vo_text": "", "speakers": []} for i in range(1, 4)}
    out_silent = pipeline._enforce_bgm_and_face_invariants([_make_fw(1, 3, "FW_NARRATION")], shots[:3], silent_speech, {})
    assert out_silent[0]["fw_class"] == "FW_ONE_TAKE"


def test_trailing_silent_long_shot_splits_from_narration():
    shots = [
        {"index": 1, "start_sec": 0.0, "end_sec": 3.0},
        {"index": 2, "start_sec": 3.0, "end_sec": 6.0},
        {"index": 3, "start_sec": 6.0, "end_sec": 21.0},  # 15s pure silent outro
    ]
    speech = {
        1: {"vo_text": "痛点", "speakers": ["3"]},
        2: {"vo_text": "卖点", "speakers": ["3"]},
        3: {"vo_text": "", "speakers": []},
    }
    face_clusters = {1: "Face#A", 2: "Face#B", 3: "Face#A"}
    # Even if f_last matches an earlier face OR is None, wait: check None case
    fws = [_make_fw(1, 3, "FW_NARRATION")]
    out_none = pipeline._split_opening_or_ending_one_take(fws, shots, speech, {1: "Face#A", 2: "Face#B"}, min_sec=8.0)
    assert len(out_none) == 2
    assert out_none[1]["fw_class"] == "FW_ONE_TAKE"
    assert out_none[1]["start_shot"] == 3
    assert out_none[1]["end_shot"] == 3


def test_trim_active_speech_strips_silence():
    sr = persona_registry.VOICE_SAMPLE_RATE
    silence = np.zeros(sr, dtype=np.float32)
    t = np.linspace(0, 3.0, sr * 3, endpoint=False, dtype=np.float32)
    tone = (0.3 * np.sin(2 * np.pi * 220 * t)).astype(np.float32)
    trimmed = persona_registry._trim_active_speech(np.concatenate([silence, tone, silence]), max_sec=10.0)
    active_sec = trimmed.size / float(sr)
    assert 2.8 <= active_sec <= 3.5
