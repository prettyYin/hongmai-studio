"""Tests for announcement popup delivery and batch read acknowledgement."""
from fastapi.testclient import TestClient


def test_popup_only_targets_enabled_unread_items_and_skips_creator(
    client: TestClient,
    super_admin_headers: dict[str, str],
    operator_headers: dict[str, str],
):
    # Historic / non-popup announcement should never appear in pending-popup
    r_old = client.post(
        "/api/v1/announcements",
        headers=super_admin_headers,
        json={
            "title": "旧公告不弹窗",
            "content": "仅在右上角列表展示",
            "category": "announcement",
            "popup_enabled": False,
        },
    )
    assert r_old.status_code == 201
    old_id = r_old.json()["id"]

    # New popup-enabled changelog and announcement
    r_log = client.post(
        "/api/v1/announcements",
        headers=super_admin_headers,
        json={
            "title": "红脉工坊升级",
            "content": "全新界面与剪辑工作台上线",
            "category": "changelog",
            "version": "v2.0.0",
            "is_pinned": False,
            "popup_enabled": True,
        },
    )
    assert r_log.status_code == 201
    log_id = r_log.json()["id"]
    assert r_log.json()["popup_enabled"] is True

    r_pin = client.post(
        "/api/v1/announcements",
        headers=super_admin_headers,
        json={
            "title": "置顶重要公告",
            "content": "请查看最新通知",
            "category": "announcement",
            "is_pinned": True,
            "popup_enabled": True,
        },
    )
    assert r_pin.status_code == 201
    pin_id = r_pin.json()["id"]

    # Creator auto-marked read, so creator receives no popup
    assert client.get("/api/v1/announcements/pending-popup", headers=super_admin_headers).json() == []

    # Regular operator sees only popup_enabled items, pinned first
    pending = client.get("/api/v1/announcements/pending-popup", headers=operator_headers)
    assert pending.status_code == 200
    items = pending.json()
    assert [it["id"] for it in items] == [pin_id, log_id]
    assert old_id not in [it["id"] for it in items]
    assert all(it["is_read"] is False for it in items)

    # Batch read clears popup queue and reduces unread count accordingly (only old_id remains unread)
    ack = client.post(
        "/api/v1/announcements/read-batch",
        headers=operator_headers,
        json={"ids": [pin_id, log_id]},
    )
    assert ack.status_code == 200
    assert client.get("/api/v1/announcements/pending-popup", headers=operator_headers).json() == []
    unread = client.get("/api/v1/announcements/unread-count", headers=operator_headers).json()
    assert unread["unread_count"] == 1
