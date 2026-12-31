"""Tests enforcing strict separation between 原片库 (benchmark) and 原料库 (material)."""
from __future__ import annotations

from sqlalchemy import create_engine, select
from sqlalchemy.orm import sessionmaker

from app.models import (
    Base,
    Brand,
    BrandSpu,
    ClipAsset,
    ClipIntentTerm,
    ClipLibraryImport,
    ClipRevision,
    ClipSource,
    User,
)
from app.services.v1_engine import catalog_v1
from app.services.v1_engine.taxonomy import V1AnalysisResult


def _sample_analysis() -> V1AnalysisResult:
    return V1AnalysisResult(
        brand_name="三资堂",
        spu_name="遮瑕膏",
        fps=30.0,
        frame_count=150,
        duration_sec=5.0,
        frameworks=[
            {
                "id": "F1",
                "fw_class": "FW_VOICEOVER",
                "fw_subform": "SPLIT_TALK",
                "title": "痛点拆解",
                "start_frame": 0,
                "end_frame": 150,
                "start_sec": 0.0,
                "end_sec": 5.0,
                "persona": "通用主体",
                "persona_role": "GENERIC",
                "audio_mode": "VOICEOVER",
                "confidence": 0.92,
                "groups": [
                    {
                        "id": "G1.1",
                        "sg_function": "SG_DEMO",
                        "subject_zone": "ZONE_UNDER_EYE",
                        "canonical_intent": "点涂遮瑕",
                        "replace_policy": "FREE",
                        "title": "点涂遮瑕",
                        "start_frame": 0,
                        "end_frame": 150,
                        "start_sec": 0.0,
                        "end_sec": 5.0,
                        "shot_indices": [1],
                        "confidence": 0.9,
                    }
                ],
            }
        ],
        shots=[
            {
                "index": 1,
                "start_frame": 0,
                "end_frame": 150,
                "start_sec": 0.0,
                "end_sec": 5.0,
                "sg_function": "SG_DEMO",
                "subject_zone": "ZONE_UNDER_EYE",
                "canonical_intent": "点涂遮瑕",
                "replace_policy": "FREE",
                "visual_summary": "眼下点涂演示",
            }
        ],
    )


def test_benchmark_never_catalogs_into_material_library():
    engine = create_engine("sqlite:///:memory:")
    Base.metadata.create_all(engine)
    Session = sessionmaker(bind=engine)
    with Session() as db:
        user = User(username="u1", display_name="测试", password_hash="x", is_active=True)
        brand = Brand(code="SZT", name="三资堂", is_active=True)
        db.add_all([user, brand])
        db.flush()
        spu = BrandSpu(brand_id=brand.id, name="遮瑕膏", is_active=True)
        db.add(spu)
        db.flush()

        bench = ClipSource(
            brand_id=brand.id, spu_id=spu.id, created_by=user.id,
            original_name="benchmark_demo.mp4", content_sha256="b" * 64,
            destination="benchmark", size_bytes=1024, storage_key="Originals/b.mp4",
            stream_info={"frame_count": 150, "fps": 30.0, "duration_ms": 5000, "has_audio": True},
            version=1,
        )
        legacy = ClipSource(
            brand_id=brand.id, spu_id=spu.id, created_by=user.id,
            original_name="legacy_demo.mp4", content_sha256="c" * 64,
            destination="legacy", size_bytes=1024, storage_key="Originals/c.mp4",
            stream_info={"frame_count": 150, "fps": 30.0, "duration_ms": 5000, "has_audio": True},
            version=1,
        )
        mat = ClipSource(
            brand_id=brand.id, spu_id=spu.id, created_by=user.id,
            original_name="material_demo.mp4", content_sha256="d" * 64,
            destination="material", size_bytes=1024, storage_key="Originals/d.mp4",
            stream_info={"frame_count": 150, "fps": 30.0, "duration_ms": 5000, "has_audio": True},
            version=1,
        )
        db.add_all([bench, legacy, mat])
        db.flush()

        r_bench = ClipRevision(source_id=bench.id, version=1, kind="original", cuts=[], created_by=user.id)
        r_legacy = ClipRevision(source_id=legacy.id, version=1, kind="original", cuts=[], created_by=user.id)
        r_mat = ClipRevision(source_id=mat.id, version=1, kind="original", cuts=[], created_by=user.id)
        db.add_all([r_bench, r_legacy, r_mat])
        db.flush()

        analysis = _sample_analysis()
        assert catalog_v1.sync_source_assets(db, bench, r_bench, analysis) == 0
        assert catalog_v1.sync_source_assets(db, legacy, r_legacy, analysis) == 0
        # 1 framework + 1 single shot (no redundant 1-shot kind="group" wrapper)
        assert catalog_v1.sync_source_assets(db, mat, r_mat, analysis) == 2
        db.commit()

        assets = db.scalars(select(ClipAsset)).all()
        assert len(assets) == 2
        assert {a.source_id for a in assets} == {mat.id}
        imports = db.scalars(select(ClipLibraryImport)).all()
        assert len(imports) == 1 and imports[0].source_id == mat.id
        terms = db.scalars(select(ClipIntentTerm)).all()
        assert len(terms) == 1
