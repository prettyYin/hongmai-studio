"""Tests for self-growing SPU intent dictionary, merging, and cross-video matching."""
from __future__ import annotations

from sqlalchemy import create_engine, select
from sqlalchemy.orm import sessionmaker

from app.models import Base, Brand, BrandSpu, ClipAsset, ClipIntentTerm, ClipRevision, ClipSource, User
from app.services.v1_engine import catalog_v1, intent_registry
from app.services.v1_engine.taxonomy import V1AnalysisResult


def _seed_two_sources(db):
    user = User(username="op1", display_name="运营", password_hash="x", is_active=True)
    brand = Brand(code="SZT", name="三资堂", is_active=True)
    db.add_all([user, brand])
    db.flush()
    spu = BrandSpu(brand_id=brand.id, name="遮瑕膏", is_active=True)
    db.add(spu)
    db.flush()
    s1 = ClipSource(
        brand_id=brand.id, spu_id=spu.id, created_by=user.id,
        original_name="video_A.mp4", content_sha256="1" * 64, destination="material",
        size_bytes=100, storage_key="Originals/1/1/a.mp4",
        stream_info={"frame_count": 200, "fps": 25.0, "duration_ms": 8000, "has_audio": True}, version=1,
    )
    s2 = ClipSource(
        brand_id=brand.id, spu_id=spu.id, created_by=user.id,
        original_name="video_B.mp4", content_sha256="2" * 64, destination="material",
        size_bytes=100, storage_key="Originals/1/1/b.mp4",
        stream_info={"frame_count": 200, "fps": 25.0, "duration_ms": 8000, "has_audio": True}, version=1,
    )
    db.add_all([s1, s2])
    db.flush()
    r1 = ClipRevision(source_id=s1.id, version=1, kind="original", cuts=[100], created_by=user.id)
    r2 = ClipRevision(source_id=s2.id, version=1, kind="original", cuts=[100], created_by=user.id)
    db.add_all([r1, r2])
    db.flush()
    return spu, (s1, r1), (s2, r2)


def _make_analysis(intent_1: str, policy_1: str = "FREE", intent_2: str = "正面口播") -> V1AnalysisResult:
    return V1AnalysisResult(
        fps=25.0, frame_count=200, duration_sec=8.0,
        frameworks=[{
            "id": "F1", "fw_class": "FW_NARRATION", "fw_subform": "FAST_PITCH", "title": "N段式",
            "start_frame": 0, "end_frame": 200, "start_sec": 0.0, "end_sec": 8.0,
            "groups": [
                {
                    "id": "G1.1", "sg_function": "SG_DEMO", "subject_zone": "ZONE_UNDER_EYE",
                    "canonical_intent": intent_1, "replace_policy": policy_1, "title": "演示",
                    "start_frame": 0, "end_frame": 100, "start_sec": 0.0, "end_sec": 4.0,
                    "shot_indices": [1],
                },
                {
                    "id": "G1.2", "sg_function": "SG_TRUST", "subject_zone": "ZONE_FACE",
                    "canonical_intent": intent_2, "replace_policy": "LOCKED", "title": "口播",
                    "start_frame": 100, "end_frame": 200, "start_sec": 4.0, "end_sec": 8.0,
                    "shot_indices": [2],
                },
            ],
        }],
        shots=[
            {"index": 1, "start_frame": 0, "end_frame": 100, "start_sec": 0.0, "end_sec": 4.0,
             "sg_function": "SG_DEMO", "subject_zone": "ZONE_UNDER_EYE", "canonical_intent": intent_1, "replace_policy": policy_1},
            {"index": 2, "start_frame": 100, "end_frame": 200, "start_sec": 4.0, "end_sec": 8.0,
             "sg_function": "SG_TRUST", "subject_zone": "ZONE_FACE", "canonical_intent": intent_2, "replace_policy": "LOCKED"},
        ],
    )


def test_merge_intents_rewrites_history_and_enables_exact_cross_match():
    engine = create_engine("sqlite:///:memory:")
    Base.metadata.create_all(engine)
    Session = sessionmaker(bind=engine)
    with Session() as db:
        spu, (s1, r1), (s2, r2) = _seed_two_sources(db)
        catalog_v1.sync_source_assets(db, s1, r1, _make_analysis("眼下点涂拍开"))
        catalog_v1.sync_source_assets(db, s2, r2, _make_analysis("黑眼圈拍开"))
        db.commit()

        # Before merge: single-shot units are stored directly as kind="shot" (no redundant 1-shot group wrapper)
        g_a = db.scalar(select(ClipAsset).where(ClipAsset.source_id == s1.id, ClipAsset.kind == "shot", ClipAsset.start_frame == 0))
        res_before = intent_registry.find_matching_assets(db, g_a)
        assert len(res_before["exact_matches"]) == 0

        # Merge "黑眼圈拍开" into "眼下点涂拍开"
        t_target = db.scalar(select(ClipIntentTerm).where(ClipIntentTerm.intent_name == "眼下点涂拍开"))
        t_dup = db.scalar(select(ClipIntentTerm).where(ClipIntentTerm.intent_name == "黑眼圈拍开"))
        merged = intent_registry.merge_intents(db, spu.id, [t_dup.id], t_target.id)
        assert merged["merged_count"] == 1
        assert merged["updated_assets"] == 1  # single shot in video B (no redundant 1-shot group)

        # After merge: exact cross-video match succeeds!
        db.expire_all()
        g_a2 = db.get(ClipAsset, g_a.id)
        res_after = intent_registry.find_matching_assets(db, g_a2)
        assert len(res_after["exact_matches"]) == 1
        matched_asset, matched_src, score = res_after["exact_matches"][0]
        assert matched_src.id == s2.id
        assert score == 1.0

        # LOCKED shot is blocked from local swap
        g_locked = db.scalar(select(ClipAsset).where(ClipAsset.source_id == s1.id, ClipAsset.kind == "shot", ClipAsset.start_frame == 100))
        locked_res = intent_registry.find_matching_assets(db, g_locked)
        assert locked_res["blocked_reason"] is not None
        assert locked_res["exact_matches"] == []
