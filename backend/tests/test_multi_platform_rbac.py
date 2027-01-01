from __future__ import annotations

from sqlalchemy import create_engine, select
from sqlalchemy.orm import Session, sessionmaker

from app.core.rbac import (
    ALL_PERMISSION_CODES,
    DEFAULT_CLIP_ONLY_ALLOWED_PERMS,
    get_user_inherited_permissions,
    get_user_permissions,
    user_has_permissions,
)
from app.models.auth import Brand, Permission, Platform, Role, User, UserPermissionOverride
from app.models.base import Base
from app.seed import seed_database


def _make_session() -> Session:
    engine = create_engine("sqlite:///:memory:", future=True)
    Base.metadata.create_all(bind=engine)
    session = sessionmaker(bind=engine, autoflush=False, autocommit=False)()
    seed_database(session)
    return session


def _new_user(db: Session, username: str, role_code: str, brands: list[Brand], platforms: list[Platform]) -> User:
    role = db.scalar(select(Role).where(Role.code == role_code))
    assert role is not None
    user = User(
        username=username,
        display_name=username,
        password_hash="x",
        is_active=True,
        is_deleted=False,
    )
    user.roles = [role]
    user.brands = brands
    user.platforms = platforms
    db.add(user)
    db.commit()
    db.refresh(user)
    return user


def test_seed_presets_and_clip_lab_backfill():
    db = _make_session()
    try:
        platforms = {p.code: p for p in db.scalars(select(Platform)).all()}
        assert set(platforms.keys()) == {"douyin", "kuaishou", "xiaohongshu", "wechat_channels", "tmall"}
        assert all(p.is_system is False for p in platforms.values())
        assert platforms["kuaishou"].restrict_permissions is False
        for code in ("douyin", "xiaohongshu", "wechat_channels", "tmall"):
            assert platforms[code].restrict_permissions is True
            assert "clip_lab:import" in platforms[code].allowed_permissions
            assert "clip_lab:export" in platforms[code].allowed_permissions
            assert "material:read" in platforms[code].allowed_permissions
            assert "material:create" not in platforms[code].allowed_permissions
            assert "brand:update" not in platforms[code].allowed_permissions

        ops = db.scalar(select(Role).where(Role.code == "operation_specialist"))
        viewer = db.scalar(select(Role).where(Role.code == "viewer"))
        assert ops is not None and viewer is not None
        ops_codes = {p.code for p in ops.permissions}
        viewer_codes = {p.code for p in viewer.permissions}
        assert {"clip_lab:read", "clip_lab:import", "clip_lab:annotate", "clip_lab:export"} <= ops_codes
        assert "clip_lab:read" in viewer_codes
    finally:
        db.close()


def test_kuaishou_vs_douyin_vs_multi_platform_union():
    db = _make_session()
    try:
        brand = db.scalar(select(Brand).where(Brand.code == "CENSTO"))
        ks = db.scalar(select(Platform).where(Platform.code == "kuaishou"))
        dy = db.scalar(select(Platform).where(Platform.code == "douyin"))
        assert brand and ks and dy

        ks_user = _new_user(db, "ks_ops", "operation_specialist", [brand], [ks])
        assert user_has_permissions(ks_user, ("material:create", "live:delete", "clip_lab:export"))

        dy_user = _new_user(db, "dy_ops", "operation_specialist", [brand], [dy])
        assert user_has_permissions(dy_user, ("clip_lab:read", "clip_lab:import", "clip_lab:annotate", "clip_lab:export"))
        assert user_has_permissions(dy_user, ("material:read", "live:read", "comment:read", "visibility:read"))
        assert not user_has_permissions(dy_user, ("material:create",))
        assert not user_has_permissions(dy_user, ("live:delete",))
        assert not user_has_permissions(dy_user, ("comment:delete",))
        assert not user_has_permissions(dy_user, ("brand:update",))

        both_user = _new_user(db, "both_ops", "operation_specialist", [brand], [ks, dy])
        assert user_has_permissions(both_user, ("material:create", "live:delete", "clip_lab:export"))
    finally:
        db.close()


def test_brand_ceiling_intersection_and_union():
    db = _make_session()
    try:
        b1 = db.scalar(select(Brand).where(Brand.code == "CENSTO"))
        b2 = db.scalar(select(Brand).where(Brand.code == "CREATOR"))
        ks = db.scalar(select(Platform).where(Platform.code == "kuaishou"))
        assert b1 and b2 and ks

        b1.restrict_permissions = True
        b1.allowed_permissions = ["clip_lab:read", "material:read"]
        db.commit()

        # Only restricted brand + unrestricted platform -> restricted to brand ceiling
        u1 = _new_user(db, "b1_only", "operation_specialist", [b1], [ks])
        assert user_has_permissions(u1, ("clip_lab:read", "material:read"))
        assert not user_has_permissions(u1, ("clip_lab:export",))
        assert not user_has_permissions(u1, ("material:create",))

        # Restricted brand + unrestricted brand -> union within brand dim -> unrestricted
        u2 = _new_user(db, "b1_b2", "operation_specialist", [b1, b2], [ks])
        assert user_has_permissions(u2, ("clip_lab:export", "material:create"))
    finally:
        db.close()


