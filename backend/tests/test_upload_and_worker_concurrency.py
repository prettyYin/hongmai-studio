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


def test_per_user_benchmark_dedup_smart_clone_and_material_global_dedup(tmp_path, monkeypatch):
    from sqlalchemy import select
    from app.models import ClipFrameworkRevision, ClipRevision

    _eng, Session, alice_id, bob_id, b_id, spu_id = _make_memory_db(tmp_path, monkeypatch)
    raw = b"shared-benchmark-video-bytes"
    sha = hashlib.sha256(raw).hexdigest()

    with Session() as db:
        # 1. Alice uploads & completes analysis on a benchmark source
        alice_orig_key = "Originals/1/1/alice.video"
        alice_orig_path = storage.media_path(alice_orig_key)
        alice_orig_path.parent.mkdir(parents=True, exist_ok=True)
        alice_orig_path.write_bytes(raw)
        alice_wk = "FrameIndexes/1/alicework"
        alice_dir = storage.media_path(alice_wk)
        alice_dir.mkdir(parents=True, exist_ok=True)
        (alice_dir / "index.json").write_text('{"frame_times_ms":[0,33],"fps":30,"frame_count":2}', encoding="utf-8")
        (alice_dir / "preview.mp4").write_bytes(b"preview-bytes")
        (alice_dir / "cover.jpg").write_bytes(b"cover-bytes")

        alice_src = ClipSource(
            destination="benchmark", brand_id=b_id, spu_id=spu_id, created_by=alice_id,
            original_name="alice.mp4", content_sha256=sha, size_bytes=len(raw),
            storage_key=alice_orig_key, work_key=alice_wk, version=1,
            stream_info={"fps": 30.0, "frame_count": 2, "duration_ms": 66},
        )
        db.add(alice_src)
        db.flush()
        alice_rev = ClipRevision(source_id=alice_src.id, version=1, kind="original", cuts=[1], created_by=alice_id)
        db.add(alice_rev)
        db.flush()
        alice_fw = ClipFrameworkRevision(
            source_id=alice_src.id, user_id=alice_id, version=1, revision_id=alice_rev.id,
            kind="analysis", payload={"schema_version": "1.1.0", "frameworks": [{"id": "F1"}], "summary": {"ok": True}},
        )
        db.add(alice_fw)
        db.add(ClipJob(source_id=alice_src.id, created_by=alice_id, kind="analyze", status="ready", revision_id=alice_rev.id, progress=100))
        db.commit()

        # 2. Same user (Alice) re-uploading MUST be blocked as instant_duplicate
        up_alice_dup = ClipUpload(
            destination="benchmark", brand_id=b_id, spu_id=spu_id, created_by=alice_id,
            original_name="alice_dup.mp4", batch_id="b1", size_bytes=len(raw),
            upload_key="aa" * 16, expires_at=utcnow_naive() + timedelta(days=1),
        )
        db.add(up_alice_dup)
        db.commit()
        dup_out = storage.try_instant_duplicate(db, up_alice_dup, sha)
        assert dup_out is not None and dup_out.instant_duplicate is True and dup_out.source_id == alice_src.id

        # 3. Different user (Bob) uploading SAME benchmark video MUST smart-clone an independent ready copy
        up_bob = ClipUpload(
            destination="benchmark", brand_id=b_id, spu_id=spu_id, created_by=bob_id,
            original_name="bob_copy.mp4", batch_id="b2", size_bytes=len(raw),
            upload_key="bb" * 16, expires_at=utcnow_naive() + timedelta(days=1),
        )
        db.add(up_bob)
        db.commit()
        clone_out = storage.try_instant_duplicate(db, up_bob, sha)
        assert clone_out is not None
        assert clone_out.instant_cloned is True
        assert clone_out.instant_duplicate is False
        assert clone_out.source_id is not None and clone_out.source_id != alice_src.id

        bob_src = db.get(ClipSource, clone_out.source_id)
        assert bob_src.created_by == bob_id
        assert bob_src.storage_key != alice_src.storage_key
        assert bob_src.work_key != alice_src.work_key
        bob_job = db.scalar(select(ClipJob).where(ClipJob.source_id == bob_src.id, ClipJob.kind == "analyze"))
        assert bob_job is not None and bob_job.status == "ready"
        assert bob_job.result.get("cloned_from") == alice_src.id

        # Mutating Bob's JSON metadata or deleting Bob's media MUST NOT affect Alice's copy
        bob_index = storage.media_path(bob_src.work_key) / "index.json"
        bob_index.write_text('{"mutated":true}', encoding="utf-8")
        assert "mutated" not in (alice_dir / "index.json").read_text(encoding="utf-8")
        storage.media_path(bob_src.storage_key).unlink()
        assert alice_orig_path.is_file()

        # 4. Different user (Bob) uploading benchmark while donor is still queued -> normal upload allowed (no clone, no conflict)
        pending_raw = b"pending-video-bytes"
        pending_sha = hashlib.sha256(pending_raw).hexdigest()
        up_p1 = ClipUpload(
            destination="benchmark", brand_id=b_id, spu_id=spu_id, created_by=alice_id,
            original_name="p.mp4", batch_id="p1", size_bytes=len(pending_raw),
            upload_key="p1" * 16, expires_at=utcnow_naive() + timedelta(days=1),
        )
        db.add(up_p1)
        db.commit()
        pdir1 = storage.media_path(f"Cache/uploads/{up_p1.upload_key}")
        pdir1.mkdir(parents=True, exist_ok=True)
        (pdir1 / "0.part").write_bytes(pending_raw)
        r_p1 = storage.finish_upload(db, up_p1)
        assert r_p1.duplicate is False

        up_p2 = ClipUpload(
            destination="benchmark", brand_id=b_id, spu_id=spu_id, created_by=bob_id,
            original_name="p_bob.mp4", batch_id="p2", size_bytes=len(pending_raw),
            upload_key="p2" * 16, expires_at=utcnow_naive() + timedelta(days=1),
        )
        db.add(up_p2)
        db.commit()
        assert storage.try_instant_duplicate(db, up_p2, pending_sha) is None
        pdir2 = storage.media_path(f"Cache/uploads/{up_p2.upload_key}")
        pdir2.mkdir(parents=True, exist_ok=True)
        (pdir2 / "0.part").write_bytes(pending_raw)
        r_p2 = storage.finish_upload(db, up_p2)
        assert r_p2.duplicate is False and r_p2.source_id != r_p1.source_id

        # 5. Material (原料库) MUST remain globally deduplicated across users
        mat_raw = b"material-global-video"
        mat_sha = hashlib.sha256(mat_raw).hexdigest()
        mat_src = ClipSource(
            destination="material", brand_id=b_id, spu_id=spu_id, created_by=alice_id,
            original_name="mat.mp4", content_sha256=mat_sha, size_bytes=len(mat_raw),
            storage_key="Originals/1/1/mat.video",
        )
        db.add(mat_src)
        db.commit()
        up_mat_bob = ClipUpload(
            destination="material", brand_id=b_id, spu_id=spu_id, created_by=bob_id,
            original_name="mat_bob.mp4", batch_id="m1", size_bytes=len(mat_raw),
            upload_key="mm" * 16, expires_at=utcnow_naive() + timedelta(days=1),
        )
        db.add(up_mat_bob)
        db.commit()
        mat_dup = storage.try_instant_duplicate(db, up_mat_bob, mat_sha)
        assert mat_dup is not None and mat_dup.instant_duplicate is True and mat_dup.source_id == mat_src.id

