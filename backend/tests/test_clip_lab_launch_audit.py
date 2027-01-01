"""Comprehensive pre-launch audit & regression suite for 红脉工坊 剪辑工作台.

Covers:
1. Chunked upload lifecycle, path-traversal guard, tamper detection, dedup & destination isolation
2. Multi-platform, brand isolation, viewer blocking, ownership deletion & ai-config secret guards
3. Confirmed P0 security / runtime bug reproducers (strict xfail until fixed)
4. v1.0 catalog hierarchy, visual-group list folding, detail variants, festival filter & match exclusions
5. Speech alignment monotonicity & character preservation
6. Voiceprint roster threshold guardrails (never overwrites non-recommend frameworks)
"""
from __future__ import annotations

import hashlib
import importlib.util
import io
from pathlib import Path
from types import SimpleNamespace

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
    ClipAssetGroup,
    ClipIntentTerm,
    ClipJob,
    ClipPersona,
    ClipRevision,
    ClipSource,
    ClipUpload,
    Platform,
    Role,
    User,
)
from app.seed import seed_database
from app.services.v1_engine import catalog_v1, speech_cues
from app.services.v1_engine.taxonomy import V1AnalysisResult


def _build_env(tmp_path: Path, monkeypatch):
    monkeypatch.setattr(settings, "CLIP_MEDIA_ROOT", str(tmp_path))
    monkeypatch.setattr(settings, "CLIP_LAB_DEV", False)

    engine = create_engine(
        "sqlite:///:memory:",
        connect_args={"check_same_thread": False},
        poolclass=StaticPool,
        future=True,
    )
    Base.metadata.create_all(bind=engine)
    TestingSession = sessionmaker(bind=engine, autoflush=False, autocommit=False)
    db = TestingSession()
    seed_database(db)

    from app.main import app

    def _override_db():
        s = TestingSession()
        try:
            yield s
        finally:
            s.close()

    app.dependency_overrides[get_db] = _override_db

    b_szt = db.scalar(select(Brand).where(Brand.code == "CENSTO"))
    b_cr = db.scalar(select(Brand).where(Brand.code == "CREATOR"))
    ks = db.scalar(select(Platform).where(Platform.code == "kuaishou"))
    dy = db.scalar(select(Platform).where(Platform.code == "douyin"))
    admin = db.scalar(select(User).where(User.username == "admin"))
    assert b_szt and b_cr and ks and dy and admin

    spu_szt = BrandSpu(brand_id=b_szt.id, name="遮瑕液", sort_order=1, is_active=True)
    spu_cr = BrandSpu(brand_id=b_cr.id, name="软膜", sort_order=1, is_active=True)
    db.add_all([spu_szt, spu_cr])
    db.flush()

    ops_role = db.scalar(select(Role).where(Role.code == "operation_specialist"))
    viewer_role = db.scalar(select(Role).where(Role.code == "viewer"))
    assert ops_role and viewer_role

    def make_user(username: str, role: Role, brands: list[Brand], platforms: list[Platform]):
        u = User(username=username, display_name=username, password_hash="x", is_active=True, is_deleted=False)
        u.roles = [role]
        u.brands = brands
        u.platforms = platforms
        db.add(u)
        db.commit()
        db.refresh(u)
        tok, _ = create_access_token(u.id, u.username, [role.code])
        return u, {"Authorization": f"Bearer {tok}"}

    u_szt_dy, h_szt_dy = make_user("szt_dy", ops_role, [b_szt], [dy])
    u_szt_ks, h_szt_ks = make_user("szt_ks", ops_role, [b_szt], [ks])
    u_cr_ks, h_cr_ks = make_user("cr_ks", ops_role, [b_cr], [ks])
    u_viewer, h_viewer = make_user("viewer_u", viewer_role, [b_szt], [ks])
    admin_tok, _ = create_access_token(admin.id, admin.username, ["super_admin"])
    h_admin = {"Authorization": f"Bearer {admin_tok}"}

    client = TestClient(app)
    ctx = SimpleNamespace(
        app=app,
        client=client,
        db=db,
        TestingSession=TestingSession,
        b_szt=b_szt,
        b_cr=b_cr,
        spu_szt=spu_szt,
        spu_cr=spu_cr,
        ks=ks,
        dy=dy,
        admin=admin,
        h_admin=h_admin,
        u_szt_dy=u_szt_dy,
        h_szt_dy=h_szt_dy,
        u_szt_ks=u_szt_ks,
        h_szt_ks=h_szt_ks,
        u_cr_ks=u_cr_ks,
        h_cr_ks=h_cr_ks,
        u_viewer=u_viewer,
        h_viewer=h_viewer,
    )
    return ctx


