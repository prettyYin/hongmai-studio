from __future__ import annotations

from fastapi import APIRouter, Depends, HTTPException, status
from sqlalchemy import func, select
from sqlalchemy.orm import Session

from app.api.deps import get_current_user, get_db, require_any_permission, require_permissions
from app.core.rbac import ALL_PERMISSION_CODES
from app.models.auth import Platform, User, UserPlatform
from app.models.base import mark_soft_deleted, tombstone_unique_value
from app.schemas.auth import (
    PlatformBrief,
    PlatformCreateRequest,
    PlatformOut,
    PlatformUpdateRequest,
)
from app.schemas.common import MessageResponse

router = APIRouter(prefix="/platforms", tags=["platforms"])


def _validate_permission_codes(codes: list[str]) -> list[str]:
    canonical = set(ALL_PERMISSION_CODES)
    unknown = sorted({c for c in codes if c not in canonical})
    if unknown:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail=f"存在未知权限编码: {', '.join(unknown)}",
        )
    return sorted(set(codes))


def _build_platform_out(platform: Platform, user_count: int) -> PlatformOut:
    return PlatformOut(
        id=platform.id,
        code=platform.code,
        name=platform.name,
        accent_color=platform.accent_color,
        sort_order=platform.sort_order,
        is_active=platform.is_active,
        is_system=platform.is_system,
        restrict_permissions=bool(platform.restrict_permissions),
        allowed_permissions=list(platform.allowed_permissions or []),
        user_count=user_count,
        created_at=platform.created_at,
        updated_at=platform.updated_at,
    )


@router.get("/options", response_model=list[PlatformBrief])
def list_platform_options(
    _: User = Depends(get_current_user),
    db: Session = Depends(get_db),
) -> list[PlatformBrief]:
    rows = db.scalars(
        select(Platform)
        .where(Platform.is_active.is_(True))
        .order_by(Platform.sort_order.asc(), Platform.id.asc())
    ).all()
    return [PlatformBrief.model_validate(p) for p in rows]


@router.get("", response_model=list[PlatformOut])
def list_platforms(
    _: User = Depends(require_any_permission("rbac:read", "brand:read")),
    db: Session = Depends(get_db),
) -> list[PlatformOut]:
    rows = db.scalars(
        select(Platform).order_by(Platform.sort_order.asc(), Platform.id.asc())
    ).all()
    counts = dict(
        db.execute(
            select(UserPlatform.platform_id, func.count(User.id))
            .join(User, User.id == UserPlatform.user_id)
            .where(User.is_deleted.is_(False))
            .group_by(UserPlatform.platform_id)
        ).all()
    )
    return [_build_platform_out(p, int(counts.get(p.id, 0))) for p in rows]


@router.post("", response_model=PlatformOut, status_code=status.HTTP_201_CREATED)
def create_platform(
    body: PlatformCreateRequest,
    current_user: User = Depends(require_permissions("rbac:create")),
    db: Session = Depends(get_db),
) -> PlatformOut:
    code = body.code.strip().lower()
    name = body.name.strip()
    if not code or not name:
        raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail="平台编码和名称不能为空")
    if db.scalar(select(Platform).where(func.lower(Platform.code) == code)) is not None:
        raise HTTPException(status_code=status.HTTP_409_CONFLICT, detail=f"平台编码 '{code}' 已存在")
    if db.scalar(select(Platform).where(Platform.name == name)) is not None:
        raise HTTPException(status_code=status.HTTP_409_CONFLICT, detail=f"平台名称 '{name}' 已存在")

    allowed = _validate_permission_codes(body.allowed_permissions)
    if body.sort_order is not None:
        sort_order = body.sort_order
    else:
        max_sort = db.scalar(select(func.max(Platform.sort_order)))
        sort_order = (max_sort + 1) if max_sort is not None else 1

    platform = Platform(
        code=code,
        name=name,
        accent_color=body.accent_color.strip() if body.accent_color and body.accent_color.strip() else None,
        sort_order=sort_order,
        is_active=body.is_active,
        is_system=False,
        restrict_permissions=body.restrict_permissions,
        allowed_permissions=allowed if body.restrict_permissions else [],
        created_by=current_user.id,
    )
    db.add(platform)
    db.commit()
    db.refresh(platform)
    return _build_platform_out(platform, 0)


@router.patch("/{platform_id}", response_model=PlatformOut)
def update_platform(
    platform_id: int,
    body: PlatformUpdateRequest,
    current_user: User = Depends(require_permissions("rbac:update")),
    db: Session = Depends(get_db),
) -> PlatformOut:
    platform = db.scalar(select(Platform).where(Platform.id == platform_id))
    if platform is None:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="平台不存在")

    updates = body.model_dump(exclude_unset=True)
    if "name" in updates:
        raw_name = updates["name"]
        if not raw_name or not str(raw_name).strip():
            raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail="平台名称不能为空")
        new_name = str(raw_name).strip()
        dup = db.scalar(select(Platform).where(Platform.name == new_name, Platform.id != platform.id))
        if dup is not None:
            raise HTTPException(status_code=status.HTTP_409_CONFLICT, detail=f"平台名称 '{new_name}' 已存在")
        platform.name = new_name
    if "accent_color" in updates:
        raw_color = updates["accent_color"]
        platform.accent_color = raw_color.strip() if isinstance(raw_color, str) and raw_color.strip() else None
    if "sort_order" in updates and updates["sort_order"] is not None:
        platform.sort_order = int(updates["sort_order"])
    if "is_active" in updates and updates["is_active"] is not None:
        platform.is_active = bool(updates["is_active"])
    if "restrict_permissions" in updates and updates["restrict_permissions"] is not None:
        platform.restrict_permissions = bool(updates["restrict_permissions"])
    if "allowed_permissions" in updates and updates["allowed_permissions"] is not None:
        platform.allowed_permissions = _validate_permission_codes(updates["allowed_permissions"])

    platform.updated_by = current_user.id
    db.commit()
    db.refresh(platform)
    count = int(
        db.scalar(
            select(func.count(User.id))
            .join(UserPlatform, UserPlatform.user_id == User.id)
            .where(UserPlatform.platform_id == platform.id, User.is_deleted.is_(False))
        )
        or 0
    )
    return _build_platform_out(platform, count)


@router.delete("/{platform_id}", response_model=MessageResponse)
def delete_platform(
    platform_id: int,
    current_user: User = Depends(require_permissions("rbac:delete")),
    db: Session = Depends(get_db),
) -> MessageResponse:
    platform = db.scalar(select(Platform).where(Platform.id == platform_id))
    if platform is None:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="平台不存在")
    if platform.is_system:
        raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail="系统内置平台不可删除，可设为停用")
    bound_count = int(
        db.scalar(
            select(func.count(User.id))
            .join(UserPlatform, UserPlatform.user_id == User.id)
            .where(UserPlatform.platform_id == platform.id, User.is_deleted.is_(False))
        )
        or 0
    )
    if bound_count > 0:
        raise HTTPException(
            status_code=status.HTTP_409_CONFLICT,
            detail=f"仍有 {bound_count} 个账号绑定该平台，请先移除账号绑定后再删除",
        )
    platform.code = tombstone_unique_value(platform.code, platform.id, 64)
    platform.name = tombstone_unique_value(platform.name, platform.id, 100)
    mark_soft_deleted(platform, current_user.id)
    db.commit()
    return MessageResponse(message="平台已删除")
