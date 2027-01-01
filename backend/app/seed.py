from __future__ import annotations

from sqlalchemy import select
from sqlalchemy.orm import Session

from app.config import settings
from app.core.rbac import (
    ALL_PERMISSION_CODES,
    DEFAULT_CLIP_ONLY_ALLOWED_PERMS,
    LEGACY_PERMISSION_MIGRATION_MAP,
    PERMISSION_DEFINITIONS,
    PRESET_ROLES,
)
from app.core.security import hash_password
from app.database import SessionLocal
from app.models.auth import Brand, Permission, Platform, Role, User
from app.models.system import SystemConfig

DEFAULT_PLATFORMS: list[dict[str, object]] = [
    {
        "code": "douyin",
        "name": "抖音",
        "accent_color": "#fe2c55",
        "sort_order": 1,
        "is_active": True,
        "is_system": False,
        "restrict_permissions": True,
        "allowed_permissions": DEFAULT_CLIP_ONLY_ALLOWED_PERMS,
    },
    {
        "code": "kuaishou",
        "name": "快手",
        "accent_color": "#ff5000",
        "sort_order": 2,
        "is_active": True,
        "is_system": False,
        "restrict_permissions": False,
        "allowed_permissions": [],
    },
    {
        "code": "xiaohongshu",
        "name": "小红书",
        "accent_color": "#ff2442",
        "sort_order": 3,
        "is_active": True,
        "is_system": False,
        "restrict_permissions": True,
        "allowed_permissions": DEFAULT_CLIP_ONLY_ALLOWED_PERMS,
    },
    {
        "code": "wechat_channels",
        "name": "视频号",
        "accent_color": "#07c160",
        "sort_order": 4,
        "is_active": True,
        "is_system": False,
        "restrict_permissions": True,
        "allowed_permissions": DEFAULT_CLIP_ONLY_ALLOWED_PERMS,
    },
    {
        "code": "tmall",
        "name": "天猫",
        "accent_color": "#ff0036",
        "sort_order": 5,
        "is_active": True,
        "is_system": False,
        "restrict_permissions": True,
        "allowed_permissions": DEFAULT_CLIP_ONLY_ALLOWED_PERMS,
    },
]

DEFAULT_BRANDS: list[dict[str, object]] = [
    {
        "code": "CENSTO",
        "name": "三资堂",
        "logo_text": "三",
        "accent_color": "#f43f5e",
        "sort_order": 1,
        "is_active": True,
    },
    {
        "code": "CREATOR",
        "name": "造物者",
        "logo_text": "造",
        "accent_color": "#0ea5e9",
        "sort_order": 2,
        "is_active": True,
    },
]

DEFAULT_SYSTEM_CONFIGS: dict[str, tuple[object, str]] = {
    "live_monitor_default_interval_sec": (120, "直播间默认轮询间隔（秒）"),
    "live_monitor_dashboard_refresh_sec": (30, "直播监控看板页面自动刷新间隔（秒）"),
    "live_monitor_debounce_count": (2, "直播状态变更连续确认防抖次数"),
    "live_monitor_debounce_recheck_sec": (30, "状态疑似变更后的短时快速复核间隔（秒）"),
    "live_monitor_window": (
        {"enabled": True, "start": "09:00", "end": "23:00"},
        "直播监控每日生效时段（Asia/Shanghai）",
    ),
    "live_monitor_web_cookie_enabled": (True, "公开直播间 Web 探测是否启用小号 Cookie"),
    "default_comment_pick_count": (10, "包装下单默认随机抽取评论条数"),
    "yunyeka_poll_interval_sec": (30, "嗨创订单状态后台批量轮询间隔（秒）"),
}