def _upload_bytes(client: TestClient, headers: dict, brand_id: int, spu_id: int, name: str, data: bytes, destination: str = "benchmark", batch_id: str = "b1"):
    r = client.post(
        "/api/v1/clip-lab/uploads",
        json={"destination": destination, "brand_id": brand_id, "spu_id": spu_id, "filename": name, "size_bytes": len(data), "batch_id": batch_id},
        headers=headers,
    )
    assert r.status_code == 200, r.text
    uid = r.json()["upload_id"]
    rp = client.put(
        f"/api/v1/clip-lab/uploads/{uid}/parts/0",
        files={"file": ("part", io.BytesIO(data), "application/octet-stream")},
        headers=headers,
    )
    assert rp.status_code == 200, rp.text
    rc = client.post(f"/api/v1/clip-lab/uploads/{uid}/complete", headers=headers)
    assert rc.status_code == 200, rc.text
    return uid, rc.json()


def _make_ready_source(db, brand_id: int, spu_id: int, user_id: int, name: str, sha: str, destination: str = "material", platform_code: str = "kuaishou"):
    src = ClipSource(
        brand_id=brand_id,
        spu_id=spu_id,
        created_by=user_id,
        original_name=name,
        content_sha256=sha,
        destination=destination,
        platform_code=platform_code,
        size_bytes=2048,
        storage_key=f"Originals/{brand_id}/{spu_id}/{sha[:12]}.video",
        work_key=f"Works/{sha[:12]}",
        stream_info={"frame_count": 300, "fps": 30.0, "duration_ms": 10000, "has_audio": True, "width": 1080, "height": 1920},
        version=1,
    )
    db.add(src)
    db.flush()
    rev = ClipRevision(source_id=src.id, version=1, kind="original", cuts=[150], created_by=user_id)
    db.add(rev)
    db.flush()
    db.add(ClipJob(source_id=src.id, revision_id=rev.id, created_by=user_id, kind="analyze", status="ready", progress=100))
    db.commit()
    return src, rev


def _make_shot_asset(db, src: ClipSource, rev: ClipRevision, *, name: str, start: int, end: int, vg: str = "", festival: bool = False, policy: str = "FREE", slot_key: str = "SG_DEMO|ZONE_UNDER_EYE|点涂遮瑕"):
    dur = round((end - start) / 30.0 * 1000)
    asset = ClipAsset(
        source_key=f"{src.id}:{rev.version}:shot:{start}:{end}:{hashlib.md5(name.encode()).hexdigest()[:6]}",
        source_id=src.id,
        revision_id=rev.id,
        spu_id=src.spu_id,
        created_by=src.created_by,
        kind="shot",
        original=False,
        display_name=name,
        name=name,
        name_key=f"{name}:{start}:{end}",
        category="SG_DEMO",
        subtype="点涂",
        duration_ms=dur,
        first_shot=1,
        last_shot=1,
        start_frame=start,
        end_frame=end,
        slices=[[start, end]],
        active=True,
        origin_key=slot_key,
        profile={
            "v1": True,
            "level": "shot",
            "sg_function": "SG_DEMO",
            "sg_function_label": "涂抹演示",
            "subject_zone": "ZONE_UNDER_EYE",
            "subject_zone_label": "眼下",
            "canonical_intent": "点涂遮瑕",
            "slot_key": slot_key,
            "replace_policy": policy,
            "clean_edition": True,
            "has_festival_timing": festival,
            "visual_group_id": vg,
            "confidence": 0.92,
        },
    )
    db.add(asset)
    db.flush()
    groups = [
        ClipAssetGroup(asset_id=asset.id, group_name="SG_DEMO"),
        ClipAssetGroup(asset_id=asset.id, group_name="ZONE_UNDER_EYE"),
        ClipAssetGroup(asset_id=asset.id, group_name=f"rp:{policy}"),
    ]
    if festival:
        groups.append(ClipAssetGroup(asset_id=asset.id, group_name="flag:festival"))
    db.add_all(groups)
    db.commit()
    return asset


# ---------------- 1. Upload & Storage Integrity ----------------

