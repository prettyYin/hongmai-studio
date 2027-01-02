"""Tests for SHA-256 duplicate upload metadata and cancelled/deleted/removed auto-recovery."""
from __future__ import annotations

import hashlib
from pathlib import Path

import pytest
from sqlalchemy import create_engine, select
from sqlalchemy.orm import sessionmaker
from sqlalchemy.pool import StaticPool

from app.config import settings
from app.models import (
    Base,
    Brand,
    BrandSpu,
    ClipJob,
    ClipLibraryImport,
    ClipRevision,
    ClipSource,
    ClipUpload,
    User,
    utcnow_naive,
)
from app.services.clip_lab_storage import finish_upload, media_path


@pytest.fixture()
def env(tmp_path: Path, monkeypatch: pytest.MonkeyPatch):
    monkeypatch.setattr(settings, "CLIP_MEDIA_ROOT", str(tmp_path))
    engine = create_engine(
        "sqlite:///:memory:",
        connect_args={"check_same_thread": False},
        poolclass=StaticPool,
        future=True,
    )
    Base.metadata.create_all(bind=engine)
    Session = sessionmaker(bind=engine, autoflush=False, autocommit=False)
    db = Session()

    brand = Brand(code="B1", name="三资堂", sort_order=1, is_active=True)
    db.add(brand)
    db.flush()
    spu = BrandSpu(brand_id=brand.id, name="遮瑕液", sort_order=1, is_active=True)
    user_a = User(username="zhangsan", display_name="张三", password_hash="x", is_active=True, is_deleted=False)
    user_b = User(username="lisi", display_name="李四", password_hash="x", is_active=True, is_deleted=False)
    db.add_all([spu, user_a, user_b])
    db.commit()

    def make_upload(
        data: bytes,
        filename: str,
        *,
        destination: str = "material",
        user_id: int | None = None,
        batch_id: str = "batch-1",
    ) -> ClipUpload:
        uid = user_id if user_id is not None else user_a.id
        upload_key = hashlib.md5(f"{batch_id}:{filename}:{uid}:{len(data)}:{utcnow_naive().timestamp()}".encode()).hexdigest()
        up = ClipUpload(
            batch_id=batch_id,
            destination=destination,
            platform_code="kuaishou",
            upload_key=upload_key,
            brand_id=brand.id,
            spu_id=spu.id,
            created_by=uid,
            original_name=filename,
            size_bytes=len(data),
            expires_at=utcnow_naive(),
        )
        db.add(up)
        db.commit()
        db.refresh(up)
        part_dir = media_path(f"Cache/uploads/{upload_key}")
        part_dir.mkdir(parents=True, exist_ok=True)
        (part_dir / "0.part").write_bytes(data)
        return up

    try:
        yield db, brand, spu, user_a, user_b, make_upload
    finally:
        db.close()
        engine.dispose()


@pytest.mark.parametrize("destination", ["material", "benchmark"])
def test_exact_duplicate_returns_existing_metadata(env, destination: str):
    db, _brand, _spu, user_a, user_b, make_upload = env
    payload = b"video-bytes-" + destination.encode()

    first_up = make_upload(payload, "原始视频A.mp4", destination=destination, user_id=user_a.id, batch_id="b1")
    first_res = finish_upload(db, first_up)
    assert first_res.duplicate is False
    assert first_res.restored is False
    assert first_res.existing_name is None

    # Same name re-upload by same user
    dup_same = make_upload(payload, "原始视频A.mp4", destination=destination, user_id=user_a.id, batch_id="b2")
    dup_same_res = finish_upload(db, dup_same)
    assert dup_same_res.duplicate is True
    assert dup_same_res.restored is False
    assert dup_same_res.source_id == first_res.source_id
    assert dup_same_res.existing_name == "原始视频A.mp4"
    assert dup_same_res.existing_creator_name == "张三"
    assert dup_same_res.existing_created_at is not None

    # Renamed file re-upload by another user
    dup_renamed = make_upload(payload, "改名后的B.mp4", destination=destination, user_id=user_b.id, batch_id="b3")
    dup_renamed_res = finish_upload(db, dup_renamed)
    sources = list(db.scalars(select(ClipSource)))
    jobs = list(db.scalars(select(ClipJob)))
    if destination == "material":
        assert dup_renamed_res.duplicate is True
        assert dup_renamed_res.restored is False
        assert dup_renamed_res.source_id == first_res.source_id
        assert dup_renamed_res.existing_name == "原始视频A.mp4"
        assert dup_renamed_res.existing_creator_name == "张三"
        assert dup_renamed_res.existing_created_at is not None

        # Idempotency: calling finish_upload again on the same duplicate upload returns metadata
        idem_res = finish_upload(db, dup_renamed)
        assert idem_res.duplicate is True
        assert idem_res.existing_name == "原始视频A.mp4"
        assert idem_res.existing_creator_name == "张三"
        assert len(sources) == 1
        assert len(jobs) == 1
    else:
        # Per-user benchmark isolation: User B gets an independent ClipSource copy
        assert dup_renamed_res.duplicate is False
        assert dup_renamed_res.restored is False
        assert dup_renamed_res.source_id != first_res.source_id
        assert len(sources) == 2
        assert len(jobs) == 2


