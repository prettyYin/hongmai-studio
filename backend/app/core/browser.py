"""Browser-only sessions. Bearer clients and the media cookie remain independent."""
from fastapi import Request, Response

from app.config import settings

SESSION_PATH = "/api/v1/auth/session"
API_PATH = "/api/v1"
POLICY = (
    "default-src 'self'; script-src 'self'; style-src 'self' 'unsafe-inline'; "
    "img-src 'self' data: blob: https:; media-src 'self' blob: https:; "
    "font-src 'self' data:; connect-src 'self'; worker-src 'self' blob:; "
    "object-src 'none'; base-uri 'none'; frame-ancestors 'none'; form-action 'self'"
)


def cookie_name() -> str:
    return "hongmai_clip_session" if settings.CLIP_LAB_DEV else "hongmai_session"


def trusted_browser(request: Request) -> bool:
    # Non-simple header requires CORS preflight. Never accept a form submission alone.
    if request.headers.get("x-hongmai-web") != "1":
        return False
    origin = request.headers.get("origin")
    if origin is None:
        return request.headers.get("sec-fetch-site", "same-origin") in ("same-origin", "none")
    return origin == f"{request.url.scheme}://{request.url.netloc}" or origin in settings.cors_origin_list


def set_session(response: Response, request: Request, token: str | None) -> None:
    response.set_cookie(
        cookie_name(), token or "", max_age=settings.JWT_EXPIRE_MINUTES * 60 if token else 0,
        path=API_PATH, secure=request.url.scheme == "https" or settings.APP_ENV == "production",
        httponly=True, samesite="strict",
    )


def clear_playback(response: Response, request: Request) -> None:
    response.delete_cookie(
        "clip_playback", path="/api/v1/clip-lab/playback", httponly=True,
        secure=request.url.scheme == "https", samesite="strict",
    )


def protect_response(response: Response, path: str) -> None:
    response.headers["X-Content-Type-Options"] = "nosniff"
    response.headers["Referrer-Policy"] = "no-referrer"
    response.headers["X-Frame-Options"] = "DENY"
    response.headers["Permissions-Policy"] = "camera=(), microphone=(), geolocation=()"
    # FastAPI's local documentation uses a separate renderer with CDN assets.
    if path not in ("/docs", "/redoc", "/docs/oauth2-redirect"):
        response.headers["Content-Security-Policy"] = POLICY
