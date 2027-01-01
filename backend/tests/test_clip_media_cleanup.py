"""Tests for immediate reference-checked physical disk cleanup in Clip Lab."""
from __future__ import annotations

import hashlib
from pathlib import Path

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import create_engine, select
from sqlalchemy.orm import sessionmaker
from sqlalchemy.pool import StaticPool

from app.api.deps import get_db
from app.config import settings
from app.core.security import create_access_token
from app.models import (
    Base,
    Brand,
    BrandSpu,
    ClipAsset,
    ClipJob,
    ClipLibraryImport,
    ClipRevision,
    ClipSource,
    ClipUpload,
    Role,
    User,
    utcnow_naive,
)
from app.models.clip_studio import ClipOutput, ClipPlacement
from app.seed import seed_database
from app.services.clip_lab_storage import finish_upload, media_path
from scripts import purge_deleted_clip_media


def _touch(path: Path, data: bytes = b"dummy") -> Path:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_bytes(data)
    return path


def _make_asset(db, source: ClipSource, *, active: bool = True, seq: int = 1) -> ClipAsset:
    rev = db.scalar(select(ClipRevision).where(ClipRevision.source_id == source.id).limit(1))
    rev_id = rev.id if rev is not None else 1
    asset = ClipAsset(
        source_key=f"sk-{source.id}-{seq}-{id(source)}",
        source_id=source.id,
        spu_id=source.spu_id,
        revision_id=rev_id,
        created_by=source.created_by,
        kind="shot",
        active=active,
        original=True,
        start_frame=(seq - 1) * 30,
        end_frame=seq * 30,
        first_shot=seq,
        last_shot=seq,
        duration_ms=2000,
        slices=[],
        name=f"镜头{seq}",
        display_name=f"镜头{seq}",
        name_key=f"nk-{seq}",
        category="使用实操",
    )
    db.add(asset)
    db.flush()
    return asset


@pytest.fixture()
def env(tmp_path: Path, monkeypatch: pytest.MonkeyPatch):
    monkeypatch.setattr(settings, "CLIP_MEDIA_ROOT", str(tmp_path))
    monkeypatch.setattr(settings, "CLIP_LAB_DEV", False)

    db_file = tmp_path / "test.db"
    db_url = f"sqlite:///{db_file.as_posix()}"
    engine = create_engine(
        db_url,
        connect_args={"check_same_thread": False},
        future=True,
    )
    Base.metadata.create_all(bind=engine)
    Session = sessionmaker(bind=engine, autoflush=False, autocommit=False)
    db = Session()
    seed_database(db)

    from app.main import app

    def _override_db():
        s = Session()
        try:
            yield s
        finally:
            s.close()

    app.dependency_overrides[get_db] = _override_db

    brand = db.scalar(select(Brand).where(Brand.code == "CENSTO"))
    assert brand is not None
    spu = BrandSpu(brand_id=brand.id, name="遮瑕液", sort_order=1, is_active=True)
    db.add(spu)
    db.flush()

    admin = db.scalar(select(User).where(User.username == "admin"))
    ops_role = db.scalar(select(Role).where(Role.code == "operation_specialist"))
    assert admin is not None and ops_role is not None

    user_a = User(
        username="owner_a",
        display_name="上传人A",
        password_hash="x",
        is_active=True,
        is_deleted=False,
    )
    user_b = User(
        username="other_b",
        display_name="其他人B",
        password_hash="x",
        is_active=True,
        is_deleted=False,
    )
    user_a.roles.append(ops_role)
    user_b.roles.append(ops_role)
    user_a.brands.append(brand)
    user_b.brands.append(brand)
    db.add_all([user_a, user_b])
    db.commit()

    def headers(user: User) -> dict[str, str]:
        role_codes = [r.code for r in user.roles]
        tok, _ = create_access_token(user.id, user.username, role_codes)
        return {"Authorization": f"Bearer {tok}"}

    def make_source(
        *,
        destination: str = "benchmark",
        owner: User = user_a,
        tag: str = "src1",
        with_revision: bool = True,
    ) -> ClipSource:
        sha = hashlib.sha256(f"{destination}:{tag}".encode()).hexdigest()
        storage_key = f"Originals/{brand.id}/{spu.id}/{tag}.video"
        src = ClipSource(
            destination=destination,
            platform_code="kuaishou",
            brand_id=brand.id,
            spu_id=spu.id,
            original_name=f"{tag}.mp4",
            content_sha256=sha,
            storage_key=storage_key,
            size_bytes=1024,
            created_by=owner.id,
            version=1,
        )
        db.add(src)
        db.flush()
        work_key = f"FrameIndexes/{src.id}/wk-{tag}"
        src.work_key = work_key
        _touch(tmp_path / storage_key, b"video-content-" + tag.encode())
        _touch(tmp_path / work_key / "index.json", b"{}")
        _touch(tmp_path / f"CleanV1/{src.id}/v1/clean.mp4", b"clean")
        _touch(tmp_path / f"Clean/{src.id}/v1/clean.mp4", b"clean-old")
        _touch(tmp_path / f"Cache/remix-speech/{src.id}/voice.wav", b"wav")
        if with_revision:
            rev = ClipRevision(
                source_id=src.id,
                version=1,
                kind="original",
                cuts=[0, 30],
                created_by=owner.id,
            )
            db.add(rev)
            db.flush()
            db.add(
                ClipJob(
                    source_id=src.id,
                    revision_id=rev.id,
                    kind="analyze",
                    status="ready",
                    progress=100,
                    created_by=owner.id,
                )
            )
        db.commit()
        return src

    client = TestClient(app)
    try:
        yield {
            "client": client,
            "db": db,
            "Session": Session,
            "db_url": db_url,
            "tmp": tmp_path,
            "brand": brand,
            "spu": spu,
            "admin": admin,
            "user_a": user_a,
            "user_b": user_b,
            "headers": headers,
            "make_source": make_source,
        }
    finally:
        app.dependency_overrides.pop(get_db, None)
        db.close()
        engine.dispose()


