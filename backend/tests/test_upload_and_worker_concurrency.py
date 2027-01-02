"""Tests for multi-user upload resilience, 2MB streaming chunks, instant SHA-256 dedup,
worker material slot isolation, fair multi-user scheduling, and cloud semaphores."""
from __future__ import annotations

import hashlib
import io
import threading
import time
from datetime import timedelta
from types import SimpleNamespace

import pytest
from fastapi import HTTPException, UploadFile
from sqlalchemy import create_engine
from sqlalchemy.orm import sessionmaker

from app import clip_worker
from app.models import Base, Brand, BrandSpu, ClipJob, ClipSource, ClipUpload, User, utcnow_naive
from app.schemas.clip_lab import ClipUploadIn
from app.services import clip_lab_storage as storage
from app.services.v1_engine import clean_v1, model_adapter


def _make_memory_db(tmp_path, monkeypatch):
    monkeypatch.setattr(storage.settings, "CLIP_MEDIA_ROOT", str(tmp_path))
    eng = create_engine("sqlite:///:memory:", connect_args={"check_same_thread": False})
    Base.metadata.create_all(eng)
    Session = sessionmaker(bind=eng, expire_on_commit=False)
    with Session() as db:
        u1 = User(username="alice", display_name="Alice", password_hash="x", is_active=True)
        u2 = User(username="bob", display_name="Bob", password_hash="x", is_active=True)
        b = Brand(code="b1", name="Brand 1", is_active=True)
        db.add_all([u1, u2, b])
        db.flush()
        spu = BrandSpu(brand_id=b.id, name="SPU 1", is_active=True)
        db.add(spu)
        db.commit()
        return eng, Session, u1.id, u2.id, b.id, spu.id


def test_chunk_size_is_2mb_and_schema_validates_sha256():
    assert storage.CHUNK_SIZE == 2 * 1024 * 1024
    valid_sha = "A" * 64
    item = ClipUploadIn(
        brand_id=1, spu_id=1, filename="clip.mp4", size_bytes=1024, batch_id="b1",
        content_sha256=valid_sha,
    )
    assert item.content_sha256 == "a" * 64
    with pytest.raises(ValueError):
        ClipUploadIn(
            brand_id=1, spu_id=1, filename="clip.mp4", size_bytes=1024, batch_id="b1",
            content_sha256="not-a-sha",
        )


def test_streaming_write_part_exact_and_bounds(tmp_path, monkeypatch):
    _eng, Session, u1_id, _u2_id, b_id, spu_id = _make_memory_db(tmp_path, monkeypatch)
    raw = b"x" * 1024 + b"y" * 512
    with Session() as db:
        up = ClipUpload(
            destination="benchmark", brand_id=b_id, spu_id=spu_id, created_by=u1_id,
            original_name="a.mp4", batch_id="b1", size_bytes=len(raw),
            upload_key="k1" * 16, expires_at=utcnow_naive() + timedelta(days=1),
        )
        db.add(up)
        db.commit()
        # Exact write succeeds and idempotent retransmission succeeds
        storage.write_part(up, 0, UploadFile(filename="p", file=io.BytesIO(raw)))
        storage.write_part(up, 0, UploadFile(filename="p", file=io.BytesIO(raw)))
        # Mismatched retransmission returns 409
        with pytest.raises(HTTPException) as exc_conflict:
            storage.write_part(up, 0, UploadFile(filename="p", file=io.BytesIO(b"z" * len(raw))))
        assert exc_conflict.value.status_code == 409
        # Undersize / oversize returns 400
        with pytest.raises(HTTPException) as exc_short:
            storage.write_part(up, 0, UploadFile(filename="p", file=io.BytesIO(b"short")))
        assert exc_short.value.status_code == 400
        with pytest.raises(HTTPException) as exc_long:
            storage.write_part(up, 0, UploadFile(filename="p", file=io.BytesIO(raw + b"!")))
        assert exc_long.value.status_code == 400


def test_upload_part_slot_enforces_user_and_global_limits(monkeypatch):
    monkeypatch.setattr(storage, "MAX_USER_UPLOAD_PARTS", 2)
    monkeypatch.setattr(storage, "MAX_GLOBAL_UPLOAD_PARTS", 3)
    with storage.upload_part_slot(101, wait_timeout=0.05):
        with storage.upload_part_slot(101, wait_timeout=0.05):
            # 3rd concurrent slot for same user raises 429 with Retry-After
            with pytest.raises(HTTPException) as exc_user:
                with storage.upload_part_slot(101, wait_timeout=0.05):
                    pass
            assert exc_user.value.status_code == 429
            assert exc_user.value.headers.get("Retry-After") == "2"
            # Another user can take the 3rd global slot
            with storage.upload_part_slot(202, wait_timeout=0.05):
                # 4th global slot raises 429
                with pytest.raises(HTTPException) as exc_global:
                    with storage.upload_part_slot(303, wait_timeout=0.05):
                        pass
                assert exc_global.value.status_code == 429
    # Slots released cleanly
    with storage.upload_part_slot(101, wait_timeout=0.05):
        pass


