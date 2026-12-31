"""Integration tests for catalog_v1 syncing v1.1 6-class frameworks & intent registry."""
from __future__ import annotations

from sqlalchemy import create_engine, select
from sqlalchemy.orm import sessionmaker

from app.models import (
    Base,
    Brand,
    BrandSpu,
    ClipAsset,
    ClipAssetGroup,
    ClipAssetMember,
    ClipIntentTerm,
    ClipLibraryImport,
    ClipRevision,
    ClipSource,
    User,
)
from app.services.v1_engine import catalog_v1
from app.services.v1_engine.taxonomy import V1AnalysisResult


def test_sync_source_assets_hierarchy_and_intents():
    engine = create_engine("sqlite:///:memory:")
    Base.metadata.create_all(engine)
    Session = sessionmaker(bind=engine)
    with Session() as db:
        user = User(username="u1", display_name="测试运营", password_hash="x", is_active=True)
        brand = Brand(code="SZT", name="三资堂", is_active=True)
        db.add_all([user, brand])
        db.flush()
        spu = BrandSpu(brand_id=brand.id, name="遮瑕膏", is_active=True)
        db.add(spu)
        db.flush()
        source = ClipSource(
            brand_id=brand.id,
            spu_id=spu.id,
            created_by=user.id,
            original_name="test_szt.mp4",
            content_sha256="a" * 64,
            destination="material",
            size_bytes=1024,
            storage_key="Originals/1/1/test.mp4",
            stream_info={"frame_count": 300, "fps": 30.0, "duration_ms": 10000, "has_audio": True},
            version=1,
        )
        db.add(source)
        db.flush()
        rev = ClipRevision(source_id=source.id, version=1, kind="original", cuts=[120], created_by=user.id)
        db.add(rev)
        db.flush()

        analysis = V1AnalysisResult(
            brand_name="三资堂",
            spu_name="遮瑕膏",
            fps=30.0,
            frame_count=300,
            duration_sec=10.0,
            frameworks=[
                {
                    "id": "F1",
                    "fw_class": "FW_RECOMMEND",
                    "fw_subform": "ENDORSE",
                    "title": "明星遮瑕推荐",
                    "start_frame": 0,
                    "end_frame": 300,
                    "start_sec": 0.0,
                    "end_sec": 10.0,
                    "persona": "徐艺洋",
                    "persona_role": "CELEBRITY",
                    "audio_mode": "LIVE_SPEECH",
                    "confidence": 0.94,
                    "groups": [
                        {
                            "id": "G1.1",
                            "sg_function": "SG_DEMO",
                            "subject_zone": "ZONE_UNDER_EYE",
                            "canonical_intent": "眼下点涂拍开",
                            "replace_policy": "FREE",
                            "title": "眼下遮瑕",
                            "start_frame": 0,
                            "end_frame": 120,
                            "start_sec": 0.0,
                            "end_sec": 4.0,
                            "action_tags": ["指腹拍开"],
                            "shot_indices": [1],
                            "confidence": 0.92,
                        },
                        {
                            "id": "G1.2",
                            "sg_function": "SG_COMPARE",
                            "subject_zone": "ZONE_FACE",
                            "canonical_intent": "半脸遮瑕对比",
                            "replace_policy": "GROUP_ONLY",
                            "title": "前后对比",
                            "start_frame": 120,
                            "end_frame": 300,
                            "start_sec": 4.0,
                            "end_sec": 10.0,
                            "action_tags": ["左右脸对比"],
                            "shot_indices": [2],
                            "confidence": 0.91,
                        },
                    ],
                }
            ],
            shots=[
                {
                    "index": 1,
                    "start_frame": 0,
                    "end_frame": 120,
                    "start_sec": 0.0,
                    "end_sec": 4.0,
                    "sg_function": "SG_DEMO",
                    "subject_zone": "ZONE_UNDER_EYE",
                    "canonical_intent": "眼下点涂拍开",
                    "replace_policy": "FREE",
                    "visual_summary": "室内自然光点涂眼下",
                },
                {
                    "index": 2,
                    "start_frame": 120,
                    "end_frame": 300,
                    "start_sec": 4.0,
                    "end_sec": 10.0,
                    "sg_function": "SG_COMPARE",
                    "subject_zone": "ZONE_FACE",
                    "canonical_intent": "半脸遮瑕对比",
                    "replace_policy": "GROUP_ONLY",
                    "visual_summary": "半脸遮瑕前后反差",
                },
            ],
        )

        count = catalog_v1.sync_source_assets(db, source, rev, analysis)
        db.commit()
        # 1 framework + 2 single shots linked directly (no redundant 1-shot kind="group" wrappers)
        assert count == 3

        assets = db.scalars(select(ClipAsset).where(ClipAsset.active.is_(True))).all()
        assert len(assets) == 3
        assert all(a.kind != "group" for a in assets)
        assert all(a.category not in ("未分类", "未识别", "") for a in assets)

        fw_asset = next(a for a in assets if a.kind == "framework")
        assert fw_asset.category == "KOL/KOC推荐"
        assert fw_asset.profile["persona_role"] == "CELEBRITY"
        fw_children = db.scalars(select(ClipAssetMember).where(ClipAssetMember.parent_id == fw_asset.id)).all()
        assert len(fw_children) == 2
        assert {db.get(ClipAsset, m.child_id).kind for m in fw_children} == {"shot"}

        terms = db.scalars(select(ClipIntentTerm).where(ClipIntentTerm.spu_id == spu.id)).all()
        assert {t.intent_name for t in terms} == {"眼下点涂拍开", "半脸遮瑕对比"}

        groups = db.scalars(select(ClipAssetGroup.group_name)).all()
        assert "FW_RECOMMEND" in groups
        assert "SG_DEMO|ZONE_UNDER_EYE|眼下点涂拍开" in groups

        imp = db.scalar(select(ClipLibraryImport).where(ClipLibraryImport.revision_id == rev.id))
        assert imp is not None and imp.status == "ready" and imp.count == 3