def test_delete_benchmark_source_purges_disk_and_clears_work_key(env):
    db, tmp = env["db"], env["tmp"]
    src = env["make_source"](destination="benchmark", tag="bm-del")
    work_dir = tmp / src.work_key

    resp = env["client"].post(
        "/api/v1/clip-lab/sources/delete",
        json={"ids": [src.id]},
        headers=env["headers"](env["user_a"]),
    )
    assert resp.status_code == 200
    body = resp.json()
    assert body["deleted"] == 1
    assert body["bytes_freed"] > 0

    db.expire_all()
    reloaded = db.scalar(
        select(ClipSource).where(ClipSource.id == src.id).execution_options(include_deleted=True)
    )
    assert reloaded is not None
    assert reloaded.removed_at is not None
    assert reloaded.work_key is None
    assert not (tmp / src.storage_key).exists()
    assert not work_dir.exists()
    assert not (tmp / f"CleanV1/{src.id}").exists()
    assert not (tmp / f"Clean/{src.id}").exists()
    assert not (tmp / f"Cache/remix-speech/{src.id}").exists()


def test_delete_processing_source_returns_409_and_keeps_files(env):
    db, tmp = env["db"], env["tmp"]
    src = env["make_source"](destination="benchmark", tag="bm-busy")
    job = db.scalar(select(ClipJob).where(ClipJob.source_id == src.id))
    assert job is not None
    job.status = "processing"
    db.commit()

    resp = env["client"].post(
        "/api/v1/clip-lab/sources/delete",
        json={"ids": [src.id]},
        headers=env["headers"](env["user_a"]),
    )
    assert resp.status_code == 409
    assert (tmp / src.storage_key).exists()
    assert (tmp / src.work_key).exists()