def test_try_instant_duplicate_active_vs_deleted(tmp_path, monkeypatch):
    _eng, Session, u1_id, _u2_id, b_id, spu_id = _make_memory_db(tmp_path, monkeypatch)
    sha = hashlib.sha256(b"video-content").hexdigest()
    sha_del = hashlib.sha256(b"deleted-video").hexdigest()
    with Session() as db:
        active_src = ClipSource(
            destination="benchmark", brand_id=b_id, spu_id=spu_id, created_by=u1_id,
            original_name="existing.mp4", content_sha256=sha, size_bytes=1234, storage_key="Originals/1/1/a.video",
        )
        deleted_src = ClipSource(
            destination="benchmark", brand_id=b_id, spu_id=spu_id, created_by=u1_id,
            original_name="deleted.mp4", content_sha256=sha_del, size_bytes=1234,
            storage_key="Originals/1/1/b.video", removed_at=utcnow_naive(),
        )
        db.add_all([active_src, deleted_src])
        db.commit()

        up_dup = ClipUpload(
            destination="benchmark", brand_id=b_id, spu_id=spu_id, created_by=u1_id,
            original_name="reupload.mp4", batch_id="b1", size_bytes=1234,
            upload_key="d1" * 16, expires_at=utcnow_naive() + timedelta(days=1),
        )
        db.add(up_dup)
        db.commit()
        res = storage.try_instant_duplicate(db, up_dup, sha)
        assert res is not None
        assert res.instant_duplicate is True
        assert res.source_id == active_src.id
        assert res.existing_name == "existing.mp4"
        assert res.existing_creator_name == "Alice"
        assert up_dup.source_id == active_src.id
        assert up_dup.duplicate is True

        # Removed/deleted source must NOT trigger instant duplicate (needs normal upload to restore/re-analyze)
        up_del = ClipUpload(
            destination="benchmark", brand_id=b_id, spu_id=spu_id, created_by=u1_id,
            original_name="deleted.mp4", batch_id="b1", size_bytes=1234,
            upload_key="d2" * 16, expires_at=utcnow_naive() + timedelta(days=1),
        )
        db.add(up_del)
        db.commit()
        assert storage.try_instant_duplicate(db, up_del, sha_del) is None


def test_worker_claim_material_cap_and_user_fairness(tmp_path, monkeypatch):
    _eng, Session, u1_id, u2_id, b_id, spu_id = _make_memory_db(tmp_path, monkeypatch)
    monkeypatch.setattr(clip_worker.database, "SessionLocal", Session)
    now = utcnow_naive()

    with Session() as db:
        def _add_src_job(uid, dest, sha_tag, status="queued"):
            s = ClipSource(
                destination=dest, brand_id=b_id, spu_id=spu_id, created_by=uid,
                original_name=f"{sha_tag}.mp4", content_sha256=hashlib.sha256(sha_tag.encode()).hexdigest(),
                size_bytes=100, storage_key=f"Originals/{sha_tag}.video",
            )
            db.add(s)
            db.flush()
            j = ClipJob(
                source_id=s.id, created_by=uid, kind="analyze", status=status,
                lease_until=(now + timedelta(minutes=5)) if status == "processing" else None,
            )
            db.add(j)
            db.flush()
            return j.id

        # 2 material jobs already processing by Alice
        _add_src_job(u1_id, "material", "m_run1", status="processing")
        _add_src_job(u1_id, "material", "m_run2", status="processing")
        # Queued: 3rd material by Alice (lower id), benchmark by Alice (mid id), benchmark by Bob (highest id)
        m_q = _add_src_job(u1_id, "material", "m_q3")
        a_bench_q = _add_src_job(u1_id, "benchmark", "a_bench")
        b_bench_q = _add_src_job(u2_id, "benchmark", "b_bench")
        db.commit()

    # Claim 1: Bob has 0 running jobs vs Alice's 2 -> Bob's benchmark MUST be claimed before Alice's jobs!
    c1 = clip_worker._claim(max_material=2)
    assert c1 is not None and c1[0] == b_bench_q

    # Claim 2: Material cap (2) is full, so 3rd material is skipped and Alice's benchmark takes the fast lane!
    c2 = clip_worker._claim(max_material=2)
    assert c2 is not None and c2[0] == a_bench_q

    # Claim 3: Only 3rd material remains, cap=2 still full -> returns None
    assert clip_worker._claim(max_material=2) is None

    # With higher cap=3, 3rd material can be claimed
    c3 = clip_worker._claim(max_material=3)
    assert c3 is not None and c3[0] == m_q


def test_cloud_concurrency_semaphores_exist():
    assert isinstance(model_adapter.LLM_CONCURRENCY_SEM, threading.Semaphore)
    assert isinstance(clean_v1.MEDIAKIT_ERASE_SEM, threading.Semaphore)
    assert isinstance(storage.UPLOAD_MERGE_SEM, threading.Semaphore)
    assert clip_worker.MAX_WORKERS == 4
    assert clip_worker.MAX_MATERIAL_WORKERS == 2
