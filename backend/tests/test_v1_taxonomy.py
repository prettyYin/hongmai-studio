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


def test_catalog_v1_festival_tag_not_inherited_by_cleaned_or_unlocked_assets(tmp_path, monkeypatch):
    from sqlalchemy import create_engine, select
    from sqlalchemy.orm import sessionmaker
    from app.config import settings
    from app.models import (
        Base, Brand, BrandSpu, ClipAsset, ClipAssetGroup, ClipRevision, ClipSource, User,
    )
    from app.services.v1_engine import catalog_v1

    monkeypatch.setattr(settings, "CLIP_MEDIA_ROOT", str(tmp_path))
    eng = create_engine("sqlite:///:memory:", connect_args={"check_same_thread": False})
    Base.metadata.create_all(eng)
    Session = sessionmaker(bind=eng)

    with Session() as db:
        u = User(username="op", display_name="Op", password_hash="x", is_active=True)
        b = Brand(code="B1", name="Brand1", is_active=True)
        db.add_all([u, b])
        db.flush()
        spu = BrandSpu(brand_id=b.id, name="SPU1", is_active=True)
        db.add(spu)
        db.flush()
        src = ClipSource(
            destination="material", brand_id=b.id, spu_id=spu.id, created_by=u.id,
            original_name="fest.mp4", content_sha256="a" * 64, size_bytes=100,
            storage_key="Originals/1/1/fest.video", version=1,
            stream_info={"fps": 30.0, "frame_count": 300, "duration_ms": 10000, "has_audio": True},
        )
        db.add(src)
        db.flush()
        rev = ClipRevision(source_id=src.id, version=1, kind="original", cuts=[75, 150, 225], created_by=u.id)
        db.add(rev)
        db.commit()

        payload = {
            "fps": 30.0,
            "frame_count": 300,
            "duration_sec": 10.0,
            "frameworks": [
                {
                    "id": "F1",
                    "fw_class": "FW_RECOMMEND",
                    "fw_subform": "ENDORSE",
                    "title": "跨年推荐",
                    "persona": "达人A",
                    "persona_role": "KOC",
                    "audio_mode": "LIVE_SPEECH",
                    "start_frame": 0,
                    "end_frame": 300,
                    "start_sec": 0.0,
                    "end_sec": 10.0,
                    "has_festival_timing": True,
                    "festival_tag": "跨年",
                    "groups": [
                        {
                            "id": "G1.1",
                            "sg_function": "SG_PRODUCT",
                            "subject_zone": "ZONE_PRODUCT",
                            "canonical_intent": "产品微距",
                            "replace_policy": "FREE",
                            "title": "纯产品微距",
                            "start_frame": 0,
                            "end_frame": 150,
                            "start_sec": 0.0,
                            "end_sec": 5.0,
                            "shot_indices": [1, 2],
                        },
                        {
                            "id": "G1.2",
                            "sg_function": "SG_TRUST",
                            "subject_zone": "ZONE_FACE",
                            "canonical_intent": "正脸口播",
                            "replace_policy": "LOCKED",
                            "title": "跨年口播",
                            "start_frame": 150,
                            "end_frame": 300,
                            "start_sec": 5.0,
                            "end_sec": 10.0,
                            "shot_indices": [3, 4],
                        },
                    ],
                }
            ],
            "shots": [
                {
                    "index": 1, "start_frame": 0, "end_frame": 75, "start_sec": 0.0, "end_sec": 2.5,
                    "sg_function": "SG_PRODUCT", "subject_zone": "ZONE_PRODUCT", "canonical_intent": "产品微距",
                    "replace_policy": "FREE",
                },
                {
                    "index": 2, "start_frame": 75, "end_frame": 150, "start_sec": 2.5, "end_sec": 5.0,
                    "sg_function": "SG_PRODUCT", "subject_zone": "ZONE_PRODUCT", "canonical_intent": "产品微距",
                    "replace_policy": "FREE",
                },
                {
                    "index": 3, "start_frame": 150, "end_frame": 225, "start_sec": 5.0, "end_sec": 7.5,
                    "sg_function": "SG_TRUST", "subject_zone": "ZONE_FACE", "canonical_intent": "正脸口播",
                    "replace_policy": "LOCKED",
                },
                {
                    "index": 4, "start_frame": 225, "end_frame": 300, "start_sec": 7.5, "end_sec": 10.0,
                    "sg_function": "SG_TRUST", "subject_zone": "ZONE_FACE", "canonical_intent": "正脸口播",
                    "replace_policy": "LOCKED",
                },
            ],
        }
        clean_file = tmp_path / "CleanV1/1/v1/seg.mp4"
        clean_file.parent.mkdir(parents=True, exist_ok=True)
        clean_file.write_bytes(b"clean")
        clean_segs = [{
            "start_frame": 0, "end_frame": 150,
            "storage_key": "CleanV1/1/v1/seg.mp4",
            "stamp": {"size": 5, "mtime_ns": clean_file.stat().st_mtime_ns},
            "engine": "mediakit-v5",
        }]
        catalog_v1.sync_source_assets(db, src, rev, payload, clean_segments=clean_segs)
        db.commit()

        assets = list(db.scalars(select(ClipAsset).where(ClipAsset.source_id == src.id)))
        by_kind_start = {(a.kind, a.start_frame): a for a in assets}

        def has_fest_group(asset_id: int) -> bool:
            return db.scalar(
                select(ClipAssetGroup.asset_id).where(
                    ClipAssetGroup.asset_id == asset_id,
                    ClipAssetGroup.group_name == "flag:festival",
                )
            ) is not None

        # FREE & cleaned shot/group -> NO festival tag or flag
        for k in (("shot", 0), ("group", 0)):
            a = by_kind_start[k]
            assert a.profile["has_festival_timing"] is False
            assert a.profile["festival_tag"] == ""
            assert has_fest_group(a.id) is False

        # LOCKED non-cleaned shot/group -> KEEPS festival tag & flag
        for k in (("shot", 150), ("group", 150)):
            a = by_kind_start[k]
            assert a.profile["has_festival_timing"] is True
            assert a.profile["festival_tag"] == "跨年"
            assert has_fest_group(a.id) is True

        # L3 framework -> KEEPS festival tag & flag
        fw_a = by_kind_start[("framework", 0)]
        assert fw_a.profile["has_festival_timing"] is True
        assert fw_a.profile["festival_tag"] == "跨年"
        assert has_fest_group(fw_a.id) is True