def test_delete_legacy_source_preserves_media_until_last_asset_deleted(env):
    db, tmp = env["db"], env["tmp"]
    src = env["make_source"](destination="legacy", tag="leg-1")
    a1 = _make_asset(db, src, active=True, seq=1)
    _touch(tmp / f"Cache/library/{a1.id}/preview.mp4", b"asset-cache")
    db.commit()

    r1 = env["client"].post(
        "/api/v1/clip-lab/sources/delete",
        json={"ids": [src.id]},
        headers=env["headers"](env["user_a"]),
    )
    assert r1.status_code == 200
    assert (tmp / src.storage_key).exists()
    assert (tmp / f"FrameIndexes/{src.id}").exists()
    assert (tmp / f"Cache/library/{a1.id}").exists()

    # Once its last active asset is deactivated/removed, cleanup purges all source media.
    a1.active = False
    a1.deleted_at = utcnow_naive()
    db.commit()
    from app.services import clip_media_cleanup
    stats = clip_media_cleanup.purge_source_media(db, src)
    assert stats["bytes_freed"] > 0
    assert not (tmp / f"Cache/library/{a1.id}").exists()
    assert not (tmp / src.storage_key).exists()
    assert not (tmp / f"FrameIndexes/{src.id}").exists()


def test_delete_material_assets_purges_source_when_last_asset_removed(env):
    db, tmp = env["db"], env["tmp"]
    src = env["make_source"](destination="material", tag="mat-2")
    a1 = _make_asset(db, src, active=True, seq=1)
    a2 = _make_asset(db, src, active=True, seq=2)
    _touch(tmp / f"Cache/library/{a1.id}/preview.mp4", b"cache-1")
    _touch(tmp / f"Cache/library/{a2.id}/preview.mp4", b"cache-2")
    db.commit()

    r1 = env["client"].post(
        "/api/v1/clip-lab/assets/delete",
        json={"ids": [a1.id]},
        headers=env["headers"](env["user_a"]),
    )
    assert r1.status_code == 200
    assert not (tmp / f"Cache/library/{a1.id}").exists()
    assert (tmp / f"Cache/library/{a2.id}").exists()
    assert (tmp / src.storage_key).exists()
    assert (tmp / f"CleanV1/{src.id}").exists()

    r2 = env["client"].post(
        "/api/v1/clip-lab/assets/delete",
        json={"ids": [a2.id]},
        headers=env["headers"](env["user_a"]),
    )
    assert r2.status_code == 200
    db.expire_all()
    reloaded = db.scalar(
        select(ClipSource).where(ClipSource.id == src.id).execution_options(include_deleted=True)
    )
    assert reloaded is not None and reloaded.deleted_at is not None and reloaded.work_key is None
    assert not (tmp / f"Cache/library/{a2.id}").exists()
    assert not (tmp / src.storage_key).exists()
    assert not (tmp / f"FrameIndexes/{src.id}").exists()
    assert not (tmp / f"CleanV1/{src.id}").exists()