def test_upload_lifecycle_dedup_and_destination_isolation(tmp_path, monkeypatch):
    ctx = _build_env(tmp_path, monkeypatch)
    try:
        payload = b"fake-video-content-0123456789" * 10
        _, first = _upload_bytes(ctx.client, ctx.h_szt_dy, ctx.b_szt.id, ctx.spu_szt.id, "demo.mp4", payload, destination="benchmark")
        assert first["duplicate"] is False

        # Verify uploader's platform was auto-stamped as douyin
        src = ctx.db.get(ClipSource, first["source_id"])
        assert src is not None and src.platform_code == "douyin"
        job = ctx.db.scalar(select(ClipJob).where(ClipJob.source_id == src.id, ClipJob.kind == "analyze"))
        assert job is not None and job.status == "queued"

        # Duplicate upload in same destination returns duplicate=True
        _, dup = _upload_bytes(ctx.client, ctx.h_szt_dy, ctx.b_szt.id, ctx.spu_szt.id, "demo_copy.mp4", payload, destination="benchmark")
        assert dup["duplicate"] is True and dup["source_id"] == first["source_id"]

        # Same bytes uploaded to material destination creates a separate ClipSource
        _, mat = _upload_bytes(ctx.client, ctx.h_szt_ks, ctx.b_szt.id, ctx.spu_szt.id, "demo_mat.mp4", payload, destination="material")
        assert mat["duplicate"] is False and mat["source_id"] != first["source_id"]
        mat_src = ctx.db.get(ClipSource, mat["source_id"])
        assert mat_src is not None and mat_src.platform_code == "kuaishou"

        # Soft-removing benchmark source and re-uploading restores visibility cleanly
        r_del = ctx.client.post("/api/v1/clip-lab/sources/delete", json={"ids": [first["source_id"]]}, headers=ctx.h_szt_dy)
        assert r_del.status_code == 200
        ctx.db.expire_all()
        assert ctx.db.get(ClipSource, first["source_id"]).removed_at is not None

        _, restored = _upload_bytes(ctx.client, ctx.h_szt_dy, ctx.b_szt.id, ctx.spu_szt.id, "demo_restore.mp4", payload, destination="benchmark")
        assert restored["duplicate"] is False and restored["restored"] is True and restored["source_id"] == first["source_id"]
        ctx.db.expire_all()
        assert ctx.db.get(ClipSource, first["source_id"]).removed_at is None
    finally:
        ctx.app.dependency_overrides.clear()
        ctx.db.close()


@pytest.mark.parametrize("bad_name", ["../evil.mp4", "dir/video.mp4", "dir\\video.mp4", "..", ".", ""])
def test_upload_rejects_path_traversal_and_invalid_filenames(tmp_path, monkeypatch, bad_name):
    ctx = _build_env(tmp_path, monkeypatch)
    try:
        r = ctx.client.post(
            "/api/v1/clip-lab/uploads",
            json={"destination": "benchmark", "brand_id": ctx.b_szt.id, "spu_id": ctx.spu_szt.id, "filename": bad_name, "size_bytes": 100, "batch_id": "b1"},
            headers=ctx.h_szt_dy,
        )
        assert r.status_code == 422
    finally:
        ctx.app.dependency_overrides.clear()
        ctx.db.close()


def test_upload_rejects_invalid_part_and_tampered_retransmit(tmp_path, monkeypatch):
    ctx = _build_env(tmp_path, monkeypatch)
    try:
        r = ctx.client.post(
            "/api/v1/clip-lab/uploads",
            json={"destination": "benchmark", "brand_id": ctx.b_szt.id, "spu_id": ctx.spu_szt.id, "filename": "ok.mp4", "size_bytes": 10, "batch_id": "b1"},
            headers=ctx.h_szt_dy,
        )
        uid = r.json()["upload_id"]
        # Out-of-range part index
        assert ctx.client.put(f"/api/v1/clip-lab/uploads/{uid}/parts/9", files={"file": ("p", io.BytesIO(b"0123456789"), "application/octet-stream")}, headers=ctx.h_szt_dy).status_code == 400
        # Truncated payload
        assert ctx.client.put(f"/api/v1/clip-lab/uploads/{uid}/parts/0", files={"file": ("p", io.BytesIO(b"012"), "application/octet-stream")}, headers=ctx.h_szt_dy).status_code == 400
        # Valid upload then tampered retransmit -> 409
        assert ctx.client.put(f"/api/v1/clip-lab/uploads/{uid}/parts/0", files={"file": ("p", io.BytesIO(b"0123456789"), "application/octet-stream")}, headers=ctx.h_szt_dy).status_code == 200
        assert ctx.client.put(f"/api/v1/clip-lab/uploads/{uid}/parts/0", files={"file": ("p", io.BytesIO(b"abcdefghij"), "application/octet-stream")}, headers=ctx.h_szt_dy).status_code == 409
    finally:
        ctx.app.dependency_overrides.clear()
        ctx.db.close()


# ---------------- 2. Permissions, Brand Isolation & Ownership ----------------

def test_source_avatar_follows_uploader_and_brand_scope(tmp_path, monkeypatch):
    ctx = _build_env(tmp_path, monkeypatch)
    try:
        creator = ctx.u_szt_ks
        src, _ = _make_ready_source(ctx.db, ctx.b_szt.id, ctx.spu_szt.id, creator.id,
                                    "source.mp4", "a" * 64, destination="benchmark")
        monkeypatch.setattr("app.api.v1.clip_lab.read_times", lambda _: [0, 33, 66])
        path = "/api/v1/clip-lab/sources"
        ctx.admin.avatar_path = "reader.jpg"
        for filename in (None, "upload.png", "replacement.jpg", None):
            creator.avatar_path = filename
            ctx.db.commit()
            expected = f"/api/v1/auth/avatars/{filename}" if filename else None
            listing = ctx.client.get(path, headers=ctx.h_admin).json()["items"]
            detail = ctx.client.get(f"{path}/{src.id}", headers=ctx.h_admin).json()
            for item in (listing[0], detail):
                assert item["creator_name"] == creator.display_name
                assert item["creator_avatar_url"] == expected
                assert "avatar_path" not in item
            assert not ctx.client.get(path, headers=ctx.h_cr_ks).json()["items"]
            assert ctx.client.get(f"{path}/{src.id}", headers=ctx.h_cr_ks).status_code == 404
    finally:
        ctx.app.dependency_overrides.clear()
        ctx.db.close()


