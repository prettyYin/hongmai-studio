"""Unit tests for cross-cue split-word proofreading and shot-cut speech alignment."""
from __future__ import annotations

from app.services.clip_remix import speech_owner
from app.services.v1_engine import speech_cues


class _MockProofAdapter:
    def complete_json(self, **kwargs):
        return {
            "fixes": [
                {"i": 0, "t": "真的爱了"},
                {"i": 1, "t": "三资堂睫毛膏给你们看"},
            ]
        }


class _MockSplitAdapter:
    def complete_json(self, **kwargs):
        return {
            "splits": [
                {"id": 0, "parts": ["三资堂睫毛膏", "给你们看"]},
                {"id": 1, "parts": ["他这个睫毛膏的话", "特别适合新手"]},
            ]
        }


def _shots_52_to_55():
    return [
        {"index": 52, "start_sec": 86.733, "end_sec": 87.400},
        {"index": 53, "start_sec": 87.400, "end_sec": 88.667},
        {"index": 54, "start_sec": 88.667, "end_sec": 90.067},
        {"index": 55, "start_sec": 90.067, "end_sec": 91.267},
    ]


def test_cross_cue_proofread_and_align_fixes_s52_to_s55():
    shots = _shots_52_to_55()
    partition = [shots[0]["start_sec"] * 1000, *(s["end_sec"] * 1000 for s in shots)]
    raw_cues = [
        {"start_sec": 86.96, "end_sec": 87.88, "speaker": "4", "text": "真的爱了三", "confidence": 0.9},
        {"start_sec": 87.88, "end_sec": 89.40, "speaker": "3", "text": "层睫毛膏给你们看", "confidence": 0.9},
        {"start_sec": 89.40, "end_sec": 91.44, "speaker": "3", "text": "他这个睫毛膏的话特别适合新手", "confidence": 0.9},
    ]
    fixed = speech_cues.proofread_speech_cues(
        raw_cues, brand_name="三资堂", spu_name="睫毛膏", adapter=_MockProofAdapter()
    )
    assert fixed[0]["text"] == "真的爱了"
    assert fixed[1]["text"] == "三资堂睫毛膏给你们看"

    aligned = speech_cues.align_cues_to_shots(
        fixed, shots, brand_name="三资堂", spu_name="睫毛膏", adapter=_MockSplitAdapter()
    )
    # Strict monotonic non-overlapping invariant
    for a, b in zip(aligned, aligned[1:]):
        assert a["end_sec"] <= b["start_sec"] + 1e-6

    by_shot = {52: [], 53: [], 54: [], 55: []}
    for c in aligned:
        owner = 51 + speech_owner({"start_ms": c["start_sec"] * 1000, "end_ms": c["end_sec"] * 1000}, partition)
        by_shot[owner].append(c["text"])

    assert " ".join(by_shot[52]) == "真的爱了"
    assert " ".join(by_shot[53]) == "三资堂睫毛膏"
    assert " ".join(by_shot[54]) == "给你们看 他这个睫毛膏的话"
    assert " ".join(by_shot[55]) == "特别适合新手"


def test_sliver_protection_skips_short_overlap():
    shots = [
        {"index": 1, "start_sec": 0.0, "end_sec": 2.0},
        {"index": 2, "start_sec": 2.0, "end_sec": 4.0},
    ]
    # Only 0.15s overlap on shot 2 (< 0.28s) -> MUST NOT split
    cues = [{"start_sec": 0.20, "end_sec": 2.15, "speaker": "1", "text": "这个睫毛膏特别好用"}]
    aligned = speech_cues.align_cues_to_shots(cues, shots, brand_name="三资堂", spu_name="睫毛膏", adapter=None)
    assert len(aligned) == 1
    assert aligned[0]["text"] == "这个睫毛膏特别好用"


def test_heuristic_split_never_breaks_protected_words():
    terms = speech_cues._protected_terms_for_split("三资堂", "睫毛膏", [])
    parts = speech_cues._heuristic_split_text("真的超爱三资堂睫毛膏", [0.55], terms, min_chars=2)
    assert len(parts) == 2
    assert "三资堂" in parts[0] or "三资堂" in parts[1]
    assert "睫毛膏" in parts[0] or "睫毛膏" in parts[1]


def test_llm_split_rejects_character_drift_and_falls_back():
    class _BadSplitAdapter:
        def complete_json(self, **kwargs):
            return {"splits": [{"id": 0, "parts": ["乱改了词", "完全不一样"]}]}

    shots = [
        {"index": 1, "start_sec": 0.0, "end_sec": 1.2},
        {"index": 2, "start_sec": 1.2, "end_sec": 2.4},
    ]
    cues = [{"start_sec": 0.0, "end_sec": 2.4, "speaker": "1", "text": "三资堂睫毛膏给你们看"}]
    aligned = speech_cues.align_cues_to_shots(cues, shots, brand_name="三资堂", spu_name="睫毛膏", adapter=_BadSplitAdapter())
    assert speech_cues._norm_chars("".join(c["text"] for c in aligned)) == speech_cues._norm_chars("三资堂睫毛膏给你们看")