def test_delete_ready_import_permissions_busy_and_purge(env):
    db, tmp = env["db"], env["tmp"]
    src = env["make_source"](destination="material", tag="mat-imp")
    rev = db.scalar(select(ClipRevision).where(ClipRevision.source_id == src.id))
    assert rev is not None
    imp = ClipLibraryImport(
        source_id=src.id,
        revision_id=rev.id,
        fingerprint=f"fp-{src.id}",
        status="ready",
        progress=100,
        count=2,
        errors=[],
    )
    db.add(imp)
    a1 = _make_asset(db, src, active=True, seq=1)
    a2 = _make_asset(db, src, active=True, seq=2)
    _touch(tmp / f"Cache/library/{a1.id}/thumb.jpg", b"t1")
    _touch(tmp / f"Cache/library/{a2.id}/thumb.jpg", b"t2")
    db.commit()

    # Non-owner non-admin gets 403
    forbidden = env["client"].delete(
        f"/api/v1/clip-lab/assets/imports/{src.id}",
        headers=env["headers"](env["user_b"]),
    )
    assert forbidden.status_code == 403

    # Imports API exposes can_delete accurately
    list_owner = env["client"].get(
        "/api/v1/clip-lab/assets/imports",
        params={"page_size": 20},
        headers=env["headers"](env["user_a"]),
    )
    assert list_owner.status_code == 200
    row_owner = next(r for r in list_owner.json()["items"] if r["source_id"] == src.id)
    assert row_owner["can_delete"] is True

    list_other = env["client"].get(
        "/api/v1/clip-lab/assets/imports",
        params={"page_size": 20},
        headers=env["headers"](env["user_b"]),
    )
    row_other = next(r for r in list_other.json()["items"] if r["source_id"] == src.id)
    assert row_other["can_delete"] is False

    # Processing import returns 409
    imp.status = "processing"
    db.commit()
    busy = env["client"].delete(
        f"/api/v1/clip-lab/assets/imports/{src.id}",
        headers=env["headers"](env["user_a"]),
    )
    assert busy.status_code == 409
    imp.status = "ready"
    db.commit()

    # Owner deletes ready import -> purges source + all asset caches
    ok = env["client"].delete(
        f"/api/v1/clip-lab/assets/imports/{src.id}",
        headers=env["headers"](env["user_a"]),
    )
    assert ok.status_code == 200
    body = ok.json()
    assert body["deleted"] is True
    assert body["assets_deleted"] == 2
    assert body["bytes_freed"] > 0
    assert not (tmp / f"Cache/library/{a1.id}").exists()
    assert not (tmp / f"Cache/library/{a2.id}").exists()
    assert not (tmp / src.storage_key).exists()
    assert not (tmp / f"FrameIndexes/{src.id}").exists()
    assert not (tmp / f"CleanV1/{src.id}").exists()


def test_reupload_same_hash_after_physical_delete_restores_cleanly(env):
    db, tmp, brand, spu, user_a = env["db"], env["tmp"], env["brand"], env["spu"], env["user_a"]
    raw = b"reupload-after-purge-bytes"
    sha = hashlib.sha256(raw).hexdigest()
    storage_key = f"Originals/{brand.id}/{spu.id}/reup.video"
    src = ClipSource(
        destination="benchmark",
        platform_code="kuaishou",
        brand_id=brand.id,
        spu_id=spu.id,
        original_name="old.mp4",
        content_sha256=sha,
        storage_key=storage_key,
        work_key="FrameIndexes/999/stale-wk",
        size_bytes=len(raw),
        created_by=user_a.id,
    )
    db.add(src)
    db.flush()
    db.add(
        ClipJob(
            source_id=src.id,
            kind="analyze",
            status="ready",
            progress=100,
            created_by=user_a.id,
        )
    )
    db.commit()
    _touch(tmp / storage_key, raw)

    r_del = env["client"].post(
        "/api/v1/clip-lab/sources/delete",
        json={"ids": [src.id]},
        headers=env["headers"](user_a),
    )
    assert r_del.status_code == 200
    assert not (tmp / storage_key).exists()

    upload_key = hashlib.md5(b"reup-key").hexdigest()
    up = ClipUpload(
        batch_id="b-reup",
        destination="benchmark",
        platform_code="kuaishou",
        upload_key=upload_key,
        brand_id=brand.id,
        spu_id=spu.id,
        created_by=user_a.id,
        original_name="new.mp4",
        size_bytes=len(raw),
        expires_at=utcnow_naive(),
    )
    db.add(up)
    db.commit()
    db.refresh(up)
    _touch(media_path(f"Cache/uploads/{upload_key}/0.part"), raw)

    uploaded = finish_upload(db, up)
    assert uploaded.source_id == src.id
    assert uploaded.restored is True
    assert (tmp / storage_key).read_bytes() == raw

    db.expire_all()
    restored_src = db.get(ClipSource, src.id)
    assert restored_src is not None
    assert restored_src.removed_at is None
    assert restored_src.work_key is None