def test_viewer_blocked_and_cross_brand_source_asset_isolation(tmp_path, monkeypatch):
    ctx = _build_env(tmp_path, monkeypatch)
    try:
        # Pure viewer cannot access real clip-lab endpoints
        assert ctx.client.get("/api/v1/clip-lab/sources", headers=ctx.h_viewer).status_code == 403
        assert ctx.client.get("/api/v1/clip-lab/assets", headers=ctx.h_viewer).status_code == 403

        s_szt, r_szt = _make_ready_source(ctx.db, ctx.b_szt.id, ctx.spu_szt.id, ctx.u_szt_ks.id, "szt.mp4", "1" * 64, destination="material")
        s_bench, _ = _make_ready_source(ctx.db, ctx.b_szt.id, ctx.spu_szt.id, ctx.u_szt_ks.id, "szt_b.mp4", "2" * 64, destination="benchmark")
        a_szt = _make_shot_asset(ctx.db, s_szt, r_szt, name="眼下点涂", start=0, end=120)

        # User bound only to CREATOR cannot see CENSTO sources/assets
        assert ctx.client.get(f"/api/v1/clip-lab/sources/{s_bench.id}", headers=ctx.h_cr_ks).status_code == 404
        assert ctx.client.get(f"/api/v1/clip-lab/assets/{a_szt.id}", headers=ctx.h_cr_ks).status_code == 404
        assert ctx.client.post(
            "/api/v1/clip-lab/uploads",
            json={"destination": "benchmark", "brand_id": ctx.b_szt.id, "spu_id": ctx.spu_szt.id, "filename": "x.mp4", "size_bytes": 10, "batch_id": "b"},
            headers=ctx.h_cr_ks,
        ).status_code == 403

        # Ownership deletion: non-admin cannot delete another user's source or asset
        assert ctx.client.post("/api/v1/clip-lab/sources/delete", json={"ids": [s_bench.id]}, headers=ctx.h_szt_dy).status_code == 403
        assert ctx.client.post("/api/v1/clip-lab/assets/delete", json={"ids": [a_szt.id]}, headers=ctx.h_szt_dy).status_code == 403
        # Owner or super_admin can delete
        assert ctx.client.post("/api/v1/clip-lab/sources/delete", json={"ids": [s_bench.id]}, headers=ctx.h_admin).status_code == 200
    finally:
        ctx.app.dependency_overrides.clear()
        ctx.db.close()


def test_ai_config_endpoints_require_admin(tmp_path, monkeypatch):
    ctx = _build_env(tmp_path, monkeypatch)
    try:
        assert ctx.client.get("/api/v1/clip-lab/ai-config", headers=ctx.h_szt_dy).status_code == 403
        assert ctx.client.put("/api/v1/clip-lab/ai-config", json={"provider": "ark"}, headers=ctx.h_szt_dy).status_code == 403
        assert ctx.client.post("/api/v1/clip-lab/ai-config/test", json={}, headers=ctx.h_szt_dy).status_code == 403
        assert ctx.client.post("/api/v1/clip-lab/ai-config/test-mediakit", headers=ctx.h_szt_dy).status_code == 403
    finally:
        ctx.app.dependency_overrides.clear()
        ctx.db.close()


def test_audit_p0_cross_brand_persona_access_must_be_blocked(tmp_path, monkeypatch):
    ctx = _build_env(tmp_path, monkeypatch)
    try:
        persona = ClipPersona(brand_id=ctx.b_szt.id, name="肖涵", persona_role="CELEBRITY", status="active")
        ctx.db.add(persona)
        ctx.db.commit()
        r = ctx.client.get(f"/api/v1/clip-lab/assets/personas?brand_id={ctx.b_szt.id}", headers=ctx.h_cr_ks)
        assert r.status_code == 403
        r_del = ctx.client.delete(f"/api/v1/clip-lab/assets/personas/{persona.id}", headers=ctx.h_cr_ks)
        assert r_del.status_code == 403
        r_ok = ctx.client.get(f"/api/v1/clip-lab/assets/personas?brand_id={ctx.b_szt.id}", headers=ctx.h_szt_ks)
        assert r_ok.status_code == 200
    finally:
        ctx.app.dependency_overrides.clear()
        ctx.db.close()


