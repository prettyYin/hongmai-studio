"""Short-lived download tickets and zero-temp-disk streaming ZIP_STORED generator."""
from __future__ import annotations

import base64
import hashlib
import hmac
import json
import secrets
import struct
import threading
import time
import zlib
from collections.abc import Iterator
from pathlib import Path
from urllib.parse import quote

from app.config import settings

DEFAULT_TICKET_TTL_SECONDS = 7200
MAX_TICKETS = 512
_STATELESS_MAX_LEN = 2048
_ZIP_CHUNK_SIZE = 256 * 1024
_ZIP32_LIMIT = 0xFFFFFFFF
_ZIP32_COUNT_LIMIT = 0xFFFF

_lock = threading.Lock()
_tickets: dict[str, tuple[float, dict]] = {}


def _signing_key() -> bytes:
    secret = (settings.JWT_SECRET_KEY or "hongmai-clip-download-fallback").encode("utf-8")
    return hmac.new(secret, b"clip-download-ticket-v1", hashlib.sha256).digest()


def _b64e(raw: bytes) -> str:
    return base64.urlsafe_b64encode(raw).rstrip(b"=").decode("ascii")


def _b64d(text: str) -> bytes:
    pad = "=" * (-len(text) % 4)
    return base64.urlsafe_b64decode((text + pad).encode("ascii"))


def content_disposition(filename: str, fallback: str = "download") -> str:
    """Build RFC 5987 Content-Disposition header supporting UTF-8 filenames."""
    clean_fallback = "".join(c if 32 <= ord(c) < 127 and c not in '"\\' else "_" for c in fallback).strip() or "download"
    encoded = quote(filename, safe="")
    return f'attachment; filename="{clean_fallback}"; filename*=UTF-8\'\'{encoded}'


def issue_ticket(payload: dict, ttl_seconds: int = DEFAULT_TICKET_TTL_SECONDS) -> str:
    """Issue a download token bound to the pre-authorized payload.

    Compact payloads (single-file and small ZIP tickets) are encoded as stateless
    HMAC-SHA256 `v1.<body.sig>` tokens so they survive server restarts and never
    consume RAM. Oversized ZIP entry lists fall back to the in-memory store.
    """
    ttl = float(ttl_seconds)
    exp = time.time() + ttl
    envelope = {"p": dict(payload), "exp": exp, "n": secrets.token_hex(4)}
    raw = json.dumps(envelope, ensure_ascii=False, separators=(",", ":")).encode("utf-8")
    body = _b64e(raw)
    if len(body) <= _STATELESS_MAX_LEN:
        sig = _b64e(hmac.new(_signing_key(), body.encode("ascii"), hashlib.sha256).digest())
        return f"v1.{body}.{sig}"

    now = time.monotonic()
    expires_at = now + ttl
    token = secrets.token_urlsafe(32)
    with _lock:
        expired = [k for k, (e, _) in _tickets.items() if e <= now]
        for k in expired:
            _tickets.pop(k, None)
        while len(_tickets) >= MAX_TICKETS:
            oldest_key = min(_tickets.items(), key=lambda kv: kv[1][0])[0]
            _tickets.pop(oldest_key, None)
        _tickets[token] = (expires_at, dict(payload))
    return token


def get_ticket(token: str) -> dict | None:
    """Resolve a live download ticket, returning None if invalid or expired."""
    if not token:
        return None
    if token.startswith("v1."):
        parts = token.split(".")
        if len(parts) != 3:
            return None
        _ver, body, sig = parts
        if not body or not sig:
            return None
        expected = _b64e(hmac.new(_signing_key(), body.encode("ascii"), hashlib.sha256).digest())
        if not hmac.compare_digest(expected, sig):
            return None
        try:
            envelope = json.loads(_b64d(body).decode("utf-8"))
        except (ValueError, TypeError, UnicodeDecodeError):
            return None
        if not isinstance(envelope, dict):
            return None
        try:
            exp = float(envelope.get("exp", 0))
        except (ValueError, TypeError):
            return None
        if exp <= time.time():
            return None
        data = envelope.get("p")
        return dict(data) if isinstance(data, dict) else None

    now = time.monotonic()
    with _lock:
        entry = _tickets.get(token)
        if entry is None:
            return None
        expires_at, payload = entry
        if expires_at <= now:
            _tickets.pop(token, None)
            return None
        return dict(payload)


def dedup_arcnames(raw_entries: list[tuple[str, Path]]) -> list[tuple[str, Path, int]]:
    """Stat files and deduplicate colliding ZIP archive paths deterministically."""
    seen: dict[str, int] = {}
    out: list[tuple[str, Path, int]] = []
    for arcname, path in raw_entries:
        size = path.stat().st_size
        norm = arcname.replace("\\", "/").lstrip("/") or path.name
        key = norm.lower()
        if key not in seen:
            seen[key] = 1
            final_name = norm
        else:
            p = Path(norm)
            idx = seen[key] + 1
            while True:
                cand = f"{p.stem} ({idx}){p.suffix}"
                if p.parent.as_posix() not in ("", "."):
                    cand = f"{p.parent.as_posix()}/{cand}"
                if cand.lower() not in seen:
                    seen[key] = idx
                    seen[cand.lower()] = 1
                    final_name = cand
                    break
                idx += 1
        out.append((final_name, path, int(size)))
    return out