def seed_database(db: Session) -> None:
    """Idempotently seed permissions, preset roles, system configs, and initial super_admin."""
    # 1. Permissions (upsert canonical definitions & identify obsolete permissions)
    all_perm_rows = list(db.scalars(select(Permission)).all())
    existing_perms = {p.code: p for p in all_perm_rows}
    newly_created_codes: set[str] = set()
    for code, name, module in PERMISSION_DEFINITIONS:
        perm = existing_perms.get(code)
        if perm is None:
            perm = Permission(code=code, name=name, module=module)
            db.add(perm)
            existing_perms[code] = perm
            newly_created_codes.add(code)
        else:
            if perm.name != name or perm.module != module:
                perm.name = name
                perm.module = module
    db.flush()

    canonical_set = set(ALL_PERMISSION_CODES)
    obsolete_codes = {code for code in existing_perms if code not in canonical_set}

    # 2. Preset Roles (idempotently migrate legacy 'operator' -> 'operation_specialist' + legacy coarse permissions)
    existing_roles = {
        r.code: r for r in db.scalars(select(Role)).all()
    }
    legacy_operator = existing_roles.get("operator")
    if legacy_operator is not None and "operation_specialist" not in existing_roles:
        legacy_operator.code = "operation_specialist"
        legacy_operator.name = str(PRESET_ROLES["operation_specialist"]["name"])
        existing_roles["operation_specialist"] = legacy_operator
        existing_roles.pop("operator", None)
        db.flush()

    # One-time legacy permission expansion when obsolete coarse codes still exist in DB
    if obsolete_codes:
        is_v1_coarse_migration = bool(
            obsolete_codes & {"live:write", "material:write", "system:config", "rbac:manage", "brand:manage"}
        )
        for role in existing_roles.values():
            role_codes = {p.code for p in role.permissions}
            if is_v1_coarse_migration:
                if not (role_codes & obsolete_codes) and "material:read" not in role_codes:
                    continue
                expanded = set(role_codes)
                for old_code in role_codes:
                    if old_code in LEGACY_PERMISSION_MIGRATION_MAP:
                        expanded.update(LEGACY_PERMISSION_MIGRATION_MAP[old_code])
                if role.code == "operations_manager" or (
                    ("管理" in role.name or "经理" in role.name) and "rbac:manage" in role_codes
                ):
                    expanded.add("material:read_all")
            else:
                if not (role_codes & obsolete_codes):
                    continue
                expanded = set(role_codes)
                for old_code in role_codes:
                    if old_code in obsolete_codes and old_code in LEGACY_PERMISSION_MIGRATION_MAP:
                        expanded.update(LEGACY_PERMISSION_MIGRATION_MAP[old_code])
            role.permissions = [
                existing_perms[c]
                for c in ALL_PERMISSION_CODES
                if c in expanded and c in existing_perms
            ]
        for old_code in obsolete_codes:
            old_perm = existing_perms.pop(old_code, None)
            if old_perm is not None:
                db.delete(old_perm)
        db.flush()

    for role_code, role_cfg in PRESET_ROLES.items():
        role = existing_roles.get(role_code)
        perm_codes = list(role_cfg["permissions"])  # type: ignore[arg-type]
        target_perms = [existing_perms[c] for c in perm_codes if c in existing_perms]
        if role is None:
            role = Role(
                code=role_code,
                name=str(role_cfg["name"]),
                description=str(role_cfg["description"]),
                is_system=bool(role_cfg["is_system"]),
            )
            role.permissions = target_perms
            db.add(role)
            existing_roles[role_code] = role
        else:
            if role_code == "operation_specialist" and role.name != str(role_cfg["name"]):
                role.name = str(role_cfg["name"])
            if role_code in ("super_admin", "viewer"):
                # Ensure super_admin and read-only viewer always hold exact canonical permission sets
                role.permissions = target_perms
    db.flush()

    # One-time smooth backfill for newly inserted fine-grained permissions only
    if newly_created_codes:
        for role in existing_roles.values():
            if role.code == "super_admin":
                continue
            role_codes = {p.code for p in role.permissions}
            to_add: set[str] = set()
            if "announcement:read" in newly_created_codes and (
                role.code == "operation_specialist"
                or (role.code != "viewer" and bool(role_codes & {"material:read", "live:read"}))
            ):
                to_add.add("announcement:read")
            if "material:recover_tag" in newly_created_codes and (
                role.code == "operation_specialist" or "rename:execute" in role_codes
            ):
                to_add.add("material:recover_tag")
            if "visibility:recover_delete" in newly_created_codes and (
                role.code == "operation_specialist" or "visibility:delete" in role_codes
            ):
                to_add.add("visibility:recover_delete")
            if "sys_dsp_web:relogin" in newly_created_codes and "sys_dsp_web:update" in role_codes:
                to_add.add("sys_dsp_web:relogin")
            if "sys_creator:relogin" in newly_created_codes and "sys_creator:update" in role_codes:
                to_add.add("sys_creator:relogin")
            if "sys_session_alert:read" in newly_created_codes and "sys_params:read" in role_codes:
                to_add.add("sys_session_alert:read")
            if "sys_session_alert:update" in newly_created_codes and "sys_params:update" in role_codes:
                to_add.add("sys_session_alert:update")
            if "comment:read_all" in newly_created_codes and (
                role.code in ("operations_manager", "admin")
                or "material:read_all" in role_codes
            ):
                to_add.add("comment:read_all")
            if "visibility:read_all" in newly_created_codes and (
                role.code in ("operations_manager", "admin")
                or "material:read_all" in role_codes
            ):
                to_add.add("visibility:read_all")
            if to_add:
                merged_codes = role_codes | to_add
                role.permissions = [
                    existing_perms[c]
                    for c in ALL_PERMISSION_CODES
                    if c in merged_codes and c in existing_perms
                ]
        db.flush()

    # 3. Default System Configs
    existing_configs = {
        c.key: c for c in db.scalars(select(SystemConfig)).all()
    }
    for key, (value, desc) in DEFAULT_SYSTEM_CONFIGS.items():
        if key not in existing_configs:
            db.add(SystemConfig(key=key, value=value, description=desc))
    db.flush()

    # 4. Initial Super Admin User
    admin_username = settings.INITIAL_ADMIN_USERNAME.strip() or "admin"
    admin_user = db.scalar(select(User).where(User.username == admin_username))
    super_admin_role = existing_roles["super_admin"]
    if admin_user is None:
        admin_user = User(
            username=admin_username,
            display_name="超级管理员",
            password_hash=hash_password(settings.INITIAL_ADMIN_PASSWORD),
            is_active=True,
            must_change_password=False,
            is_deleted=False,
        )
        admin_user.roles = [super_admin_role]
        db.add(admin_user)
    else:
        if admin_user.display_name in ("系统超级管理员", "超级管理admin", "超级管理员admin"):
            admin_user.display_name = "超级管理员"
        if all(r.code != "super_admin" for r in admin_user.roles):
            admin_user.roles.append(super_admin_role)

    # 5. Initial Preset Brands (ONLY CENSTO & CREATOR; products intentionally remain empty)
    all_brands = list(db.scalars(select(Brand)).all())
    existing_brands_by_lower_code = {b.code.lower(): b for b in all_brands}
    existing_brands_by_name = {b.name: b for b in all_brands}
    for brand_cfg in DEFAULT_BRANDS:
        code = str(brand_cfg["code"])
        name = str(brand_cfg["name"])
        by_name = existing_brands_by_name.get(name)
        by_code = existing_brands_by_lower_code.get(code.lower())
        if by_name is None and by_code is None:
            brand = Brand(
                code=code,
                name=name,
                logo_text=str(brand_cfg["logo_text"]),
                accent_color=str(brand_cfg["accent_color"]),
                sort_order=int(brand_cfg["sort_order"]),  # type: ignore[arg-type]
                is_active=bool(brand_cfg["is_active"]),
            )
            db.add(brand)
            existing_brands_by_lower_code[code.lower()] = brand
            existing_brands_by_name[name] = brand
        elif by_name is not None and by_code is None:
            # Align legacy brand code if matched by Chinese name
            if by_name.code.lower() in {"sanzitang", "zaowuzhe"}:
                existing_brands_by_lower_code.pop(by_name.code.lower(), None)
                by_name.code = code
                existing_brands_by_lower_code[code.lower()] = by_name

    # 6. Default Platforms (one-time init & clear is_system so deleted platforms stay deleted)
    all_platforms = list(db.scalars(select(Platform)).all())
    existing_platforms = {p.code.lower(): p for p in all_platforms}
    default_platforms_flag = db.scalar(
        select(SystemConfig).where(SystemConfig.key == "rbac_default_platforms_seeded_v1")
    )
    if default_platforms_flag is None:
        for p in all_platforms:
            if p.is_system:
                p.is_system = False
        for p_cfg in DEFAULT_PLATFORMS:
            p_code = str(p_cfg["code"]).lower()
            if p_code not in existing_platforms:
                platform = Platform(
                    code=str(p_cfg["code"]),
                    name=str(p_cfg["name"]),
                    accent_color=str(p_cfg["accent_color"]),
                    sort_order=int(p_cfg["sort_order"]),  # type: ignore[arg-type]
                    is_active=bool(p_cfg["is_active"]),
                    is_system=False,
                    restrict_permissions=bool(p_cfg["restrict_permissions"]),
                    allowed_permissions=list(p_cfg["allowed_permissions"]),  # type: ignore[arg-type]
                )
                db.add(platform)
                existing_platforms[p_code] = platform
        db.add(
            SystemConfig(
                key="rbac_default_platforms_seeded_v1",
                value=True,
                description="One-time default platforms initialization and clearing is_system",
            )
        )
        db.flush()

    # 7. One-time backfill: grant clip_lab:* to existing operation_specialist & operations_manager
    clip_roles_flag = db.scalar(select(SystemConfig).where(SystemConfig.key == "rbac_clip_lab_roles_backfilled_v1"))
    if clip_roles_flag is None:
        clip_full = ["clip_lab:read", "clip_lab:import", "clip_lab:annotate", "clip_lab:export"]
        for r_code in ("operation_specialist", "operations_manager"):
            role = existing_roles.get(r_code)
            if role is None:
                continue
            current_codes = {p.code for p in role.permissions}
            merged = current_codes | set(clip_full)
            role.permissions = [
                existing_perms[c]
                for c in ALL_PERMISSION_CODES
                if c in merged and c in existing_perms
            ]
        db.add(
            SystemConfig(
                key="rbac_clip_lab_roles_backfilled_v1",
                value=True,
                description="One-time backfill granting clip_lab:* permissions to operation roles",
            )
        )
        db.flush()

    # 8. One-time backfill: assign existing users with no platforms to kuaishou
    user_platforms_flag = db.scalar(select(SystemConfig).where(SystemConfig.key == "rbac_user_platforms_backfilled_v1"))
    if user_platforms_flag is None:
        ks_platform = existing_platforms.get("kuaishou")
        if ks_platform is not None:
            for u in db.scalars(select(User).where(User.is_deleted.is_(False))).all():
                if not u.platforms:
                    u.platforms = [ks_platform]
        db.add(
            SystemConfig(
                key="rbac_user_platforms_backfilled_v1",
                value=True,
                description="One-time backfill assigning existing users to Kuaishou platform",
            )
        )
        db.flush()

    db.commit()


def run_seed() -> None:
    db = SessionLocal()
    try:
        seed_database(db)
    finally:
        db.close()


if __name__ == "__main__":
    run_seed()
