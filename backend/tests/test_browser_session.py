"""Regression checks for the opt-in browser session. API clients still use bearer tokens."""
from sqlalchemy import select

from app.api.v1.audit import _build_action_filter
from app.models import AuditLog
from conftest import VIEWER_USERNAME, VIEWER_PASSWORD

SESSION = "/api/v1/auth/session"
ME = "/api/v1/auth/me"
WEB = {"X-HongMai-Web": "1", "Origin": "http://testserver"}


def test_browser_session_is_http_only_and_requires_explicit_same_origin_requests(client, db_session):
    payload = {"username": VIEWER_USERNAME, "password": VIEWER_PASSWORD}
    assert client.get(SESSION, headers=WEB).json() is None
    assert client.post(SESSION, json=payload).status_code == 403
    login = client.post(SESSION, json=payload, headers=WEB)
    assert login.status_code == 200 and login.json()["username"] == VIEWER_USERNAME
    assert "access_token" not in login.json()
    event = db_session.scalar(select(AuditLog).where(_build_action_filter("login")))
    assert event is not None and event.username == VIEWER_USERNAME
    assert VIEWER_PASSWORD not in str(event.request_summary)
    cookie = login.headers["set-cookie"].lower()
    assert "httponly" in cookie and "samesite=strict" in cookie and "path=/api/v1" in cookie
    assert client.get(ME).status_code == 401
    assert client.get(ME, headers=WEB).status_code == 200
    assert client.get(SESSION, headers=WEB).json()["username"] == VIEWER_USERNAME
    client.cookies.set("clip_playback", "expired-test-grant", domain="testserver.local", path="/api/v1/clip-lab/playback")
    other = {**WEB, "Origin": "https://unrelated.invalid"}
    assert client.delete(SESSION, headers=other).status_code == 403
    assert client.get(ME, headers=other).status_code == 403
    assert client.get(ME, headers=WEB).status_code == 200
    assert client.delete(SESSION, headers=WEB).status_code == 204
    assert "clip_playback" not in client.cookies
    assert client.get(SESSION, headers=WEB).json() is None
    assert client.get(ME, headers=WEB).status_code == 401
    legacy = client.post("/api/v1/auth/login", json=payload)
    assert legacy.json()["access_token"]
    assert "set-cookie" not in legacy.headers


def test_secure_browser_session_rotation(client, monkeypatch):
    import app.main as main
    web = {**WEB, "Origin": "https://testserver"}
    url = "https://testserver" + SESSION
    result = client.post(url, headers=web, json={"username": VIEWER_USERNAME, "password": VIEWER_PASSWORD})
    assert "secure" in result.headers["set-cookie"].lower()
    monkeypatch.setattr(main, "maybe_refresh_access_token", lambda token: token)
    restored = client.get(url, headers=web)
    assert restored.status_code == 200
    assert "httponly" in restored.headers["set-cookie"].lower()
    assert "x-refreshed-token" not in restored.headers
    assert client.get("http://testserver" + SESSION, headers=WEB).json() is None
    assert client.delete(url, headers=web).status_code == 204
    assert client.get(url, headers=web).json() is None


def test_expired_browser_session_is_cleared(client):
    from app.core.browser import cookie_name

    client.cookies.set(cookie_name(), "expired-test-grant", domain="testserver.local", path="/api/v1")
    assert client.get(SESSION, headers=WEB).status_code == 401
    assert cookie_name() not in client.cookies
    assert client.get(SESSION, headers=WEB).json() is None


def test_browser_headers(client):
    result = client.get("/api/v1/health")
    assert result.headers["x-content-type-options"] == "nosniff"
    assert result.headers["x-frame-options"] == "DENY"
    assert result.headers["referrer-policy"] == "no-referrer"
    assert result.headers["cache-control"] == "no-store"
    policy = result.headers["content-security-policy"]
    assert "frame-ancestors 'none'" in policy
    assert "script-src 'self';" in policy