def _plan_zip64(entries: list[tuple[str, Path, int]]) -> tuple[bool, list[bool], int, int]:
    """Return (archive_zip64, per_entry_zip64, cd_offset, cd_size) with exact byte precision."""
    offset = 0
    per_entry_z64: list[bool] = []
    cd_size = 0
    any_z64 = False

    for name, _path, size in entries:
        name_len = len(name.encode("utf-8"))
        need_entry_z64 = (size > _ZIP32_LIMIT) or (offset > _ZIP32_LIMIT)
        per_entry_z64.append(need_entry_z64)
        if need_entry_z64:
            any_z64 = True
        # Local file header (30 + name) + data + data descriptor (16 or 24 for zip64)
        # Central directory extra field for zip64: header(4) + orig_size(8) + comp_size(8) + offset(8) = 28
        if need_entry_z64:
            # Local header includes 20-byte zip64 extra (orig + comp = 0 placeholders)
            lfh_size = 30 + name_len + 20
            dd_size = 24
            cd_extra = 28
        else:
            lfh_size = 30 + name_len
            dd_size = 16
            cd_extra = 0
        offset += lfh_size + size + dd_size
        cd_size += 46 + name_len + cd_extra

    cd_offset = offset
    archive_z64 = any_z64 or (len(entries) >= _ZIP32_COUNT_LIMIT) or (cd_size > _ZIP32_LIMIT) or (cd_offset > _ZIP32_LIMIT)
    return archive_z64, per_entry_z64, cd_offset, cd_size


def compute_zip_size(entries: list[tuple[str, Path, int]]) -> int:
    """Compute exact total byte length produced by iter_zip_stored(entries)."""
    archive_z64, _per_entry_z64, cd_offset, cd_size = _plan_zip64(entries)
    total = cd_offset + cd_size
    if archive_z64:
        # ZIP64 EOCD (56) + ZIP64 EOCD locator (20) + EOCD (22)
        total += 56 + 20 + 22
    else:
        total += 22
    return total


def iter_zip_stored(
    entries: list[tuple[str, Path, int]],
    chunk_size: int = _ZIP_CHUNK_SIZE,
) -> Iterator[bytes]:
    """Stream a valid ZIP_STORED archive directly from disk with zero temp-file staging."""
    archive_z64, per_entry_z64, _planned_cd_offset, _planned_cd_size = _plan_zip64(entries)
    flags = 0x0808  # UTF-8 filename + trailing data descriptor
    cd_records: list[bytes] = []
    offset = 0

    for (name, path, size), need_z64 in zip(entries, per_entry_z64):
        name_b = name.encode("utf-8")
        version = 45 if need_z64 else 20
        local_offset = offset
        lfh_extra = struct.pack("<HHQQ", 0x0001, 16, 0, 0) if need_z64 else b""

        lfh = (
            struct.pack(
                "<IHHHHHIIIHH",
                0x04034B50,
                version,
                flags,
                0,  # ZIP_STORED
                0,
                0,
                0,  # CRC32 in descriptor
                0xFFFFFFFF if need_z64 else 0,
                0xFFFFFFFF if need_z64 else 0,
                len(name_b),
                len(lfh_extra),
            )
            + name_b
            + lfh_extra
        )
        yield lfh
        offset += len(lfh)

        crc = 0
        written = 0
        with path.open("rb") as stream:
            while True:
                buf = stream.read(chunk_size)
                if not buf:
                    break
                crc = zlib.crc32(buf, crc)
                written += len(buf)
                yield buf
        if written != size:
            raise OSError(f"成片文件大小已变化：{path.name}")
        offset += written
        crc &= 0xFFFFFFFF

        if need_z64:
            dd = struct.pack("<IIQQ", 0x08074B50, crc, size, size)
            cd_extra = struct.pack("<HHQQQ", 0x0001, 24, size, size, local_offset)
            cd_comp_size = 0xFFFFFFFF
            cd_uncomp_size = 0xFFFFFFFF
            cd_rel_offset = 0xFFFFFFFF
        else:
            dd = struct.pack("<IIII", 0x08074B50, crc, size, size)
            cd_extra = b""
            cd_comp_size = size
            cd_uncomp_size = size
            cd_rel_offset = local_offset
        yield dd
        offset += len(dd)

        cd_records.append(
            struct.pack(
                "<IHHHHHHIIIHHHHHII",
                0x02014B50,
                version,
                version,
                flags,
                0,  # ZIP_STORED
                0,
                0,
                crc,
                cd_comp_size,
                cd_uncomp_size,
                len(name_b),
                len(cd_extra),
                0,  # comment len
                0,  # disk start
                0,  # internal attrs
                0,  # external attrs
                cd_rel_offset,
            )
            + name_b
            + cd_extra
        )

    cd_offset = offset
    cd_size = 0
    for rec in cd_records:
        yield rec
        cd_size += len(rec)

    count = len(entries)
    if archive_z64:
        z64_eocd_offset = cd_offset + cd_size
        yield struct.pack(
            "<IQHHIIQQQQ",
            0x06064B50,
            44,
            45,
            45,
            0,
            0,
            count,
            count,
            cd_size,
            cd_offset,
        )
        yield struct.pack("<IIQI", 0x07064B50, 0, z64_eocd_offset, 1)
        yield struct.pack(
            "<IHHHHIIH",
            0x06054B50,
            0,
            0,
            min(count, _ZIP32_COUNT_LIMIT),
            min(count, _ZIP32_COUNT_LIMIT),
            min(cd_size, _ZIP32_LIMIT),
            min(cd_offset, _ZIP32_LIMIT),
            0,
        )
    else:
        yield struct.pack(
            "<IHHHHIIH",
            0x06054B50,
            0,
            0,
            count,
            count,
            cd_size,
            cd_offset,
            0,
        )