def test_sync_source_assets_wraps_multi_shot_group_and_unwraps_single_shot():
    engine = create_engine("sqlite:///:memory:")
    Base.metadata.create_all(engine)
    Session = sessionmaker(bind=engine)
    with Session() as db:
        user = User(username="u2", display_name="测试运营2", password_hash="x", is_active=True)
        brand = Brand(code="SZT", name="三资堂", is_active=True)
        db.add_all([user, brand])
        db.flush()
        spu = BrandSpu(brand_id=brand.id, name="遮瑕膏", is_active=True)
        db.add(spu)
        db.flush()
        source = ClipSource(
            brand_id=brand.id, spu_id=spu.id, created_by=user.id,
            original_name="test_multi.mp4", content_sha256="b" * 64,
            destination="material", size_bytes=2048, storage_key="Originals/1/1/multi.mp4",
            stream_info={"frame_count": 360, "fps": 30.0, "duration_ms": 12000, "has_audio": True},
            version=1,
        )
        db.add(source)
        db.flush()
        rev = ClipRevision(source_id=source.id, version=1, kind="original", cuts=[100, 220], created_by=user.id)
        db.add(rev)
        db.flush()

        analysis = V1AnalysisResult(
            brand_name="三资堂", spu_name="遮瑕膏", fps=30.0, frame_count=360, duration_sec=12.0,
            frameworks=[{
                "id": "F1", "fw_class": "FW_NARRATION", "fw_subform": "FAST_PITCH", "title": "快切",
                "start_frame": 0, "end_frame": 360, "start_sec": 0.0, "end_sec": 12.0,
                "persona": "通用旁白", "persona_role": "GENERIC", "audio_mode": "VOICEOVER", "confidence": 0.9,
                "groups": [
                    {
                        "id": "G1.1", "sg_function": "SG_DEMO", "subject_zone": "ZONE_UNDER_EYE",
                        "canonical_intent": "眼下点涂拍开", "replace_policy": "GROUP_ONLY", "title": "眼下点涂拍开",
                        "start_frame": 0, "end_frame": 220, "start_sec": 0.0, "end_sec": 7.33,
                        "action_tags": ["点涂"], "shot_indices": [1, 2], "confidence": 0.9,
                    },
                    {
                        "id": "G1.2", "sg_function": "SG_PRODUCT", "subject_zone": "ZONE_PRODUCT",
                        "canonical_intent": "双头刷头展示", "replace_policy": "FREE", "title": "双头刷头展示",
                        "start_frame": 220, "end_frame": 360, "start_sec": 7.33, "end_sec": 12.0,
                        "action_tags": ["刷头"], "shot_indices": [3], "confidence": 0.9,
                    },
                ],
            }],
            shots=[
                {"index": 1, "start_frame": 0, "end_frame": 100, "start_sec": 0.0, "end_sec": 3.33,
                 "sg_function": "SG_DEMO", "subject_zone": "ZONE_UNDER_EYE", "canonical_intent": "眼下点涂拍开",
                 "replace_policy": "GROUP_ONLY", "visual_summary": "眼下点涂"},
                {"index": 2, "start_frame": 100, "end_frame": 220, "start_sec": 3.33, "end_sec": 7.33,
                 "sg_function": "SG_DEMO", "subject_zone": "ZONE_UNDER_EYE", "canonical_intent": "眼下点涂拍开",
                 "replace_policy": "GROUP_ONLY", "visual_summary": "指腹拍开"},
                {"index": 3, "start_frame": 220, "end_frame": 360, "start_sec": 7.33, "end_sec": 12.0,
                 "sg_function": "SG_PRODUCT", "subject_zone": "ZONE_PRODUCT", "canonical_intent": "双头刷头展示",
                 "replace_policy": "FREE", "visual_summary": "手部展示双头刷头"},
            ],
        )

        count = catalog_v1.sync_source_assets(db, source, rev, analysis)
        db.commit()
        # 1 framework + 1 multi-shot group + 3 shots = 5 (no wrapper for shot 3)
        assert count == 5
        assets = db.scalars(select(ClipAsset).where(ClipAsset.active.is_(True))).all()
        groups = [a for a in assets if a.kind == "group"]
        assert len(groups) == 1
        assert groups[0].first_shot == 1 and groups[0].last_shot == 2
        fw_asset = next(a for a in assets if a.kind == "framework")
        fw_children = db.scalars(
            select(ClipAssetMember).where(ClipAssetMember.parent_id == fw_asset.id).order_by(ClipAssetMember.position)
        ).all()
        assert [db.get(ClipAsset, m.child_id).kind for m in fw_children] == ["group", "shot"]