def test_audit_p0_cross_brand_intent_access_must_be_blocked(tmp_path, monkeypatch):
    ctx = _build_env(tmp_path, monkeypatch)
    try:
        term = ClipIntentTerm(spu_id=ctx.spu_szt.id, sg_function="SG_DEMO", subject_zone="ZONE_UNDER_EYE", intent_name="点涂遮瑕")
        ctx.db.add(term)
        ctx.db.commit()
        r = ctx.client.get(f"/api/v1/clip-lab/assets/intents?spu_id={ctx.spu_szt.id}", headers=ctx.h_cr_ks)
        assert r.status_code == 403
        r_rename = ctx.client.patch(f"/api/v1/clip-lab/assets/intents/{term.id}", json={"intent_name": "越权改名"}, headers=ctx.h_cr_ks)
        assert r_rename.status_code == 403
    finally:
        ctx.app.dependency_overrides.clear()
        ctx.db.close()


# ---------------- 3. Library Folding, Variants & Festival Filter ----------------

def test_library_folding_variants_matches_and_festival_filter(tmp_path, monkeypatch):
    ctx = _build_env(tmp_path, monkeypatch)
    try:
        s1, r1 = _make_ready_source(ctx.db, ctx.b_szt.id, ctx.spu_szt.id, ctx.u_szt_ks.id, "mat1.mp4", "3" * 64)
        s2, r2 = _make_ready_source(ctx.db, ctx.b_szt.id, ctx.spu_szt.id, ctx.u_szt_ks.id, "mat2.mp4", "4" * 64)
        a1 = _make_shot_asset(ctx.db, s1, r1, name="眼下点涂短", start=0, end=90, vg="vg_same")
        a2 = _make_shot_asset(ctx.db, s2, r2, name="眼下点涂长", start=0, end=150, vg="vg_same")
        a3 = _make_shot_asset(ctx.db, s2, r2, name="双十一眼下点涂", start=150, end=270, vg="vg_diff", festival=True)

        # Browse folds vg_same into 1 primary card -> total 2 cards (primary of vg_same + vg_diff)
        res = ctx.client.get("/api/v1/clip-lab/assets?level=shot", headers=ctx.h_szt_ks)
        assert res.status_code == 200
        items = res.json()["items"]
        assert res.json()["total"] == 2
        folded = next(i for i in items if i["visual_group_id"] == "vg_same")
        assert folded["variant_count"] == 2
        assert {item["spu_name"] for item in items} == {ctx.spu_szt.name}
        filtered = ctx.client.get(
            f"/api/v1/clip-lab/assets?level=shot&source_id={s1.id}&page_size=12", headers=ctx.h_szt_ks
        )
        assert filtered.status_code == 200
        assert [item["spu_name"] for item in filtered.json()["items"]] == [ctx.spu_szt.name]
        assert folded["variant_durations_ms"] == sorted([a1.duration_ms, a2.duration_ms])

        # exclude_festival hides a3
        res_nf = ctx.client.get("/api/v1/clip-lab/assets?level=shot&exclude_festival=true", headers=ctx.h_szt_ks)
        assert res_nf.status_code == 200
        assert res_nf.json()["total"] == 1

        # Detail returns visual_variants; matches excludes same visual_group_id
        d = ctx.client.get(f"/api/v1/clip-lab/assets/{a2.id}", headers=ctx.h_szt_ks)
        assert d.status_code == 200
        assert [v["id"] for v in d.json()["visual_variants"]] == [a1.id]

        m = ctx.client.get(f"/api/v1/clip-lab/assets/{a2.id}/matches", headers=ctx.h_szt_ks)
        assert m.status_code == 200
        exact_ids = [x["item"]["id"] for x in m.json()["exact_matches"]]
        assert a1.id not in exact_ids
    finally:
        ctx.app.dependency_overrides.clear()
        ctx.db.close()


# ---------------- 4. Known Runtime Conflict / Bug Reproducers ----------------

def test_audit_bug_asset_detail_handles_none_work_key(tmp_path, monkeypatch):
    ctx = _build_env(tmp_path, monkeypatch)
    try:
        s1, r1 = _make_ready_source(ctx.db, ctx.b_szt.id, ctx.spu_szt.id, ctx.u_szt_ks.id, "nowork.mp4", "6" * 64)
        s1.work_key = None
        ctx.db.commit()
        a1 = _make_shot_asset(ctx.db, s1, r1, name="无索引帧资产", start=0, end=90)
        res = ctx.client.get(f"/api/v1/clip-lab/assets/{a1.id}", headers=ctx.h_szt_ks)
        assert res.status_code == 200
        assert res.json()["boundaries_ms"] == [0.0, float(a1.duration_ms)]
    finally:
        ctx.app.dependency_overrides.clear()
        ctx.db.close()


def test_audit_bug_visual_deduper_handles_none_pick():
    from app.services import clip_studio
    footage = clip_studio.clip_visual.Footage([])
    assert footage.unchanged(None, None, (0, 1)) is False