def test_reupload_cancelled_analyze_auto_recovers(env):
    db, _brand, _spu, user_a, user_b, make_upload = env
    payload = b"cancelled-analyze-bytes"

    first_res = finish_upload(db, make_upload(payload, "先传后取消.mp4", destination="material", user_id=user_a.id, batch_id="b1"))
    job = db.scalar(select(ClipJob).where(ClipJob.source_id == first_res.source_id, ClipJob.kind == "analyze"))
    assert job is not None
    job.status = "cancelled"
    job.progress = 0
    db.commit()

    second_res = finish_upload(db, make_upload(payload, "重传新名字.mp4", destination="material", user_id=user_b.id, batch_id="b2"))
    assert second_res.duplicate is False
    assert second_res.restored is True
    assert second_res.source_id == first_res.source_id

    src = db.get(ClipSource, first_res.source_id)
    db.refresh(src)
    db.refresh(job)
    assert src.original_name == "重传新名字.mp4"
    assert src.created_by == user_b.id
    assert job.status == "queued"
    assert job.created_by == user_b.id


def test_reupload_cancelled_catalog_import_auto_recovers(env):
    db, _brand, _spu, user_a, user_b, make_upload = env
    payload = b"cancelled-catalog-bytes"

    first_res = finish_upload(db, make_upload(payload, "原入库视频.mp4", destination="material", user_id=user_a.id, batch_id="b1"))
    src = db.get(ClipSource, first_res.source_id)
    src.version = 1
    rev = ClipRevision(source_id=src.id, version=1, kind="original", cuts=[0, 30], created_by=user_a.id)
    db.add(rev)
    db.flush()
    imp = ClipLibraryImport(
        source_id=src.id,
        revision_id=rev.id,
        fingerprint="fp-1",
        status="cancelled",
        progress=0,
        count=0,
        errors=[],
    )
    db.add(imp)
    analyze_job = db.scalar(select(ClipJob).where(ClipJob.source_id == src.id, ClipJob.kind == "analyze"))
    analyze_job.status = "ready"
    db.commit()

    second_res = finish_upload(db, make_upload(payload, "再传一次.mp4", destination="material", user_id=user_b.id, batch_id="b2"))
    assert second_res.duplicate is False
    assert second_res.restored is True
    assert second_res.source_id == first_res.source_id

    db.refresh(src)
    db.refresh(imp)
    assert src.original_name == "再传一次.mp4"
    assert src.created_by == user_b.id
    assert imp.status == "queued"
    cat_jobs = list(
        db.scalars(
            select(ClipJob).where(
                ClipJob.source_id == src.id,
                ClipJob.revision_id == rev.id,
                ClipJob.kind == "catalog_v1",
                ClipJob.status == "queued",
            )
        )
    )
    assert len(cat_jobs) == 1


def test_reupload_soft_deleted_material_auto_recovers_and_restores_file(env):
    db, _brand, _spu, user_a, user_b, make_upload = env
    payload = b"soft-deleted-material-bytes"

    first_res = finish_upload(db, make_upload(payload, "已删素材.mp4", destination="material", user_id=user_a.id, batch_id="b1"))
    src = db.get(ClipSource, first_res.source_id)
    stored_path = media_path(src.storage_key)
    assert stored_path.is_file()
    stored_path.unlink()  # Simulate missing disk file
    src.deleted_at = utcnow_naive()
    src.deleted_by = user_a.id
    src.removed_at = utcnow_naive()
    analyze_job = db.scalar(select(ClipJob).where(ClipJob.source_id == src.id, ClipJob.kind == "analyze"))
    analyze_job.status = "ready"
    db.commit()

    second_res = finish_upload(db, make_upload(payload, "恢复素材.mp4", destination="material", user_id=user_b.id, batch_id="b2"))
    assert second_res.duplicate is False
    assert second_res.restored is True
    assert second_res.source_id == first_res.source_id

    db.refresh(src)
    assert src.deleted_at is None
    assert src.deleted_by is None
    assert src.removed_at is None
    assert src.original_name == "恢复素材.mp4"
    assert src.created_by == user_b.id
    assert stored_path.is_file()
    assert stored_path.read_bytes() == payload

    queued_jobs = list(
        db.scalars(
            select(ClipJob).where(
                ClipJob.source_id == src.id,
                ClipJob.kind == "analyze",
                ClipJob.status == "queued",
            )
        )
    )
    assert len(queued_jobs) == 1


