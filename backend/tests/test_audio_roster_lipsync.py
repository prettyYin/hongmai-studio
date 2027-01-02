"""Regression tests for identity falsification, local lip motion, v4 acoustic alignment,
BGM lyric suppression, and Stage B2 visual missing-phrase recovery."""
from __future__ import annotations

from pathlib import Path
from types import SimpleNamespace

import numpy as np

from app.services import clip_remix
from app.services.v1_engine import lip_motion, persona_registry, pipeline, speech_cues


def _make_synth_face_112(mouth_open_px: int, brightness: float = 140.0) -> np.ndarray:
    """Create a synthetic 112x112 aligned face image with controllable mouth opening height."""
    img = np.full((112, 112, 3), brightness, dtype=np.uint8)
    # Subtle static eyes/brows so upper face stays calm
    img[42:48, 36:48] = 60
    img[42:48, 64:76] = 60
    # Draw mouth centered at y=92, x=41..71 (canonical mouth corners)
    half_h = max(1, int(mouth_open_px) // 2)
    y1 = max(78, 92 - half_h)
    y2 = min(109, 92 + half_h + (mouth_open_px % 2))
    img[y1:y2, 41:71] = 25
    return img


def _make_pcm_vocal_plus_silence(
    vocal_sec: float = 2.0,
    silence_sec: float = 0.45,
    *,
    leading_silence_sec: float = 0.0,
    sr: int = 16000,
    add_low_freq_bgm: bool = True,
) -> np.ndarray:
    """Synthesize 16kHz float32 PCM: optional leading silence + 600/1200Hz voice + trailing silence."""
    parts: list[np.ndarray] = []
    if leading_silence_sec > 0:
        parts.append(np.zeros(int(sr * leading_silence_sec), dtype=np.float32))
    t_v = np.arange(int(sr * vocal_sec), dtype=np.float32) / float(sr)
    vocal = 0.35 * np.sin(2.0 * np.pi * 600.0 * t_v) + 0.25 * np.sin(2.0 * np.pi * 1200.0 * t_v)
    parts.append(vocal.astype(np.float32))
    if silence_sec > 0:
        parts.append(np.zeros(int(sr * silence_sec), dtype=np.float32))
    pcm = np.concatenate(parts)
    if add_low_freq_bgm:
        # 80Hz low-frequency BGM hum should be suppressed by the 300-3400Hz vocal bandpass
        t_all = np.arange(pcm.size, dtype=np.float32) / float(sr)
        pcm = (pcm + 0.22 * np.sin(2.0 * np.pi * 80.0 * t_all)).astype(np.float32)
    return pcm


def test_roster_bidirectional_falsification_and_no_asr_name():
    roster = [
        SimpleNamespace(
            name="何泓姗",
            persona_role="CELEBRITY",
            status="active",
            face_embeddings=[[1.0, 0.0, 0.0, 0.0]],
            voice_embeddings=[[1.0, 0.0, 0.0, 0.0]],
        )
    ]
    shots = [
        {"index": i, "start_frame": (i - 1) * 60, "end_frame": i * 60, "start_sec": (i - 1) * 2.0, "end_sec": i * 2.0}
        for i in range(22, 36)
    ]
    speech_by_shot = {
        i: {"vo_text": "现在三资堂携手明星何泓姗送来冬日福利", "speakers": ["1"], "cues": []}
        for i in range(22, 36)
    }
    # 1. Layer 4 (asr_name) is completely removed
    hits = persona_registry.match_shots_against_roster(roster, None, shots, speech_by_shot, shot_embeddings={})
    assert hits == {}

    # 2. Bidirectional falsification rejects VLM claim when face < 0.35 and voice < 0.55
    verdict = persona_registry.verify_roster_claim(
        roster,
        "何泓姗",
        face_hits={},
        speaker_voice_hits={},
        start_shot=22,
        end_shot=35,
        speech_by_shot=speech_by_shot,
        raw_face_max_by_name={"何泓姗": 0.16},
        raw_voice_max_by_name={"何泓姗": 0.22},
    )
    assert verdict["verified"] is False
    assert verdict["rejected"] is True
    assert "双向证伪" in verdict["reason"]

    # 3. _apply_roster_authority clears persona and downgrades FW_RECOMMEND -> FW_NARRATION
    shot_embs = {28: [0.16, 0.987, 0.0, 0.0]}
    raw_voice_by_spk = {"1": {"何泓姗": 0.22}}
    fws = [
        {
            "start_shot": 22,
            "end_shot": 35,
            "fw_class": "FW_RECOMMEND",
            "fw_subform": "ENDORSE",
            "title": "何泓姗重申直播间福利",
            "persona": "何泓姗",
            "persona_role": "CELEBRITY",
            "audio_mode": "LIVE_SPEECH",
            "confidence": 0.88,
            "reasons": [],
            "doubts": [],
        }
    ]
    out = pipeline._apply_roster_authority(
        fws,
        roster,
        {},
        speaker_voice_hits={},
        speech_by_shot=speech_by_shot,
        shot_embeddings=shot_embs,
        raw_voice_scores_by_speaker=raw_voice_by_spk,
        shots_input=shots,
        lip_motion_by_shot={i: {"status": "SILENT_FACE"} for i in range(22, 36)},
    )
    assert out[0]["persona"] == "通用旁白"
    assert out[0]["persona_role"] == "GENERIC"
    assert out[0]["fw_class"] == "FW_NARRATION"
    assert out[0]["fw_subform"] == "LISTICLE"
    assert out[0]["audio_mode"] == "VOICEOVER"
    assert "何泓姗" not in out[0]["title"]
    assert any("双向证伪" in r for r in out[0]["reasons"])


def test_lip_motion_l1_and_l3_guardrails():
    # Static mouth sequence -> SILENT_FACE
    silent_seq = [_make_synth_face_112(2, brightness=140.0 + (i % 2) * 3.0) for i in range(6)]
    s_res = lip_motion.analyze_aligned_mouth_sequence(silent_seq)
    assert s_res["status"] == "SILENT_FACE"

    # Oscillating mouth sequence -> ACTIVE
    active_seq = [_make_synth_face_112(2 if i % 2 == 0 else 12) for i in range(6)]
    a_res = lip_motion.analyze_aligned_mouth_sequence(active_seq)
    assert a_res["status"] == "ACTIVE"
    assert a_res["mar_std"] >= 0.045

    # L1 guardrail: SILENT_FACE shot must NOT be LOCKED and hallucinated "对口型" is cleaned
    shots = [
        {"index": 9, "start_sec": 32.5, "end_sec": 34.0},
        {"index": 10, "start_sec": 34.0, "end_sec": 35.4},
    ]
    details = {
        9: {"index": 9, "sg_function": "SG_DEMO", "subject_zone": "ZONE_ARM", "replace_policy": "FREE", "visual_summary": "涂抹手臂"},
        10: {"index": 10, "sg_function": "SG_TRUST", "subject_zone": "ZONE_FACE", "replace_policy": "LOCKED", "visual_summary": "女生正面指脸对口型分享"},
    }
    groups = [
        {"sg_function": "SG_TRUST", "subject_zone": "ZONE_FACE", "replace_policy": "LOCKED", "shot_indices": [10]},
    ]
    lip_map = {
        9: {"status": "NO_FACE", "mar_std": 0.0, "lip_diff": 0.0, "face_frames": 0},
        10: {"status": "SILENT_FACE", "mar_std": 0.012, "lip_diff": 2.4, "face_frames": 6},
    }
    out_g = pipeline._enforce_l2_group_boundaries(
        groups, shots, {}, details, fw_class="FW_RECOMMEND", audio_mode="LIVE_SPEECH", lip_motion_by_shot=lip_map,
    )
    assert out_g[0]["replace_policy"] == "FREE"
    assert details[10]["replace_policy"] == "FREE"
    assert "对口型" not in details[10]["visual_summary"]

    # L3 guardrail: non-roster FW_RECOMMEND with < 25% ACTIVE duration downgrades to FW_NARRATION
    l3_shots = [
        {"index": 1, "start_sec": 0.0, "end_sec": 9.0},
        {"index": 2, "start_sec": 9.0, "end_sec": 10.0},
    ]
    l3_fws = [{
        "start_shot": 1, "end_shot": 2,
        "fw_class": "FW_RECOMMEND", "fw_subform": "TUTORIAL",
        "persona": "出镜达人", "persona_role": "KOC", "audio_mode": "LIVE_SPEECH",
        "title": "教程", "confidence": 0.8, "reasons": [], "doubts": [],
    }]
    l3_lip = {
        1: {"status": "SILENT_FACE"},
        2: {"status": "ACTIVE"},  # 1s / 10s = 10% < 25%
    }
    out_l3 = pipeline._apply_roster_authority(
        l3_fws, [], {}, shots_input=l3_shots, lip_motion_by_shot=l3_lip,
    )
    assert out_l3[0]["fw_class"] == "FW_NARRATION"
    assert out_l3[0]["persona"] == "通用旁白"


def test_universal_sticker_filter_burst_windows_and_dual_lip_gate():
    # Static small avatar sticker at any position is filtered out
    frozen_face = _make_synth_face_112(4, brightness=150.0)
    assert lip_motion.is_static_avatar_sticker(
        [frozen_face.copy() for _ in range(4)],
        [(0.12, 0.14, 0.11, 0.08)] * 4,
    ) is True
    # Normal moving/larger face is NOT treated as a sticker
    assert lip_motion.is_static_avatar_sticker(
        [frozen_face.copy() for _ in range(4)],
        [(0.20, 0.25, 0.35, 0.30)] * 4,
    ) is False

    # Long shot (>3s) gets 3 burst windows with ~0.15s intra-burst spacing
    windows = lip_motion._sample_burst_windows(0, 300, 10.0, fps=30.0)
    assert len(windows) == 3
    for w in windows:
        assert len(w) == 5
        assert all(1 <= (w[i + 1] - w[i]) <= 6 for i in range(len(w) - 1))

    # Heavy B-roll KOL recommendation (70% NO_FACE, 20% ACTIVE, 10% SILENT_FACE) stays FW_RECOMMEND
    broll_shots = [
        {"index": 1, "start_sec": 0.0, "end_sec": 28.0},   # NO_FACE macro/B-roll
        {"index": 2, "start_sec": 28.0, "end_sec": 36.0},  # ACTIVE 8s
        {"index": 3, "start_sec": 36.0, "end_sec": 40.0},  # SILENT_FACE 4s
    ]
    broll_fws = [{
        "start_shot": 1, "end_shot": 3,
        "fw_class": "FW_RECOMMEND", "fw_subform": "TUTORIAL",
        "persona": "出镜达人", "persona_role": "KOC", "audio_mode": "LIVE_SPEECH",
        "title": "教程", "confidence": 0.9, "reasons": [], "doubts": [],
    }]
    broll_lip = {
        1: {"status": "NO_FACE"},
        2: {"status": "ACTIVE"},
        3: {"status": "SILENT_FACE"},
    }
    out_broll = pipeline._apply_roster_authority(
        broll_fws, [], {}, shots_input=broll_shots, lip_motion_by_shot=broll_lip,
    )
    assert out_broll[0]["fw_class"] == "FW_RECOMMEND"
    assert out_broll[0]["persona"] == "出镜达人"

    # Long voiceover montage with one stray 1.5s talking shot is still downgraded to FW_NARRATION
    stray_shots = [
        {"index": 1, "start_sec": 0.0, "end_sec": 43.5},   # NO_FACE
        {"index": 2, "start_sec": 43.5, "end_sec": 45.0},  # ACTIVE 1.5s (< 2.5s floor)
    ]
    stray_fws = [{
        "start_shot": 1, "end_shot": 2,
        "fw_class": "FW_RECOMMEND", "fw_subform": "ENDORSE",
        "persona": "出镜达人", "persona_role": "KOC", "audio_mode": "LIVE_SPEECH",
        "title": "混剪", "confidence": 0.8, "reasons": [], "doubts": [],
    }]
    stray_lip = {
        1: {"status": "NO_FACE"},
        2: {"status": "ACTIVE"},
    }
    out_stray = pipeline._apply_roster_authority(
        stray_fws, [], {}, shots_input=stray_shots, lip_motion_by_shot=stray_lip,
    )
    assert out_stray[0]["fw_class"] == "FW_NARRATION"
    assert out_stray[0]["persona"] == "通用旁白"


def test_acoustic_endpoint_tightening_trailing_lag_le_010s():
    pcm = _make_pcm_vocal_plus_silence(vocal_sec=2.0, silence_sec=0.45, leading_silence_sec=0.20, add_low_freq_bgm=True)
    raw = [{"start_sec": 0.0, "end_sec": 2.65, "text": "测试声学尾音收缩", "speaker": "1"}]
    tightened = speech_cues.tighten_cue_boundaries_with_audio(raw, pcm16k=pcm)
    assert len(tightened) == 1
    # Real voice is [0.20, 2.20]; trailing lag must be <= 0.10s and leading silence trimmed
    assert tightened[0]["end_sec"] <= 2.30
    assert tightened[0]["end_sec"] >= 2.18
    assert tightened[0]["start_sec"] >= 0.12

    # Direct spec scenario: 2.0s active + 0.45s silence, ASR [0.0, 2.45] -> end_sec <= 2.10
    pcm2 = _make_pcm_vocal_plus_silence(vocal_sec=2.0, silence_sec=0.45, add_low_freq_bgm=True)
    t2 = speech_cues.tighten_cue_boundaries_with_audio(
        [{"start_sec": 0.0, "end_sec": 2.45, "text": "尾音收缩", "speaker": "1"}],
        pcm16k=pcm2,
    )
    assert t2[0]["end_sec"] <= 2.10


def test_speaker_consistency_anchoring_across_cut():
    shots = [
        {"index": 84, "start_sec": 174.13, "end_sec": 176.07},
        {"index": 85, "start_sec": 176.07, "end_sec": 182.00},
    ]
    cues = [
        {"start_sec": 174.36, "end_sec": 175.28, "speaker": "5", "text": "纠结美美的姐妹"},
        # Straddles 176.07 with 0.79s on 84 vs 0.85s on 85, but speaker=5 matches shot 84!
        {"start_sec": 175.28, "end_sec": 176.92, "speaker": "5", "text": "可以先用它试试"},
        {"start_sec": 176.92, "end_sec": 181.50, "speaker": "6", "text": "还有全新升级的红山茶护理全家福"},
    ]
    by_shot = speech_cues.assign_speech_to_shots(shots, cues)
    assert "可以先用它试试" in by_shot[84]["vo_text"]
    assert "可以先用它试试" not in by_shot[85]["vo_text"]

    # align_cues_to_shots snaps the boundary so downstream speech_owner() also assigns to shot 84
    class _KeepWholeAdapter:
        def complete_json(self, **kwargs):
            return {"splits": [{"id": 0, "parts": ["可以先用它试试"]}]}

    aligned = speech_cues.align_cues_to_shots(cues, shots, adapter=_KeepWholeAdapter())
    aligned_by_shot = speech_cues.assign_speech_to_shots(shots, aligned)
    assert "可以先用它试试" in aligned_by_shot[84]["vo_text"]
    assert "可以先用它试试" not in aligned_by_shot[85]["vo_text"]
    c_target = next(c for c in aligned if "可以先用它试试" in c["text"])
    assert c_target["end_sec"] <= 176.07


def test_glued_cue_split_across_hard_cut_without_words():
    shots = [
        {"index": 53, "start_sec": 110.83, "end_sec": 112.07},
        {"index": 54, "start_sec": 112.07, "end_sec": 113.33},
    ]
    cues = [
        {"start_sec": 111.36, "end_sec": 112.80, "speaker": "2", "text": "来来里边请你们"},
        {"start_sec": 112.80, "end_sec": 113.48, "speaker": "2", "text": "来就来吧"},
    ]
    # Build relative 4s synthetic PCM shifted by offset via align test with shots shifted to 0..3
    shots_rel = [
        {"index": 53, "start_sec": 0.0, "end_sec": 1.24},
        {"index": 54, "start_sec": 1.24, "end_sec": 2.50},
    ]
    cues_rel = [
        {"start_sec": 0.53, "end_sec": 1.97, "speaker": "2", "text": "来来里边请你们"},
        {"start_sec": 1.97, "end_sec": 2.65, "speaker": "2", "text": "来就来吧"},
        {"start_sec": 2.65, "end_sec": 3.40, "speaker": "2", "text": "还带什么东西啊"},
    ]
    sr = 16000
    t = np.arange(int(sr * 3.6), dtype=np.float32) / float(sr)
    voice = 0.3 * np.sin(2 * np.pi * 700.0 * t)
    # Create clear silence valley around cut 1.24s ([1.18, 1.32])
    env = np.ones_like(t)
    env[: int(sr * 0.50)] = 0.0
    env[int(sr * 1.18) : int(sr * 1.32)] = 0.0
    env[int(sr * 3.40) :] = 0.0
    pcm = (voice * env).astype(np.float32)

    class _SplitGluedAdapter:
        def complete_json(self, **kwargs):
            return {"splits": [{"id": 0, "parts": ["来来里边请", "你们"]}]}

    aligned = speech_cues.align_cues_to_shots(cues_rel, shots_rel, adapter=_SplitGluedAdapter(), pcm16k=pcm)
    by_shot = speech_cues.assign_speech_to_shots(shots_rel, aligned)
    assert by_shot[53]["vo_text"] == "来来里边请"
    assert by_shot[54]["vo_text"] == "你们来就来吧"


def test_bgm_only_clear_and_isolated_lyric_suppression(tmp_path: Path):
    shots = [
        {"index": 1, "start_sec": 0.0, "end_sec": 10.0},
        {"index": 2, "start_sec": 10.0, "end_sec": 30.0},  # 20s long shot with 1.5s lyric
        {"index": 3, "start_sec": 30.0, "end_sec": 50.0},  # 20s long shot with promo cue (keep!)
    ]
    cues = [
        {"start_sec": 1.0, "end_sec": 8.0, "speaker": "1", "text": "姐妹们听我说这款真的好用"},
        {"start_sec": 22.0, "end_sec": 23.5, "speaker": "5", "text": "谁在乎谁主"},
        {"start_sec": 40.0, "end_sec": 41.2, "speaker": "9", "text": "三资堂买一送一"},
    ]
    # 1. Isolated lyric on S2 is suppressed; promo cue on S3 is preserved
    updated, cleared = speech_cues.suppress_bgm_and_isolated_lyrics(shots, cues, frameworks=[])
    assert 2 in cleared
    assert 3 not in cleared
    assert updated[1].get("suppressed_bgm") is True
    assert not updated[2].get("suppressed_bgm")
    by_shot = speech_cues.assign_speech_to_shots(shots, updated)
    assert by_shot[2]["vo_text"] == ""
    assert "三资堂买一送一" in by_shot[3]["vo_text"]

    # 2. BGM_ONLY framework clears all cues inside it
    fws_bgm = [{"start_shot": 3, "end_shot": 3, "audio_mode": "BGM_ONLY"}]
    updated2, cleared2 = speech_cues.suppress_bgm_and_isolated_lyrics(shots, updated, frameworks=fws_bgm, work_dir=tmp_path)
    assert 3 in cleared2
    assert updated2[2].get("suppressed_bgm") is True

    # 3. clip_remix._load_v1_lines skips suppressed_bgm cues
    fake_source = SimpleNamespace(id=1, work_key="w", stream_info={"fps": 30.0})
    fake_rev = SimpleNamespace(id=1)
    from unittest.mock import patch

    with patch("app.services.clip_remix.media_path", return_value=tmp_path):
        lines = clip_remix._load_v1_lines(None, fake_source, fake_rev)
    assert len(lines) == 1
    assert "姐妹们听我说" in lines[0]["text"]


def test_visual_missing_phrases_recovery_and_dedup(tmp_path: Path):
    shots = [
        {"index": 84, "start_sec": 174.13, "end_sec": 176.07},
        {"index": 85, "start_sec": 176.07, "end_sec": 182.00},
    ]
    cues = [
        {"start_sec": 174.36, "end_sec": 176.00, "speaker": "5", "text": "纠结美美的姐妹，可以先用它试试"},
        {"start_sec": 176.92, "end_sec": 180.50, "speaker": "6", "text": "还有全新升级的红山茶护理全家福"},
    ]
    missing = [
        {"shot": 85, "position": "head", "text": "幸好没买早"},
        # Duplicate of shot 84 (adjacent) -> MUST be rejected
        {"shot": 85, "position": "head", "text": "可以先用它试试"},
        # Duplicate of shot 85 (current) -> MUST be rejected
        {"shot": 85, "position": "tail", "text": "红山茶护理全家福"},
    ]
    updated, added = speech_cues.apply_missing_phrases_to_cues(shots, cues, missing, work_dir=tmp_path)
    assert added == 1
    recovered = [c for c in updated if c.get("origin") == "screen_recovered"]
    assert len(recovered) == 1
    assert recovered[0]["text"] == "幸好没买早"
    by_shot = speech_cues.assign_speech_to_shots(shots, updated)
    assert "幸好没买早" in by_shot[85]["vo_text"]
    assert by_shot[85]["vo_text"].startswith("幸好没买早")


def test_face_speaker_propagation_allows_2_active_celeb_with_4_silent_models_no_voice():
    from types import SimpleNamespace

    celeb_vec = [1.0, 0.0, 0.0, 0.0]
    other_vec = [0.0, 1.0, 0.0, 0.0]
    roster = [SimpleNamespace(name="星A", persona_role="CELEBRITY", face_embeddings=[celeb_vec], voice_embeddings=[], status="active")]
    # 20 shots under Speaker 1: 2 ACTIVE celeb + 4 SILENT_FACE models + 14 NO_FACE macro
    shots = [{"index": i, "start_sec": float((i - 1) * 2), "end_sec": float(i * 2)} for i in range(1, 21)]
    speech_by_shot = {i: {"speakers": ["1"], "vo_text": "讲解"} for i in range(1, 21)}
    shot_embs = {1: celeb_vec, 10: celeb_vec, 3: other_vec, 5: other_vec, 7: other_vec, 12: other_vec}
    lip_map = {i: {"status": "NO_FACE"} for i in range(1, 21)}
    lip_map[1] = {"status": "ACTIVE"}
    lip_map[10] = {"status": "ACTIVE"}
    for m in (3, 5, 7, 12):
        lip_map[m] = {"status": "SILENT_FACE"}

    hits = persona_registry.match_shots_against_roster(
        roster, None, shots, speech_by_shot,
        shot_embeddings=shot_embs, lip_motion_by_shot=lip_map,
    )
    assert hits[1]["source"] == "face" and hits[10]["source"] == "face"
    # Propagated to all 14 NO_FACE macro shots
    for macro_ix in (2, 4, 6, 8, 9, 11, 13, 14, 15, 16, 17, 18, 19, 20):
        assert hits[macro_ix]["name"] == "星A"
        assert hits[macro_ix]["source"] == "face+speaker"
    # Never overwrites the 4 silent model shots
    for model_ix in (3, 5, 7, 12):
        assert model_ix not in hits


def test_face_speaker_propagation_blocks_single_cameo_and_cross_segment_leak():
    from types import SimpleNamespace

    celeb_vec = [1.0, 0.0, 0.0, 0.0]
    other_vec = [0.0, 1.0, 0.0, 0.0]
    roster = [SimpleNamespace(name="何泓姗", persona_role="CELEBRITY", face_embeddings=[celeb_vec], voice_embeddings=[], status="active")]
    # S01..S05 Speaker 1 (silent) | S06..S07 Speaker 2 (drama) | S08..S22 Speaker 1 (32s, only S20 5s celeb ACTIVE)
    shots = [{"index": i, "start_sec": float((i - 1) * 2), "end_sec": float(i * 2)} for i in range(1, 23)]
    shots[19] = {"index": 20, "start_sec": 38.0, "end_sec": 43.0}  # 5s cameo inside 33s run (~15% < 30%)
    speech_by_shot = {}
    for i in range(1, 23):
        spk = "2" if i in (6, 7) else "1"
        speech_by_shot[i] = {"speakers": [spk], "vo_text": "配音"}
    shot_embs = {2: other_vec, 5: other_vec, 9: other_vec, 20: celeb_vec}
    lip_map = {i: {"status": "NO_FACE"} for i in range(1, 23)}
    lip_map[2] = {"status": "SILENT_FACE"}
    lip_map[5] = {"status": "SILENT_FACE"}
    lip_map[9] = {"status": "SILENT_FACE"}
    lip_map[20] = {"status": "ACTIVE"}

    hits = persona_registry.match_shots_against_roster(
        roster, None, shots, speech_by_shot,
        shot_embeddings=shot_embs, lip_motion_by_shot=lip_map,
    )
    assert hits.get(20, {}).get("source") == "face"
    # Zero leak to F1 [1..5] or F3 macro shots [8..19, 21..22]
    assert set(hits.keys()) == {20}


def test_face_speaker_propagation_vetoes_voiceprint_mismatch():
    from types import SimpleNamespace

    celeb_vec = [1.0, 0.0, 0.0, 0.0]
    roster = [SimpleNamespace(name="何泓姗", persona_role="CELEBRITY", face_embeddings=[celeb_vec], voice_embeddings=[[0.5, 0.5]], status="active")]
    shots = [{"index": i, "start_sec": float((i - 1) * 2), "end_sec": float(i * 2)} for i in range(1, 7)]
    speech_by_shot = {i: {"speakers": ["1"], "vo_text": "配音"} for i in range(1, 7)}
    shot_embs = {1: celeb_vec, 4: celeb_vec}
    lip_map = {i: {"status": "ACTIVE" if i in (1, 4) else "NO_FACE"} for i in range(1, 7)}

    hits = persona_registry.match_shots_against_roster(
        roster, None, shots, speech_by_shot,
        shot_embeddings=shot_embs, lip_motion_by_shot=lip_map,
        raw_voice_scores_by_speaker={"1": {"何泓姗": 0.28}},
    )
    assert hits[1]["source"] == "face" and hits[4]["source"] == "face"
    # Voiceprint mismatch (<0.50) blocks propagation to macro shots 2, 3, 5, 6
    assert set(hits.keys()) == {1, 4}


def test_interview_framework_never_overwritten_by_roster_persona():
    from types import SimpleNamespace

    roster = [SimpleNamespace(name="肖涵", persona_role="CELEBRITY", face_embeddings=[], voice_embeddings=[], status="active")]
    fws = [{
        "start_shot": 34, "end_shot": 44,
        "fw_class": "FW_INTERVIEW", "fw_subform": "STREET_QA",
        "persona": "街头路人", "persona_role": "UGC", "audio_mode": "LIVE_SPEECH",
        "title": "街头口碑", "confidence": 0.9, "reasons": [], "doubts": [],
    }]
    spk_map = {i: {"speakers": ["2"], "vo_text": "好用"} for i in range(34, 45)}
    voice_hits = {"2": {"name": "肖涵", "persona_role": "CELEBRITY", "score": 0.83, "source": "voiceprint", "status": "active"}}
    face_hits = {i: dict(voice_hits["2"]) for i in range(34, 45)}
    out = pipeline._apply_roster_authority(
        fws, roster, face_hits,
        speaker_voice_hits=voice_hits, speech_by_shot=spk_map,
    )
    assert out[0]["fw_class"] == "FW_INTERVIEW"
    assert out[0]["persona"] == "街头路人"
    assert out[0]["persona_role"] == "UGC"


def test_burst_window_oscillation_filter_and_aggregation():
    # Pure oscillation hysteresis: jitter -> 0, monotonic open -> 0, open-close -> 1, open-close-open -> >=2
    assert lip_motion._count_mar_oscillations([0.10, 0.11, 0.105, 0.12, 0.11]) == 0
    assert lip_motion._count_mar_oscillations([0.10, 0.13, 0.16, 0.19, 0.22]) == 0
    assert lip_motion._count_mar_oscillations([0.10, 0.16, 0.20, 0.15, 0.11]) == 1
    assert lip_motion._count_mar_oscillations([0.10, 0.18, 0.11, 0.19, 0.12]) >= 2

    # Long shot (>3s) samples 5 frames per burst window across 3 windows
    wins = lip_motion._sample_burst_windows(0, 600, 10.0, fps=60.0)
    assert len(wins) == 3
    assert all(len(w) == 5 for w in wins)

    # 1 monotonic active burst (oscillations=0 or 1) + 2 silent bursts -> SILENT_FACE
    mono_res = lip_motion.aggregate_burst_window_results(
        [
            {"status": "SILENT_FACE", "mar_std": 0.014, "lip_diff": 3.0, "face_frames": 5, "oscillations": 0},
            {"status": "SILENT_FACE", "mar_std": 0.0, "lip_diff": 5.9, "face_frames": 5, "oscillations": 0},
            {"status": "ACTIVE", "mar_std": 0.059, "lip_diff": 14.2, "face_frames": 5, "oscillations": 0},
        ],
        total_windows=3,
    )
    assert mono_res["status"] == "SILENT_FACE"

    # 1 active burst with only 1 reversal (single open-close) -> still SILENT_FACE
    one_rev = lip_motion.aggregate_burst_window_results(
        [
            {"status": "SILENT_FACE", "mar_std": 0.01, "lip_diff": 2.0, "face_frames": 5, "oscillations": 0},
            {"status": "ACTIVE", "mar_std": 0.06, "lip_diff": 15.0, "face_frames": 5, "oscillations": 1},
            {"status": "SILENT_FACE", "mar_std": 0.01, "lip_diff": 2.0, "face_frames": 5, "oscillations": 0},
        ],
        total_windows=3,
    )
    assert one_rev["status"] == "SILENT_FACE"

    # 2 active bursts -> ACTIVE
    two_act = lip_motion.aggregate_burst_window_results(
        [
            {"status": "ACTIVE", "mar_std": 0.046, "lip_diff": 10.0, "face_frames": 5, "oscillations": 1},
            {"status": "SILENT_FACE", "mar_std": 0.01, "lip_diff": 2.0, "face_frames": 5, "oscillations": 0},
            {"status": "ACTIVE", "mar_std": 0.052, "lip_diff": 11.0, "face_frames": 5, "oscillations": 1},
        ],
        total_windows=3,
    )
    assert two_act["status"] == "ACTIVE"

    # 1 active burst with oscillations >= 2 and mar_std >= 0.05 -> ACTIVE
    osc_act = lip_motion.aggregate_burst_window_results(
        [
            {"status": "SILENT_FACE", "mar_std": 0.01, "lip_diff": 2.0, "face_frames": 5, "oscillations": 0},
            {"status": "ACTIVE", "mar_std": 0.055, "lip_diff": 12.0, "face_frames": 5, "oscillations": 2},
            {"status": "SILENT_FACE", "mar_std": 0.01, "lip_diff": 2.0, "face_frames": 5, "oscillations": 0},
        ],
        total_windows=3,
    )
    assert osc_act["status"] == "ACTIVE"

    # Single-window short shot preserves existing behavior
    short_act = lip_motion.aggregate_burst_window_results(
        [{"status": "ACTIVE", "mar_std": 0.046, "lip_diff": 9.0, "face_frames": 4, "oscillations": 0}],
        total_windows=1,
    )
    assert short_act["status"] == "ACTIVE"


def test_format_roster_shot_tag_cameo_vs_authoritative():
    fh_face = {"name": "何泓姗", "persona_role": "CELEBRITY", "source": "face", "score": 0.73}
    # Silent cameo
    assert pipeline._format_roster_shot_tag(fh_face, "SILENT_FACE", "1", {"何泓姗"}, {"1": {"何泓姗": 0.70}}) == " [画面人脸:何泓姗(非本段声纹/客串)]"
    # Active face but voiceprint mismatch (< 0.50)
    assert pipeline._format_roster_shot_tag(fh_face, "ACTIVE", "1", {"何泓姗"}, {"1": {"何泓姗": 0.25}}) == " [画面人脸:何泓姗(非本段声纹/客串)]"
    # Active face without enrolled voice keeps authoritative roster tag
    assert pipeline._format_roster_shot_tag(fh_face, "ACTIVE", "1", set(), {}) == " [花名册:何泓姗/CELEBRITY face=0.73]"
    # Authoritative voiceprint / face+speaker keep their tags even if lip_status is SILENT_FACE
    fh_vp = {"name": "痞幼", "persona_role": "KOC", "source": "voiceprint", "score": 0.67}
    assert pipeline._format_roster_shot_tag(fh_vp, "SILENT_FACE", "3", {"痞幼"}, {"3": {"痞幼": 0.67}}) == " [花名册声纹:痞幼/KOC voiceprint=0.67]"
    fh_fs = {"name": "徐艺洋", "persona_role": "CELEBRITY", "source": "face+speaker", "score": 0.81}
    assert pipeline._format_roster_shot_tag(fh_fs, "NO_FACE", "2", set(), {}) == " [花名册:徐艺洋/CELEBRITY face+speaker=0.81]"


def test_tier2_voiceprint_veto_blocks_cameo_lock():
    roster = [
        SimpleNamespace(
            name="何泓姗",
            persona_role="CELEBRITY",
            status="active",
            face_embeddings=[[1.0, 0.0, 0.0, 0.0]],
            voice_embeddings=[[1.0, 0.0, 0.0, 0.0]],
        )
    ]
    shots = [
        {"index": 20, "start_sec": 38.0, "end_sec": 43.0},
        {"index": 21, "start_sec": 43.0, "end_sec": 45.0},
    ]
    spk_map = {
        20: {"speakers": ["1"], "vo_text": "这款睫毛膏非常纤长"},
        21: {"speakers": ["1"], "vo_text": "根根分明不结块"},
    }
    face_hits = {
        20: {"name": "何泓姗", "persona_role": "CELEBRITY", "source": "face", "score": 0.73, "status": "active"},
    }
    fws = [
        {
            "start_shot": 20,
            "end_shot": 21,
            "fw_class": "FW_RECOMMEND",
            "fw_subform": "ENDORSE",
            "title": "何泓姗睫毛教程",
            "persona": "何泓姗",
            "persona_role": "CELEBRITY",
            "audio_mode": "LIVE_SPEECH",
            "confidence": 0.85,
            "reasons": [],
            "doubts": [],
        }
    ]
    out = pipeline._apply_roster_authority(
        fws,
        roster,
        face_hits,
        speaker_voice_hits={},
        speech_by_shot=spk_map,
        shot_embeddings={20: [0.73, 0.68, 0.0, 0.0]},
        raw_voice_scores_by_speaker={"1": {"何泓姗": 0.24}},
        shots_input=shots,
        lip_motion_by_shot={20: {"status": "SILENT_FACE"}, 21: {"status": "NO_FACE"}},
    )
    assert out[0]["persona"] == "通用旁白"
    assert out[0]["fw_class"] == "FW_NARRATION"
    assert out[0]["audio_mode"] == "VOICEOVER"
    assert not any("花名册人脸比对锁定" in r for r in out[0]["reasons"])


def test_mouth_cropped_out_and_subtitle_mar_spike_rejected():
    # 1. Half-cropped mouth (left half pure black affine padding) is detected and rejected -> SILENT_FACE
    cropped_seq = []
    for i in range(5):
        face = _make_synth_face_112(2 if i % 2 == 0 else 12)
        face[:, :48] = 0  # black padding covers >15% of mouth ROI [78:110, 32:80]
        assert lip_motion._is_mouth_cropped_out(face) is True
        cropped_seq.append(face)
    c_res = lip_motion.analyze_aligned_mouth_sequence(cropped_seq)
    assert c_res["status"] == "SILENT_FACE"
    assert c_res["face_frames"] == 5

    # 2. Normal uncropped face is NOT flagged cropped out
    normal = _make_synth_face_112(6)
    assert lip_motion._is_mouth_cropped_out(normal) is False

    # 3. Physically impossible MAR (> 0.55, e.g. burned-in subtitle stripe on mouth) is discarded
    spike_seq = []
    for i in range(5):
        face = _make_synth_face_112(2 if i % 2 == 0 else 22)  # 22 / 29.2 ≈ 0.75 > 0.55
        spike_seq.append(face)
    s_res = lip_motion.analyze_aligned_mouth_sequence(spike_seq)
    assert s_res["status"] != "ACTIVE"


def test_multi_person_montage_isolated_active_clip_guard():
    # 12-shot montage with 5 distinct faces and 1 isolated 10s ACTIVE clip (>25% ratio) -> downgraded to FW_NARRATION
    shots = [{"index": i, "start_sec": float((i - 1) * 3), "end_sec": float(i * 3)} for i in range(1, 13)]
    shots[5] = {"index": 6, "start_sec": 15.0, "end_sec": 25.0}  # 10s isolated ACTIVE shot
    lip_map = {i: {"status": "SILENT_FACE"} for i in range(1, 13)}
    lip_map[1] = lip_map[5] = lip_map[10] = {"status": "NO_FACE"}
    lip_map[6] = {"status": "ACTIVE"}
    fcs = {2: "Face#A", 3: "Face#B", 4: "Face#C", 6: "Face#D", 7: "Face#D", 11: "Face#E"}
    fws_montage = [{
        "start_shot": 1, "end_shot": 12,
        "fw_class": "FW_RECOMMEND", "fw_subform": "TUTORIAL",
        "persona": "出镜达人", "persona_role": "KOC", "audio_mode": "LIVE_SPEECH",
        "title": "画眉教程", "confidence": 0.85, "reasons": [], "doubts": [],
    }]
    out_m = pipeline._apply_roster_authority(
        fws_montage, [], {}, shots_input=shots, lip_motion_by_shot=lip_map, face_clusters=fcs,
    )
    assert out_m[0]["fw_class"] == "FW_NARRATION"
    assert out_m[0]["persona"] == "通用旁白"
    assert any("孤立 1 镜张嘴" in r for r in out_m[0]["reasons"])

    # Single-presenter 2-shot FW_RECOMMEND (1 face cluster, 1 ACTIVE shot) stays FW_RECOMMEND
    sp_shots = [
        {"index": 1, "start_sec": 0.0, "end_sec": 12.0},
        {"index": 2, "start_sec": 12.0, "end_sec": 18.0},
    ]
    sp_lip = {1: {"status": "ACTIVE"}, 2: {"status": "SILENT_FACE"}}
    sp_fcs = {1: "Face#A", 2: "Face#A"}
    out_sp = pipeline._apply_roster_authority(
        [{"start_shot": 1, "end_shot": 2, "fw_class": "FW_RECOMMEND", "fw_subform": "ENDORSE", "persona": "出镜达人", "persona_role": "KOC", "audio_mode": "LIVE_SPEECH", "title": "推荐", "confidence": 0.9, "reasons": [], "doubts": []}],
        [], {}, shots_input=sp_shots, lip_motion_by_shot=sp_lip, face_clusters=sp_fcs,
    )
    assert out_sp[0]["fw_class"] == "FW_RECOMMEND"

    # Multi-model FW_RECOMMEND with >=2 ACTIVE shots stays FW_RECOMMEND
    mm_lip = dict(lip_map)
    mm_lip[7] = {"status": "ACTIVE"}
    out_mm = pipeline._apply_roster_authority(
        fws_montage, [], {}, shots_input=shots, lip_motion_by_shot=mm_lip, face_clusters=fcs,
    )
    assert out_mm[0]["fw_class"] == "FW_RECOMMEND"