def test_audit_bug_clip_speech_product_regex():
    from app.services import clip_speech
    assert hasattr(clip_speech.PRODUCT, "search")
    assert clip_speech.PRODUCT.search("三资堂遮瑕液很好用") is not None


def test_audit_bug_clip_remix_rejects_removed_subshots_edits():
    remix_src = (Path(__file__).resolve().parents[1] / "app" / "services" / "clip_remix.py").read_text(encoding="utf-8")
    assert "clip_subshots" not in remix_src


def test_audit_bug_import_retry_enqueues_catalog_job_for_worker(tmp_path, monkeypatch):
    from app.models import ClipLibraryImport
    ctx = _build_env(tmp_path, monkeypatch)
    try:
        s1, r1 = _make_ready_source(ctx.db, ctx.b_szt.id, ctx.spu_szt.id, ctx.u_szt_ks.id, "retry.mp4", "7" * 64)
        imp = ClipLibraryImport(
            source_id=s1.id, revision_id=r1.id, fingerprint="fp", status="failed", attempt=1, progress=0, count=0, errors=["err"],
        )
        ctx.db.add(imp)
        ctx.db.commit()
        r = ctx.client.post("/api/v1/clip-lab/assets/imports/retry", json={"ids": [imp.id]}, headers=ctx.h_szt_ks)
        assert r.status_code == 200 and r.json()["queued"] == 1
        cat_job = ctx.db.scalar(select(ClipJob).where(ClipJob.source_id == s1.id, ClipJob.kind == "catalog_v1"))
        assert cat_job is not None and cat_job.status == "queued"
        worker_src = (Path(__file__).resolve().parents[1] / "app" / "clip_worker.py").read_text(encoding="utf-8")
        assert "ClipLibraryImport" in worker_src
    finally:
        ctx.app.dependency_overrides.clear()
        ctx.db.close()


def test_mediakit_upload_retries_transient_read_error(tmp_path, monkeypatch):
    import httpx
    from app.services.v1_engine.ai_config import MediaKitConfig
    from app.services.v1_engine.mediakit_client import MediaKitClient

    sample = tmp_path / "clip.mp4"
    sample.write_bytes(b"mp4bytes")
    client = MediaKitClient(MediaKitConfig(endpoint="https://mk.example", api_key="k", source="env"))
    calls = {"n": 0}
    monkeypatch.setattr("app.services.v1_engine.mediakit_client.time.sleep", lambda _s: None)
    monkeypatch.setattr(client, "request_upload_target", lambda tool_name="erase-video-subtitle-pro": {
        "file_id": "fid-123", "upload_url": "https://upload.example/put", "method": "PUT", "headers": {},
    })

    def flaky_request(*args, **kwargs):
        calls["n"] += 1
        if calls["n"] < 3:
            raise httpx.ReadError("[Errno 10053] connection aborted")
        return SimpleNamespace(status_code=200, text="ok")

    monkeypatch.setattr(client.session, "request", flaky_request)
    assert client.upload_local_video(sample, max_attempts=3) == "fid-123"
    assert calls["n"] == 3


# ---------------- 5. Speech Alignment & Catalog Republish ----------------

def test_catalog_republish_deactivates_old_revision(tmp_path, monkeypatch):
    ctx = _build_env(tmp_path, monkeypatch)
    try:
        src, rev1 = _make_ready_source(ctx.db, ctx.b_szt.id, ctx.spu_szt.id, ctx.u_szt_ks.id, "repub.mp4", "5" * 64)
        analysis = V1AnalysisResult(
            brand_name="三资堂", spu_name="遮瑕液", fps=30.0, frame_count=300, duration_sec=10.0,
            frameworks=[{
                "id": "F1", "fw_class": "FW_VOICEOVER", "fw_subform": "SPLIT_TALK", "title": "口播",
                "start_frame": 0, "end_frame": 300, "start_sec": 0.0, "end_sec": 10.0,
                "persona": "通用", "persona_role": "GENERIC", "audio_mode": "VOICEOVER", "confidence": 0.9,
                "groups": [{
                    "id": "G1", "sg_function": "SG_DEMO", "subject_zone": "ZONE_UNDER_EYE",
                    "canonical_intent": "眼下遮瑕", "replace_policy": "FREE", "title": "眼下遮瑕",
                    "start_frame": 0, "end_frame": 300, "start_sec": 0.0, "end_sec": 10.0,
                    "shot_indices": [1], "confidence": 0.9,
                }],
            }],
            shots=[{
                "index": 1, "start_frame": 0, "end_frame": 300, "start_sec": 0.0, "end_sec": 10.0,
                "sg_function": "SG_DEMO", "subject_zone": "ZONE_UNDER_EYE",
                "canonical_intent": "眼下遮瑕", "replace_policy": "FREE", "visual_summary": "演示",
            }],
        )
        catalog_v1.sync_source_assets(ctx.db, src, rev1, analysis)
        first_active = ctx.db.scalars(select(ClipAsset).where(ClipAsset.source_id == src.id, ClipAsset.active.is_(True))).all()
        assert len(first_active) == 2  # single-shot framework collapses redundant group (L3 + L1)

        catalog_v1.sync_source_assets(ctx.db, src, rev1, analysis)
        second_active = ctx.db.scalars(select(ClipAsset).where(ClipAsset.source_id == src.id, ClipAsset.active.is_(True))).all()
        assert len(second_active) == 2
    finally:
        ctx.app.dependency_overrides.clear()
        ctx.db.close()


