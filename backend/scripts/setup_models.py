#!/usr/bin/env python3
"""Download, verify, or offline-import Clip Lab local ONNX/TFLite models.

Uses Python 3.12 stdlib only so it can run immediately after `uv sync` or standalone.

Examples:
  python scripts/setup_models.py --profile core --mirror
  python scripts/setup_models.py --profile all --mirror
  python scripts/setup_models.py --from-dir /path/to/existing/models --dir data/clip-lab/models
  python scripts/setup_models.py --check --dir data/clip-lab/models
"""
from __future__ import annotations

import argparse
import hashlib
import json
import os
import shutil
import sys
import tarfile
import urllib.error
import urllib.request
from pathlib import Path
from typing import Any

BACKEND_ROOT = Path(__file__).resolve().parents[1]
DEFAULT_MANIFEST = BACKEND_ROOT / "models.manifest.json"
USER_AGENT = "HongMaiStudio-ModelSetup/1.0"


def sha256_file(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as fh:
        for chunk in iter(lambda: fh.read(1024 * 1024), b""):
            digest.update(chunk)
    return digest.hexdigest()


def load_manifest(path: Path) -> dict[str, Any]:
    with path.open("r", encoding="utf-8") as fh:
        return json.load(fh)


def resolve_target_dir(explicit: str | None, manifest: dict[str, Any]) -> Path:
    if explicit:
        return Path(explicit).resolve()
    env_dir = os.getenv("CLIP_VOICE_MODELS", "").strip() or os.getenv("CLIP_FACE_MODELS", "").strip()
    if env_dir:
        return Path(env_dir).resolve()
    return (BACKEND_ROOT / str(manifest.get("default_dir", "data/clip-lab/models"))).resolve()


def select_models(manifest: dict[str, Any], profile: str) -> list[dict[str, Any]]:
    models = list(manifest.get("models") or [])
    if profile == "core":
        return [m for m in models if m.get("profile") == "core"]
    return models


def is_entry_valid(entry: dict[str, Any], target_dir: Path, *, verify_hash: bool = True) -> tuple[bool, str]:
    kind = entry.get("kind", "file")
    if kind == "file":
        dest = target_dir / entry["path"]
        if not dest.is_file():
            return False, "missing"
        expected_size = entry.get("size_bytes")
        if expected_size and dest.stat().st_size != expected_size:
            return False, f"size mismatch ({dest.stat().st_size} != {expected_size})"
        if verify_hash and entry.get("sha256"):
            actual = sha256_file(dest)
            if actual != entry["sha256"]:
                return False, f"sha256 mismatch ({actual[:12]}...)"
        return True, "ok"

    if kind == "archive_dir":
        folder = target_dir / entry["path"]
        if not folder.is_dir():
            return False, "missing dir"
        for rel in entry.get("required_files") or []:
            if not (target_dir / rel).is_file():
                return False, f"missing {rel}"
        return True, "ok"

    return False, f"unknown kind: {kind}"


def _safe_extract_tar(archive_path: Path, dest_dir: Path) -> None:
    dest_resolved = dest_dir.resolve()
    with tarfile.open(archive_path, "r:*") as tf:
        for member in tf.getmembers():
            member_path = (dest_resolved / member.name).resolve()
            if not str(member_path).startswith(str(dest_resolved)):
                raise RuntimeError(f"Refusing unsafe archive member path: {member.name}")
        tf.extractall(dest_resolved)


def _download_with_progress(url: str, dest: Path, expected_size: int | None = None) -> None:
    tmp = dest.with_suffix(dest.suffix + ".tmp")
    tmp.parent.mkdir(parents=True, exist_ok=True)
    req = urllib.request.Request(url, headers={"User-Agent": USER_AGENT})
    downloaded = 0
    last_pct = -1
    try:
        with urllib.request.urlopen(req, timeout=120) as resp, tmp.open("wb") as out:
            total = expected_size or int(resp.headers.get("Content-Length") or 0)
            while True:
                chunk = resp.read(256 * 1024)
                if not chunk:
                    break
                out.write(chunk)
                downloaded += len(chunk)
                if total > 0:
                    pct = int(downloaded * 100 / total)
                    if pct != last_pct and (pct % 10 == 0 or pct == 100):
                        print(f"    ... {pct}% ({downloaded / 1048576:.1f}/{total / 1048576:.1f} MB)", flush=True)
                        last_pct = pct
        tmp.replace(dest)
    except Exception:
        tmp.unlink(missing_ok=True)
        raise


def _copy_from_local(entry: dict[str, Any], src_dir: Path, target_dir: Path) -> bool:
    kind = entry.get("kind", "file")
    if kind == "file":
        src = src_dir / entry["path"]
        if not src.is_file():
            return False
        dest = target_dir / entry["path"]
        dest.parent.mkdir(parents=True, exist_ok=True)
        tmp = dest.with_suffix(dest.suffix + ".tmp")
        shutil.copy2(src, tmp)
        if entry.get("sha256") and sha256_file(tmp) != entry["sha256"]:
            tmp.unlink(missing_ok=True)
            raise RuntimeError(f"Local source SHA-256 mismatch for {src}")
        tmp.replace(dest)
        return True

    if kind == "archive_dir":
        src_folder = src_dir / entry["path"]
        dest_folder = target_dir / entry["path"]
        if src_folder.is_dir():
            if dest_folder.exists():
                shutil.rmtree(dest_folder)
            shutil.copytree(src_folder, dest_folder)
            ok, _ = is_entry_valid(entry, target_dir)
            if ok:
                return True
        archive_name = entry.get("archive_name")
        if archive_name and (src_dir / archive_name).is_file():
            archive_src = src_dir / archive_name
            if entry.get("sha256") and sha256_file(archive_src) != entry["sha256"]:
                raise RuntimeError(f"Local archive SHA-256 mismatch for {archive_src}")
            _safe_extract_tar(archive_src, target_dir)
            return is_entry_valid(entry, target_dir)[0]
    return False


def _download_entry(entry: dict[str, Any], target_dir: Path, prefer_mirror: bool) -> None:
    urls = list(entry.get("urls") or [])
    mirrors = list(entry.get("mirrors") or [])
    candidates = (mirrors + urls) if prefer_mirror else (urls + mirrors)
    if not candidates:
        raise RuntimeError(f"No download URLs configured for {entry['id']}")

    kind = entry.get("kind", "file")
    dest_file = target_dir / (entry["archive_name"] if kind == "archive_dir" else entry["path"])
    expected_sha = entry.get("sha256")
    expected_size = entry.get("size_bytes")

    last_err: Exception | None = None
    for url in candidates:
        try:
            print(f"  downloading from: {url}", flush=True)
            _download_with_progress(url, dest_file, expected_size=expected_size)
            if expected_sha:
                actual = sha256_file(dest_file)
                if actual != expected_sha:
                    dest_file.unlink(missing_ok=True)
                    raise RuntimeError(f"SHA-256 mismatch: expected {expected_sha[:12]}, got {actual[:12]}")
            if kind == "archive_dir":
                print(f"  extracting {dest_file.name} -> {target_dir}", flush=True)
                _safe_extract_tar(dest_file, target_dir)
                dest_file.unlink(missing_ok=True)
            return
        except (urllib.error.URLError, TimeoutError, OSError, RuntimeError) as exc:
            last_err = exc
            print(f"  failed ({exc}), trying next source...", flush=True)
    raise RuntimeError(f"All download sources failed for {entry['id']}: {last_err}")


def _install_from_bundle(bundle_url: str, target_dir: Path) -> None:
    target_dir.mkdir(parents=True, exist_ok=True)
    archive = target_dir / "_models_bundle.tar.gz"
    print(f"Downloading bundle: {bundle_url}", flush=True)
    _download_with_progress(bundle_url, archive)
    try:
        _safe_extract_tar(archive, target_dir)
    finally:
        archive.unlink(missing_ok=True)


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Download or verify HongMai Studio Clip Lab models.")
    parser.add_argument("--manifest", default=str(DEFAULT_MANIFEST), help="Path to models.manifest.json")
    parser.add_argument("--profile", choices=("core", "all"), default="all", help="Model profile to install/check")
    parser.add_argument("--dir", dest="target_dir", default=None, help="Target model directory")
    parser.add_argument("--from-dir", default=None, help="Copy models offline from an existing local directory")
    parser.add_argument("--bundle-url", default=os.getenv("CLIP_MODELS_BUNDLE_URL", "").strip() or None, help="Optional single bundle archive URL")
    parser.add_argument("--mirror", action="store_true", help="Prefer domestic mirror URLs before upstream URLs")
    parser.add_argument("--check", action="store_true", help="Verify models only; do not download or copy")
    parser.add_argument("--list", action="store_true", help="List manifest entries and exit")
    parser.add_argument("--skip-hash", action="store_true", help="Skip SHA-256 verification during --check")
    args = parser.parse_args(argv)

    manifest = load_manifest(Path(args.manifest))
    entries = select_models(manifest, args.profile)
    target_dir = resolve_target_dir(args.target_dir, manifest)

    if args.list:
        for entry in entries:
            mb = (entry.get("size_bytes") or 0) / 1048576
            print(f"[{entry['profile']}] {entry['path']} ({mb:.1f} MB) - {entry.get('description', '')}")
        return 0

    print(f"Model directory: {target_dir}")
    print(f"Profile: {args.profile} ({len(entries)} entries)")

    if args.check:
        failed = 0
        for entry in entries:
            ok, reason = is_entry_valid(entry, target_dir, verify_hash=not args.skip_hash)
            status = "OK" if ok else f"FAIL ({reason})"
            print(f"  [{status}] {entry['path']}")
            if not ok:
                failed += 1
        return 0 if failed == 0 else 1

    target_dir.mkdir(parents=True, exist_ok=True)
    if args.bundle_url:
        _install_from_bundle(args.bundle_url, target_dir)

    src_dir = Path(args.from_dir).resolve() if args.from_dir else None
    errors: list[str] = []
    for entry in entries:
        ok, reason = is_entry_valid(entry, target_dir, verify_hash=True)
        if ok:
            print(f"[SKIP] {entry['path']} (already valid)")
            continue
        print(f"[FETCH] {entry['path']} ({reason}) - {entry.get('description', '')}")
        try:
            if src_dir and _copy_from_local(entry, src_dir, target_dir):
                print(f"  copied from {src_dir}")
                continue
            _download_entry(entry, target_dir, prefer_mirror=args.mirror)
            ok_after, reason_after = is_entry_valid(entry, target_dir, verify_hash=True)
            if not ok_after:
                raise RuntimeError(f"Post-install verification failed: {reason_after}")
            print(f"  installed OK")
        except Exception as exc:
            errors.append(f"{entry['path']}: {exc}")
            print(f"  ERROR: {exc}", file=sys.stderr)

    if errors:
        print("\nSome models failed to install:", file=sys.stderr)
        for err in errors:
            print(f"  - {err}", file=sys.stderr)
        return 1
    print("\nAll requested models are installed and verified.")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