def test_user_allow_deny_overrides_and_super_admin_bypass():
    db = _make_session()
    try:
        brand = db.scalar(select(Brand).where(Brand.code == "CENSTO"))
        dy = db.scalar(select(Platform).where(Platform.code == "douyin"))
        assert brand and dy

        dy_user = _new_user(db, "dy_special", "operation_specialist", [brand], [dy])
        dy_user.permission_overrides = [
            UserPermissionOverride(permission_code="material:create", effect="allow"),
            UserPermissionOverride(permission_code="clip_lab:export", effect="deny"),
        ]
        db.commit()
        db.refresh(dy_user)

        inherited = set(get_user_inherited_permissions(dy_user))
        assert "material:create" not in inherited
        assert "clip_lab:export" in inherited

        effective = set(get_user_permissions(dy_user))
        assert "material:create" in effective
        assert "clip_lab:export" not in effective

        # Super admin always bypasses ceilings and overrides
        admin = db.scalar(select(User).where(User.username == "admin"))
        assert admin is not None
        admin.platforms = [dy]
        admin.permission_overrides = [
            UserPermissionOverride(permission_code="rbac:update", effect="deny"),
        ]
        db.commit()
        db.refresh(admin)
        assert set(get_user_permissions(admin)) == set(ALL_PERMISSION_CODES)
    finally:
        db.close()


def test_brand_ceiling_requires_rbac_update_and_platform_code_filters():
    from fastapi.testclient import TestClient
    from sqlalchemy.pool import StaticPool
    from app.api.deps import get_db
    from app.core.security import create_access_token
    from app.main import app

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

    def _override_db():
        s = TestingSession()
        try:
            yield s
        finally:
            s.close()

    from app.models.auth import BrandSpu
    from app.models.clip_lab import ClipJob, ClipSource

    try:
        brand = db.scalar(select(Brand).where(Brand.code == "CENSTO"))
        ks = db.scalar(select(Platform).where(Platform.code == "kuaishou"))
        dy = db.scalar(select(Platform).where(Platform.code == "douyin"))
        admin = db.scalar(select(User).where(User.username == "admin"))
        assert brand and ks and dy and admin

        spu = BrandSpu(brand_id=brand.id, name="遮瑕液", sort_order=1, is_active=True)
        db.add(spu)
        db.flush()

        # Match live DB: operation_specialist holds brand:read/update
        ops_role = db.scalar(select(Role).where(Role.code == "operation_specialist"))
        assert ops_role is not None
        extra_perms = list(db.scalars(select(Permission).where(Permission.code.in_(["brand:read", "brand:update"]))).all())
        existing_codes = {p.code for p in ops_role.permissions}
        for ep in extra_perms:
            if ep.code not in existing_codes:
                ops_role.permissions.append(ep)
        db.commit()

        # Non-rbac user who HAS brand:update (operation_specialist on unrestricted kuaishou)
        ops = _new_user(db, "ks_brand_editor", "operation_specialist", [brand], [ks])
        # Douyin specialist (restricted to clip_lab:* + *:read)
        dy_ops = _new_user(db, "dy_clip_ops", "operation_specialist", [brand], [dy])

        # Seed two clip sources tagged kuaishou vs douyin
        s_ks = ClipSource(
            brand_id=brand.id, spu_id=spu.id, created_by=admin.id,
            original_name="ks_demo.mp4", content_sha256="a" * 64,
            destination="benchmark", platform_code="kuaishou",
            size_bytes=100, storage_key="Originals/ks.mp4",
        )
        s_dy = ClipSource(
            brand_id=brand.id, spu_id=spu.id, created_by=admin.id,
            original_name="dy_demo.mp4", content_sha256="b" * 64,
            destination="benchmark", platform_code="douyin",
            size_bytes=100, storage_key="Originals/dy.mp4",
        )
        db.add_all([s_ks, s_dy])
        db.flush()
        db.add_all([
            ClipJob(source_id=s_ks.id, created_by=admin.id, kind="analyze", status="ready", progress=100),
            ClipJob(source_id=s_dy.id, created_by=admin.id, kind="analyze", status="ready", progress=100),
        ])
        db.commit()

        ops_tok, _ = create_access_token(ops.id, ops.username, ["operation_specialist"])
        dy_tok, _ = create_access_token(dy_ops.id, dy_ops.username, ["operation_specialist"])
        admin_tok, _ = create_access_token(admin.id, admin.username, ["super_admin"])

        app.dependency_overrides[get_db] = _override_db
        client = TestClient(app)

        # 0. Regression: BrandSpu must NOT have restrict_permissions / allowed_permissions
        assert not hasattr(BrandSpu, "restrict_permissions")
        assert not hasattr(BrandSpu, "allowed_permissions")
        r_tree = client.get("/api/v1/brands/tree", headers={"Authorization": f"Bearer {admin_tok}"})
        assert r_tree.status_code == 200
        r_spus = client.get(
            f"/api/v1/brands/{brand.id}/spus?include_inactive=true",
            headers={"Authorization": f"Bearer {admin_tok}"},
        )
        assert r_spus.status_code == 200

        # 1. Non-rbac:update user CANNOT alter brand permission ceiling
        r = client.patch(
            f"/api/v1/brands/{brand.id}",
            json={"restrict_permissions": True, "allowed_permissions": ["clip_lab:read"]},
            headers={"Authorization": f"Bearer {ops_tok}"},
        )
        assert r.status_code == 403

        # 2. Douyin user can list platform options, read brands, and filter clip sources by platform_code
        r_opts = client.get("/api/v1/platforms/options", headers={"Authorization": f"Bearer {dy_tok}"})
        assert r_opts.status_code == 200
        assert {p["code"] for p in r_opts.json()} == {"douyin", "kuaishou", "xiaohongshu", "wechat_channels", "tmall"}

        r_brands = client.get("/api/v1/brands", headers={"Authorization": f"Bearer {dy_tok}"})
        assert r_brands.status_code == 200

        # Douyin user cannot edit brand name (blocked by platform ceiling)
        r_brand_edit = client.patch(
            f"/api/v1/brands/{brand.id}",
            json={"name": "新名字"},
            headers={"Authorization": f"Bearer {dy_tok}"},
        )
        assert r_brand_edit.status_code == 403

        # Douyin user can upload to clip-lab WITHOUT passing platform_code -> auto-derived from user's platform
        r_up = client.post(
            "/api/v1/clip-lab/uploads",
            json={
                "destination": "benchmark",
                "brand_id": brand.id,
                "spu_id": spu.id,
                "filename": "test_dy.mp4",
                "size_bytes": 1024,
                "batch_id": "b1",
            },
            headers={"Authorization": f"Bearer {dy_tok}"},
        )
        assert r_up.status_code == 200
        from app.models.clip_lab import ClipUpload
        up_row = db.get(ClipUpload, r_up.json()["upload_id"])
        assert up_row is not None and up_row.platform_code == "douyin"

        # Cross-platform shared sources + platform_code filter + brand_color/creator_name
        r_all = client.get("/api/v1/clip-lab/sources", headers={"Authorization": f"Bearer {dy_tok}"})
        assert r_all.status_code == 200
        assert r_all.json()["total"] == 2
        first_item = r_all.json()["items"][0]
        assert first_item["brand_color"] == brand.accent_color
        assert first_item["creator_name"] == admin.display_name

        r_only_dy = client.get(
            "/api/v1/clip-lab/sources?platform_code=douyin",
            headers={"Authorization": f"Bearer {dy_tok}"},
        )
        assert r_only_dy.status_code == 200
        assert [x["original_name"] for x in r_only_dy.json()["items"]] == ["dy_demo.mp4"]

        # Admin can manage brand ceiling
        r_admin_brand = client.patch(
            f"/api/v1/brands/{brand.id}",
            json={"restrict_permissions": True, "allowed_permissions": ["clip_lab:read", "brand:read"]},
            headers={"Authorization": f"Bearer {admin_tok}"},
        )
        assert r_admin_brand.status_code == 200
        assert r_admin_brand.json()["restrict_permissions"] is True
    finally:
        app.dependency_overrides.clear()
        db.close()