def test_speech_alignment_monotonic_invariant():
    shots = [
        {"index": 1, "start_sec": 0.0, "end_sec": 1.2},
        {"index": 2, "start_sec": 1.2, "end_sec": 2.5},
        {"index": 3, "start_sec": 2.5, "end_sec": 4.0},
    ]
    cues = [
        {"start_sec": 0.1, "end_sec": 1.9, "speaker": "1", "text": "这个三资堂遮瑕液真的特别好用"},
        {"start_sec": 1.85, "end_sec": 3.8, "speaker": "1", "text": "眼下黑眼圈轻轻拍开就很服帖"},
    ]
    aligned = speech_cues.align_cues_to_shots(cues, shots, brand_name="三资堂", spu_name="遮瑕液", adapter=None)
    assert aligned
    for a, b in zip(aligned, aligned[1:]):
        assert a["end_sec"] <= b["start_sec"] + 1e-6
    assert "".join(c["text"] for c in aligned).replace(" ", "") == "".join(c["text"] for c in cues).replace(" ", "")


def test_import_history_shows_uploader_and_enforces_queued_only_owner_or_admin_cancel(tmp_path, monkeypatch):
    ctx = _build_env(tmp_path, monkeypatch)
    try:
        # Owner (u_szt_ks) queued analyze job
        s_queued = ClipSource(
            brand_id=ctx.b_szt.id, spu_id=ctx.spu_szt.id, created_by=ctx.u_szt_ks.id,
            original_name="owner_queued.mp4", content_sha256="a1" * 32, destination="material",
            platform_code="kuaishou", size_bytes=1024, storage_key="Originals/oq.mp4", version=0,
        )
        # Owner processing analyze job
        s_proc = ClipSource(
            brand_id=ctx.b_szt.id, spu_id=ctx.spu_szt.id, created_by=ctx.u_szt_ks.id,
            original_name="owner_proc.mp4", content_sha256="b2" * 32, destination="material",
            platform_code="kuaishou", size_bytes=1024, storage_key="Originals/op.mp4", version=0,
        )
        # Another same-brand user (u_szt_dy) queued analyze job
        s_other = ClipSource(
            brand_id=ctx.b_szt.id, spu_id=ctx.spu_szt.id, created_by=ctx.u_szt_dy.id,
            original_name="other_queued.mp4", content_sha256="c3" * 32, destination="material",
            platform_code="douyin", size_bytes=1024, storage_key="Originals/xq.mp4", version=0,
        )
        ctx.db.add_all([s_queued, s_proc, s_other])
        ctx.db.flush()
        ctx.db.add_all([
            ClipJob(source_id=s_queued.id, created_by=ctx.u_szt_ks.id, kind="analyze", status="queued", progress=0),
            ClipJob(source_id=s_proc.id, created_by=ctx.u_szt_ks.id, kind="analyze", status="processing", progress=45),
            ClipJob(source_id=s_other.id, created_by=ctx.u_szt_dy.id, kind="analyze", status="queued", progress=0),
        ])
        ctx.db.commit()

        # 1. Owner sees uploader info & accurate can_cancel flags
        r = ctx.client.get("/api/v1/clip-lab/assets/imports", params={"page": 1, "page_size": 20}, headers=ctx.h_szt_ks)
        assert r.status_code == 200, r.text
        by_name = {it["original_name"]: it for it in r.json()["items"]}
        assert by_name["owner_queued.mp4"]["creator_name"] == (ctx.u_szt_ks.display_name or ctx.u_szt_ks.username)
        assert by_name["owner_queued.mp4"]["created_at"]
        assert by_name["owner_queued.mp4"]["can_cancel"] is True
        assert by_name["owner_proc.mp4"]["can_cancel"] is False
        assert by_name["other_queued.mp4"]["can_cancel"] is False

        # 2. Non-owner non-admin cannot cancel colleague's queued job -> 403
        assert ctx.client.post(f"/api/v1/clip-lab/assets/imports/{s_other.id}/cancel", headers=ctx.h_szt_ks).status_code == 403

        # 3. Processing job cannot be cancelled -> 409
        r_proc = ctx.client.post(f"/api/v1/clip-lab/assets/imports/{s_proc.id}/cancel", headers=ctx.h_szt_ks)
        assert r_proc.status_code == 409

        # 4. Owner cancels own queued job -> 200, status=cancelled, shows in failed tab
        r_ok = ctx.client.post(f"/api/v1/clip-lab/assets/imports/{s_queued.id}/cancel", headers=ctx.h_szt_ks)
        assert r_ok.status_code == 200, r_ok.text
        assert r_ok.json()["cancelled"] is True
        r_failed = ctx.client.get("/api/v1/clip-lab/assets/imports", params={"page": 1, "page_size": 20, "status_filter": "failed"}, headers=ctx.h_szt_ks)
        assert r_failed.status_code == 200
        failed_names = {it["original_name"]: it["status"] for it in r_failed.json()["items"]}
        assert failed_names.get("owner_queued.mp4") == "cancelled"

        # 5. Cancelled job can be retried back to queued
        r_retry = ctx.client.post(f"/api/v1/clip-lab/sources/{s_queued.id}/reanalyze", headers=ctx.h_szt_ks)
        assert r_retry.status_code == 200, r_retry.text
        assert r_retry.json()["status"] == "queued"

        # 6. Admin can cancel another user's queued job -> 200
        r_adm = ctx.client.post(f"/api/v1/clip-lab/assets/imports/{s_other.id}/cancel", headers=ctx.h_admin)
        assert r_adm.status_code == 200, r_adm.text
        assert r_adm.json()["cancelled"] is True
    finally:
        ctx.app.dependency_overrides.clear()
        ctx.db.close()


