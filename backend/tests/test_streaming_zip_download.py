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