def test_reupload_removed_benchmark_auto_recovers_and_restores_file(env):
    db, _brand, _spu, user_a, user_b, make_upload = env
    payload = b"removed-benchmark-bytes"

    first_res = finish_upload(db, make_upload(payload, "已移除原片.mp4", destination="benchmark", user_id=user_a.id, batch_id="b1"))
    src = db.get(ClipSource, first_res.source_id)
    stored_path = media_path(src.storage_key)
    stored_path.unlink()
    src.removed_at = utcnow_naive()
    analyze_job = db.scalar(select(ClipJob).where(ClipJob.source_id == src.id, ClipJob.kind == "analyze"))
    analyze_job.status = "cancelled"
    db.commit()

    second_res = finish_upload(db, make_upload(payload, "重新导入原片.mp4", destination="benchmark", user_id=user_a.id, batch_id="b2"))
    assert second_res.duplicate is False
    assert second_res.restored is True
    assert second_res.source_id == first_res.source_id

    db.refresh(src)
    assert src.removed_at is None
    assert src.original_name == "重新导入原片.mp4"
    assert src.created_by == user_a.id
    queued_jobs = list(
        db.scalars(
            select(ClipJob).where(
                ClipJob.source_id == src.id,
                ClipJob.kind == "analyze",
                ClipJob.status == "queued",
            )
        )
    )
    assert len(queued_jobs) == 1
    assert queued_jobs[0].created_by == user_a.id
    assert stored_path.is_file()
    assert stored_path.read_bytes() == payload


def test_reupload_removed_ready_benchmark_queues_fresh_analysis_and_fewshot_excludes_removed(env):
    from app.clip_worker import _load_few_shot_examples
    from app.models import ClipFrameworkRevision

    db, _brand, _spu, user_a, user_b, make_upload = env
    payload = b"removed-ready-benchmark-bytes"

    first_res = finish_upload(db, make_upload(payload, "旧版分析原片.mp4", destination="benchmark", user_id=user_a.id, batch_id="b1"))
    src = db.get(ClipSource, first_res.source_id)
    src.version = 1
    rev = ClipRevision(source_id=src.id, version=1, kind="confirmed", cuts=[0, 30], created_by=user_a.id)
    db.add(rev)
    db.flush()
    db.add(ClipFrameworkRevision(
        source_id=src.id,
        user_id=user_a.id,
        version=1,
        revision_id=rev.id,
        kind="confirmed",
        payload={"schema_version": "1.1.0", "frameworks": []},
    ))
    old_job = db.scalar(select(ClipJob).where(ClipJob.source_id == src.id, ClipJob.kind == "analyze"))
    old_job.status = "ready"
    src.removed_at = utcnow_naive()
    db.commit()

    # Removed source must NOT leak into few-shot examples for another source
    other_src = ClipSource(
        brand_id=src.brand_id,
        spu_id=src.spu_id,
        created_by=user_b.id,
        original_name="other.mp4",
        content_sha256="f" * 64,
        destination="benchmark",
        size_bytes=123,
        storage_key="Originals/other.mp4",
    )
    db.add(other_src)
    db.commit()
    assert _load_few_shot_examples(db, other_src) == []

    # Re-uploading a logically removed READY source by the SAME user MUST create a brand-new queued analyze job
    second_res = finish_upload(db, make_upload(payload, "重传重跑原片.mp4", destination="benchmark", user_id=user_a.id, batch_id="b2"))
    assert second_res.duplicate is False
    assert second_res.restored is True
    assert second_res.source_id == first_res.source_id

    jobs = list(db.scalars(select(ClipJob).where(ClipJob.source_id == src.id, ClipJob.kind == "analyze").order_by(ClipJob.id)))
    assert len(jobs) == 2
    assert jobs[0].status == "ready"
    assert jobs[1].status == "queued"
    assert jobs[1].created_by == user_a.id

