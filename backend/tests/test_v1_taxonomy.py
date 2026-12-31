"""Unit tests for v1.1 operator frameworks, 3D slot keys, and legacy compatibility."""
from __future__ import annotations

import pytest

from app.services.v1_engine.taxonomy import (
    FW_CLASSES_V11,
    FW_LABELS,
    PERSONA_ROLE_LABELS,
    SG_LABELS,
    SUBJECT_ZONE_LABELS,
    V1AnalysisResult,
    clean_action_tags,
    normalize_fw_code,
)


def test_v11_taxonomy_counts():
    assert len(FW_CLASSES_V11) == 6
    assert set(FW_LABELS.values()) == {
        "N段式口播", "KOL/KOC推荐", "一镜到底", "街头采访", "福利促销", "微剧情",
    }
    assert len(SG_LABELS) == 8
    assert len(PERSONA_ROLE_LABELS) == 6
    assert len(SUBJECT_ZONE_LABELS) == 10


def test_legacy_fw_code_mapping():
    assert normalize_fw_code("FW_GENERIC")[0] == "FW_NARRATION"
    assert normalize_fw_code("FW_KOL")[0] == "FW_RECOMMEND"
    assert normalize_fw_code("FW_CELEB")[0] == "FW_RECOMMEND"
    assert normalize_fw_code("FW_OUTRO")[0] == "FW_ONE_TAKE"


def test_clean_action_tags_rejects_forbidden_buckets():
    assert clean_action_tags(["未分类", "未识别", "  ", "刷头微距", "刷头微距"]) == ["刷头微距"]
    assert clean_action_tags(["未分类"], fallback_title="单眼对比") == ["单眼对比"]


def test_v11_result_validation_and_festival_flag():
    result = V1AnalysisResult(
        fps=30.0,
        frame_count=300,
        duration_sec=10.0,
        frameworks=[
            {
                "id": "F1",
                "fw_class": "FW_RECOMMEND",
                "fw_subform": "DEEP_REVIEW",
                "title": "达人测评",
                "start_frame": 0,
                "end_frame": 300,
                "start_sec": 0.0,
                "end_sec": 10.0,
                "persona": "徐艺洋",
                "persona_role": "CELEBRITY",
                "festival_tag": "双十二",
                "audio_mode": "LIVE_SPEECH",
                "confidence": 0.92,
                "groups": [
                    {
                        "id": "G1.1",
                        "sg_function": "SG_DEMO",
                        "subject_zone": "ZONE_UNDER_EYE",
                        "canonical_intent": "眼下点涂拍开",
                        "replace_policy": "FREE",
                        "title": "眼下遮瑕",
                        "start_frame": 0,
                        "end_frame": 300,
                        "start_sec": 0.0,
                        "end_sec": 10.0,
                        "action_tags": ["指腹拍开"],
                        "shot_indices": [1],
                        "confidence": 0.90,
                    },
                ],
            }
        ],
        shots=[
            {
                "index": 1,
                "start_frame": 0,
                "end_frame": 300,
                "start_sec": 0.0,
                "end_sec": 10.0,
                "sg_function": "SG_DEMO",
                "subject_zone": "ZONE_UNDER_EYE",
                "canonical_intent": "眼下点涂拍开",
                "action_tags": ["指腹拍开"],
            },
        ],
    )
    fw = result.frameworks[0]
    assert fw.has_festival_timing is True
    assert fw.festival_tag == "双十二"
    assert fw.context_dependent is False
    assert fw.groups[0].slot_key == "SG_DEMO|ZONE_UNDER_EYE|眼下点涂拍开"
    assert result.auto_passed is True


def test_v11_result_rejects_timeline_gap():
    with pytest.raises(ValueError):
        V1AnalysisResult(
            fps=30.0,
            frame_count=300,
            duration_sec=10.0,
            frameworks=[
                {
                    "id": "F1",
                    "fw_class": "FW_NARRATION",
                    "fw_subform": "FAST_PITCH",
                    "title": "N段式口播",
                    "start_frame": 0,
                    "end_frame": 250,
                    "start_sec": 0.0,
                    "end_sec": 8.33,
                    "groups": [
                        {
                            "id": "G1.1",
                            "sg_function": "SG_PRODUCT",
                            "title": "产品展示",
                            "start_frame": 0,
                            "end_frame": 250,
                            "start_sec": 0.0,
                            "end_sec": 8.33,
                            "shot_indices": [1],
                        }
                    ],
                }
            ],
            shots=[{"index": 1, "start_frame": 0, "end_frame": 250, "start_sec": 0.0, "end_sec": 8.33}],
        )