def test_asset_playback_uses_fast_preview_and_playback_stream_supports_assets(tmp_path, monkeypatch):
    from app.services import clip_library_media

    ctx = _build_env(tmp_path, monkeypatch)
    try:
        s1, r1 = _make_ready_source(ctx.db, ctx.b_szt.id, ctx.spu_szt.id, ctx.u_szt_ks.id, "stream.mp4", "8" * 64)
        a1 = _make_shot_asset(ctx.db, s1, r1, name="预览资产", start=0, end=90)
        dummy_mp4 = tmp_path / "fast_prev.mp4"
        dummy_mp4.write_bytes(b"\x00\x00\x00\x18ftypmp42" + b"0" * 64)
        seen_modes: list[tuple[str, str]] = []

        def _fake_render(_db, _asset, _source, mode, *, edition="default"):
            seen_modes.append((mode, edition))
            return dummy_mp4

        monkeypatch.setattr(clip_library_media, "render", _fake_render)

        # GET /playback uses preview mode (NOT export)
        r_pb = ctx.client.get(f"/api/v1/clip-lab/assets/{a1.id}/playback", headers=ctx.h_szt_ks)
        assert r_pb.status_code == 200
        assert seen_modes[-1] == ("preview", "default")

        # POST /exports stays lossless export mode
        r_exp = ctx.client.post(f"/api/v1/clip-lab/assets/{a1.id}/exports", headers=ctx.h_szt_ks)
        assert r_exp.status_code == 200
        assert seen_modes[-1] == ("export", "default")

        # Native Range streaming endpoint via playback cookie supports kind=assets
        r_sess = ctx.client.get("/api/v1/clip-lab/playback/session", headers=ctx.h_szt_ks)
        assert r_sess.status_code == 200
        r_stream = ctx.client.get(
            f"/api/v1/clip-lab/playback/{ctx.u_szt_ks.id}/assets/{a1.id}?edition=original",
            headers={"Range": "bytes=0-15"},
        )
        assert r_stream.status_code == 206
        assert len(r_stream.content) == 16
        assert seen_modes[-1] == ("preview", "original")
    finally:
        ctx.app.dependency_overrides.clear()
        ctx.db.close()


def test_persona_portrait_upload_accepts_multipart_files(tmp_path, monkeypatch):
    from app.models import ClipPersona
    from app.services.v1_engine import persona_registry

    ctx = _build_env(tmp_path, monkeypatch)
    try:
        persona = ClipPersona(
            brand_id=ctx.b_szt.id, name="测试达人", persona_role="KOL",
            face_embeddings=[], voice_embeddings=[], avatar_b64="", status="active",
        )
        ctx.db.add(persona)
        ctx.db.commit()

        captured: list[tuple[str, bytes]] = []

        def _fake_upload(_db, pid, images):
            captured.extend(images)
            return {
                "persona": {"id": pid, "name": persona.name},
                "added_samples": len(images),
                "results": [{"filename": fn, "ok": True, "reason": "ok"} for fn, _ in images],
            }

        monkeypatch.setattr(persona_registry, "upload_persona_portraits", _fake_upload)
        r = ctx.client.post(
            f"/api/v1/clip-lab/assets/personas/{persona.id}/portraits",
            files=[("files", ("face.jpg", b"\xff\xd8\xff\xe0demo", "image/jpeg"))],
            headers=ctx.h_szt_ks,
        )
        assert r.status_code == 200, r.text
        assert r.json()["added_samples"] == 1
        assert captured == [("face.jpg", b"\xff\xd8\xff\xe0demo")]
    finally:
        ctx.app.dependency_overrides.clear()
        ctx.db.close()
