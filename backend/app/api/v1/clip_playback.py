"""Native video range requests cannot set the application's Authorization header."""
from time import time
from typing import Literal

import jwt
from fastapi import APIRouter, HTTPException, Request, Response
from fastapi.responses import FileResponse

from app.api.deps import load_active_user
from app.api.v1 import clip_lab, clip_library, clip_remix
from app.api.v1.clip_lab import DB, Reader
from app.config import settings
from app.core.rbac import user_has_permissions
from app.core.security import decode_access_token

router = APIRouter(prefix="/clip-lab/playback", tags=["剪辑工作台"])
COOKIE = "clip_playback"
PATH = "/api/v1/clip-lab/playback"
AUDIENCE = "clip-preview"


@router.get("/session")
def start_session(request: Request, response: Response, user: Reader):
    # The media grant must never outlive the bearer credential that authorized it.
    bearer = request.headers["authorization"].split(None, 1)[1]
    now = int(time())
    expires = min(int(decode_access_token(bearer)["exp"]), now + 900)
    token = jwt.encode(
        {"aud": AUDIENCE, "uid": user.id, "exp": expires},
        settings.JWT_SECRET_KEY, algorithm=settings.JWT_ALGORITHM,
    )
    response.set_cookie(COOKIE, token, path=PATH, max_age=expires - now,
                        httponly=True, secure=request.url.scheme == "https", samesite="strict")
    response.headers["Cache-Control"] = "private, no-store"
    return {"user_id": user.id, "expires_in": expires - now}


@router.delete("/session", status_code=204)
def end_session(request: Request, response: Response):
    response.delete_cookie(COOKIE, path=PATH, httponly=True,
                           secure=request.url.scheme == "https", samesite="strict")


@router.get("/{user_id}/{kind}/{item_id}")
def stream(
    user_id: int,
    kind: Literal["sources", "remixes", "assets", "custom"],
    item_id: int,
    request: Request,
    db: DB,
    edition: Literal["default", "original"] = "default",
    segment: int | None = None,
    slot_key: str | None = None,
    media: Literal["video", "cover"] = "video",
    staged: bool = False,
) -> FileResponse:
    try:
        claims = jwt.decode(request.cookies.get(COOKIE, ""), settings.JWT_SECRET_KEY,
                            algorithms=[settings.JWT_ALGORITHM], audience=AUDIENCE,
                            options={"require": ["uid", "exp", "aud"]})
    except jwt.InvalidTokenError:
        raise HTTPException(401, "播放授权已过期") from None
    if claims["uid"] != user_id:
        raise HTTPException(401, "播放账号已切换")
    # Recheck account, role, product visibility and output status on every seek.
    user = load_active_user(user_id, db)
    if not user_has_permissions(user, ("clip_lab:read",)):
        raise HTTPException(403, "无权预览视频")
    if kind == "custom":
        from app.services import clip_custom_replace

        if not slot_key:
            raise HTTPException(400, "缺少槽位参数")
        source = clip_lab._one(db, user, item_id, ready=True)[0]
        path, mime = clip_custom_replace.resolve_custom_media_path(
            db, user, source, slot_key, media, staged=staged
        )
        return FileResponse(path, media_type=mime, headers=clip_lab.PRIVATE_MEDIA)
    if kind == "assets":
        return clip_library.preview(item_id, user, db, segment=segment, edition=edition)
    preview = clip_lab.preview if kind == "sources" else clip_remix.preview
    return preview(item_id, db, user)