def test_delete_output_removes_files_and_empty_parent_dir(env):
    db, tmp, user_a = env["db"], env["tmp"], env["user_a"]
    src = env["make_source"](destination="benchmark", tag="out-src")
    job = ClipJob(
        source_id=src.id,
        kind="remix",
        status="ready",
        progress=100,
        created_by=user_a.id,
    )
    db.add(job)
    db.flush()
    folder = f"Remixes/{job.id}/abcdef123456"
    job.result = {"folder": folder, "studio": True}
    _touch(tmp / f"{folder}/movie.mp4", b"movie")
    _touch(tmp / f"{folder}/preview.mp4", b"preview")
    _touch(tmp / f"{folder}/cover.jpg", b"cover")
    out = ClipOutput(
        job_id=job.id,
        user_id=user_a.id,
        source_id=src.id,
        batch="batch-out",
        trial=False,
        submitted=utcnow_naive(),
        estimate=100,
        details={"brand": "三资堂", "product": "遮瑕液", "pictures": "a", "speech": ""},
    )
    db.add(out)
    db.commit()

    resp = env["client"].post(
        "/api/v1/clip-lab/studio/outputs/delete",
        json={"ids": [job.id]},
        headers=env["headers"](user_a),
    )
    assert resp.status_code == 200
    assert resp.json()["deleted"] == 1
    assert resp.json()["bytes_freed"] > 0
    assert not (tmp / folder).exists()
    assert not (tmp / f"Remixes/{job.id}").exists()


def test_purge_deleted_clip_media_script_dry_run_and_apply(env):
    db, tmp, user_a = env["db"], env["tmp"], env["user_a"]
    active_src = env["make_source"](destination="benchmark", tag="keep-me")
    active_asset = _make_asset(db, active_src, active=True, seq=1)
    _touch(tmp / f"Cache/library/{active_asset.id}/keep.mp4", b"keep-cache")
    # Stale superseded FrameIndexes dir on active source
    stale_dir = tmp / f"FrameIndexes/{active_src.id}/old-stale-uuid"
    _touch(stale_dir / "index.json", b"stale")

    # Already soft-deleted source left behind from before physical purge existed
    gone_src = env["make_source"](destination="material", tag="gone-old")
    gone_asset = _make_asset(db, gone_src, active=False, seq=1)
    gone_asset.deleted_at = utcnow_naive()
    gone_src.deleted_at = utcnow_naive()
    _touch(tmp / f"Cache/library/{gone_asset.id}/old.mp4", b"old-cache")

    # Unreferenced orphan dir on disk
    orphan_dir = tmp / "CleanV1/99999"
    _touch(orphan_dir / "clean.mp4", b"orphan")

    # Deleted output dir
    orphan_remix = tmp / "Remixes/88888/xyz"
    _touch(orphan_remix / "movie.mp4", b"old-movie")
    db.commit()

    dry = purge_deleted_clip_media.run_cleanup(
        env["db_url"], tmp, apply=False, include_stale_indexes=True
    )
    assert dry["deleted_sources"]["entries"] >= 1
    assert dry["deleted_asset_caches"]["entries"] == 1
    assert dry["deleted_outputs"]["entries"] == 1
    assert dry["stale_frame_indexes"]["entries"] == 1
    assert dry["unreferenced_disk_dirs"]["entries"] == 1
    # Dry-run leaves everything intact
    assert (tmp / gone_src.storage_key).exists()
    assert stale_dir.exists()
    assert orphan_dir.exists()

    applied = purge_deleted_clip_media.run_cleanup(
        env["db_url"], tmp, apply=True, include_stale_indexes=True
    )
    assert applied["deleted_sources"]["bytes"] > 0
    assert not (tmp / gone_src.storage_key).exists()
    assert not (tmp / f"Cache/library/{gone_asset.id}").exists()
    assert not stale_dir.exists()
    assert not orphan_dir.exists()
    assert not (tmp / "Remixes/88888").exists()
    # Active media is untouched
    assert (tmp / active_src.storage_key).exists()
    assert (tmp / active_src.work_key).exists()
    assert (tmp / f"Cache/library/{active_asset.id}/keep.mp4").exists()
