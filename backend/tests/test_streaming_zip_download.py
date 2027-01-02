"""Unit tests for short-lived download tickets and zero-disk streaming ZIP_STORED."""
from __future__ import annotations

import io
import zipfile

from app.services import clip_download


def test_streaming_zip_stored_exact_size_and_utf8_integrity(tmp_path):
    f1 = tmp_path / "a.mp4"
    f2 = tmp_path / "b.mp4"
    f3 = tmp_path / "c.mp4"
    d1 = b"\x00\x00\x00\x18ftypmp42" + b"A" * (300 * 1024 + 17)
    d2 = b"second-video-content-" * 1024
    d3 = b"dup-name-content"
    f1.write_bytes(d1)
    f2.write_bytes(d2)
    f3.write_bytes(d3)

    entries = clip_download.dedup_arcnames([
        ("三资堂/小蛮腰/成片一.mp4", f1),
        ("成片二.mp4", f2),
        ("成片二.mp4", f3),  # colliding name -> 成片二 (2).mp4
    ])
    expected_size = clip_download.compute_zip_size(entries)
    raw = b"".join(clip_download.iter_zip_stored(entries, chunk_size=64 * 1024))
    assert len(raw) == expected_size

    with zipfile.ZipFile(io.BytesIO(raw), "r") as zf:
        assert zf.testzip() is None
        assert zf.namelist() == [
            "三资堂/小蛮腰/成片一.mp4",
            "成片二.mp4",
            "成片二 (2).mp4",
        ]
        assert zf.read("三资堂/小蛮腰/成片一.mp4") == d1
        assert zf.read("成片二.mp4") == d2
        assert zf.read("成片二 (2).mp4") == d3


def test_ticket_store_and_content_disposition():
    tok = clip_download.issue_ticket({"kind": "zip", "count": 5}, ttl_seconds=60)
    data = clip_download.get_ticket(tok)
    assert data == {"kind": "zip", "count": 5}
    # Second probe within TTL still works for browser download managers
    assert clip_download.get_ticket(tok) == {"kind": "zip", "count": 5}
    assert clip_download.get_ticket("nonexistent-token") is None

    expired = clip_download.issue_ticket({"kind": "single"}, ttl_seconds=0)
    assert clip_download.get_ticket(expired) is None

    hdr = clip_download.content_disposition("裂变成片.zip", "clip_outputs.zip")
    assert 'filename="clip_outputs.zip"' in hdr
    assert "filename*=UTF-8''%E8%A3%82%E5%8F%98%E6%88%90%E7%89%87.zip" in hdr


def test_streaming_zip_empty_and_zip64_plan(tmp_path):
    empty_size = clip_download.compute_zip_size([])
    raw_empty = b"".join(clip_download.iter_zip_stored([]))
    assert len(raw_empty) == empty_size
    with zipfile.ZipFile(io.BytesIO(raw_empty), "r") as zf:
        assert zf.testzip() is None
        assert zf.namelist() == []

    # Verify ZIP64 math triggers cleanly for >4GB virtual size
    dummy = tmp_path / "dummy.mp4"
    dummy.write_bytes(b"x")
    z64, per_entry, _cd_off, _cd_sz = clip_download._plan_zip64([("huge.mp4", dummy, 5 * 1024**3)])
    assert z64 is True
    assert per_entry == [True]


def test_batch_individual_download_tickets_dedup_and_distinct(tmp_path):
    f1 = tmp_path / "m1.mp4"
    f2 = tmp_path / "m2.mp4"
    f1.write_bytes(b"video-one")
    f2.write_bytes(b"video-two")

    deduped = clip_download.dedup_arcnames([("成片.mp4", f1), ("成片.mp4", f2)])
    assert [name for name, _, _ in deduped] == ["成片.mp4", "成片 (2).mp4"]

    tokens = [
        clip_download.issue_ticket(
            {"kind": "single", "user_id": 1, "path": str(p), "filename": name},
            ttl_seconds=300,
        )
        for name, p, _ in deduped
    ]
    assert len(set(tokens)) == 2
    assert clip_download.get_ticket(tokens[0])["filename"] == "成片.mp4"
    assert clip_download.get_ticket(tokens[1])["filename"] == "成片 (2).mp4"
    assert clip_download.get_ticket(tokens[0])["kind"] == "single"