def test_default_platforms_deletable_and_not_reseeded():
    from fastapi.testclient import TestClient
    from sqlalchemy.pool import StaticPool
    from app.api.deps import get_db
    from app.core.security import create_access_token
    from app.main import app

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

    def _override_db():
        s = TestingSession()
        try:
            yield s
        finally:
            s.close()

    try:
        app.dependency_overrides[get_db] = _override_db
        client = TestClient(app)

        admin = db.scalar(select(User).where(User.username == "admin"))
        assert admin is not None
        admin_tok, _ = create_access_token(admin.id, admin.username, ["super_admin"])
        headers = {"Authorization": f"Bearer {admin_tok}"}

        tmall = db.scalar(select(Platform).where(Platform.code == "tmall"))
        ks = db.scalar(select(Platform).where(Platform.code == "kuaishou"))
        assert tmall is not None and ks is not None
        assert tmall.is_system is False and ks.is_system is False

        # Bound platform still returns 409
        ks_user = _new_user(db, "ks_bound_u", "operation_specialist", [], [ks])
        assert ks_user.id is not None
        r_bound = client.delete(f"/api/v1/platforms/{ks.id}", headers=headers)
        assert r_bound.status_code == 409

        # Unbound default platform can be deleted
        r_del = client.delete(f"/api/v1/platforms/{tmall.id}", headers=headers)
        assert r_del.status_code == 200

        # Re-running seed_database must NOT recreate the deleted platform
        db.expire_all()
        seed_database(db)
        remaining_codes = {p.code for p in db.scalars(select(Platform)).all()}
        assert "tmall" not in remaining_codes
    finally:
        app.dependency_overrides.clear()
        db.close()