def test_remix_master_encoding_defaults_balanced_hd():
    from app.services import clip_remix_media

    assert clip_remix_media.MASTER_OUTPUT_CRF == 21
    assert clip_remix_media.MASTER_OUTPUT_MAXRATE == "6M"
    assert clip_remix_media.MASTER_OUTPUT_BUFSIZE == "12M"


def test_stateless_hmac_ticket_survives_memory_clear_and_rejects_tamper():
    assert clip_download.DEFAULT_TICKET_TTL_SECONDS >= 3600

    tok = clip_download.issue_ticket(
        {"kind": "single", "user_id": 7, "rel_path": "Remixes/1/movie.mp4", "filename": "demo.mp4"}
    )
    assert tok.startswith("v1.")

    # Simulate backend process restart wiping in-memory store
    with clip_download._lock:
        clip_download._tickets.clear()

    resolved = clip_download.get_ticket(tok)
    assert resolved == {
        "kind": "single",
        "user_id": 7,
        "rel_path": "Remixes/1/movie.mp4",
        "filename": "demo.mp4",
    }

    # Tampering body or signature must fail verification
    parts = tok.split(".")
    assert len(parts) == 3
    tampered_sig = f"{parts[0]}.{parts[1]}.{'A' if parts[2][0] != 'A' else 'B'}{parts[2][1:]}"
    assert clip_download.get_ticket(tampered_sig) is None
    tampered_body = f"{parts[0]}.{'A' if parts[1][0] != 'A' else 'B'}{parts[1][1:]}.{parts[2]}"
    assert clip_download.get_ticket(tampered_body) is None

    # Expired token returns None immediately
    expired = clip_download.issue_ticket({"kind": "single", "filename": "old.mp4"}, ttl_seconds=0)
    assert expired.startswith("v1.")
    assert clip_download.get_ticket(expired) is None


def test_download_by_ticket_resumable_headers_range_and_traversal(tmp_path, monkeypatch):
    from fastapi import FastAPI
    from fastapi.testclient import TestClient
    from app.api.v1 import clip_remix
    from app.config import settings

    media_root = tmp_path / "media"
    movie = media_root / "Remixes" / "99" / "movie.mp4"
    movie.parent.mkdir(parents=True, exist_ok=True)
    payload = bytes(i % 256 for i in range(4096))
    movie.write_bytes(payload)

    monkeypatch.setattr(settings, "CLIP_MEDIA_ROOT", str(media_root))

    app = FastAPI()
    app.include_router(clip_remix.router, prefix="/api/v1")
    client = TestClient(app)

    # Verify _ticket_file_payload produces rel_path against real CLIP_MEDIA_ROOT
    assert clip_remix._ticket_file_payload(movie) == {"rel_path": "Remixes/99/movie.mp4"}

    tok = clip_download.issue_ticket(
        {"kind": "single", "user_id": 1, **clip_remix._ticket_file_payload(movie), "filename": "测试成片.mp4"}
    )
    r_full = client.get(f"/api/v1/clip-lab/remixes/download?ticket={tok}")
    assert r_full.status_code == 200
    assert r_full.content == payload
    assert len(r_full.headers.get_list("content-disposition")) == 1
    cache_control = r_full.headers.get("cache-control", "")
    assert "private, no-cache" in cache_control
    assert "no-store" not in cache_control
    assert r_full.headers.get("accept-ranges") == "bytes"
    assert r_full.headers.get("etag")
    assert r_full.headers.get("last-modified")

    r_range = client.get(
        f"/api/v1/clip-lab/remixes/download?ticket={tok}",
        headers={"Range": "bytes=1024-2047"},
    )
    assert r_range.status_code == 206
    assert r_range.content == payload[1024:2048]
    assert len(r_range.content) == 1024
    assert r_range.headers.get("content-range") == f"bytes 1024-2047/{len(payload)}"

    # Path traversal must be rejected with 404
    outside = tmp_path / "secret.mp4"
    outside.write_bytes(b"secret")
    bad_tok = clip_download.issue_ticket(
        {"kind": "single", "user_id": 1, "rel_path": "../secret.mp4", "filename": "secret.mp4"}
    )
    r_bad = client.get(f"/api/v1/clip-lab/remixes/download?ticket={bad_tok}")
    assert r_bad.status_code == 404
