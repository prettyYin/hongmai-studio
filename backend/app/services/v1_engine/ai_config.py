"""AI 多模态引擎配置读取与安全脱敏存储。

读取优先级：
1. 数据库 `system_configs` 表中的 `clip_v1_ai_config`（通过系统设置页保存）
2. 环境变量 (`CLIP_AI_PROVIDER`, `ARK_API_KEY`, `ARK_ENDPOINT_ID`, `ARK_BASE_URL`, `GEMINI_API_KEY`, `OPENAI_API_KEY`, `OPENAI_BASE_URL`, `OPENAI_MODEL`)
3. 仓库根目录 `ark_api_key.txt` + `endpoint.txt`（默认接入火山引擎方舟）

绝不在任何返回值/日志中输出明文 API Key。
"""
from __future__ import annotations

import json
import os
from dataclasses import dataclass
from typing import Literal

from app.config import BACKEND_DIR, REPO_ROOT, _read_env_kv

ProviderName = Literal["ark", "gemini", "openai_compat"]
CONFIG_KEY = "clip_v1_ai_config"
DEFAULT_ARK_BASE_URL = "https://ark.cn-beijing.volces.com/api/v3"
DEFAULT_ARK_VISION_MODEL = "doubao-seed-2-1-pro-260915"
DEFAULT_GEMINI_MODEL = "gemini-2.5-flash"
DEFAULT_MEDIAKIT_ENDPOINT = "https://mediakit.cn-beijing.volces.com"


def _get_env(name: str, default: str = "") -> str:
    direct = os.getenv(name, "").strip()
    if direct:
        return direct
    for env_path in (REPO_ROOT / ".env", BACKEND_DIR / ".env"):
        if env_path.is_file():
            val = _read_env_kv(env_path).get(name, "").strip()
            if val:
                return val
    return default


@dataclass(frozen=True)
class MediaKitConfig:
    endpoint: str
    api_key: str
    source: str = "file"  # db | env | file

    def public_view(self) -> dict:
        return {
            "mediakit_endpoint": self.endpoint,
            "mediakit_configured": bool(self.api_key),
            "mediakit_key_masked": mask_secret(self.api_key),
            "mediakit_source": self.source,
        }


def get_mediakit_config() -> MediaKitConfig:
    """Load Volcengine AI MediaKit credentials (never log or return raw key)."""
    db_cfg = _load_db_override() or {}
    db_key = _decrypt_key_if_needed(str(db_cfg.get("mediakit_api_key") or "").strip())
    db_ep = str(db_cfg.get("mediakit_endpoint") or "").strip()
    if db_key:
        return MediaKitConfig(
            endpoint=(db_ep or _get_env("MEDIAKIT_ENDPOINT", DEFAULT_MEDIAKIT_ENDPOINT)).rstrip("/"),
            api_key=db_key,
            source="db",
        )
    env_key = _get_env("MEDIAKIT_API_KEY")
    if env_key:
        return MediaKitConfig(
            endpoint=(db_ep or _get_env("MEDIAKIT_ENDPOINT", DEFAULT_MEDIAKIT_ENDPOINT)).rstrip("/"),
            api_key=env_key,
            source="env",
        )
    file_key = _read_root_file("ai_mediakit.txt")
    return MediaKitConfig(
        endpoint=(db_ep or _get_env("MEDIAKIT_ENDPOINT", DEFAULT_MEDIAKIT_ENDPOINT)).rstrip("/"),
        api_key=file_key,
        source="file",
    )


def mask_secret(value: str | None) -> str:
    if not value:
        return ""
    s = value.strip()
    if len(s) <= 8:
        return "*" * len(s)
    return f"{'*' * max(4, min(12, len(s) - 4))}{s[-4:]}"


def _read_root_file(filename: str) -> str:
    path = REPO_ROOT / filename
    if not path.is_file():
        return ""
    raw = path.read_text(encoding="utf-8-sig").strip()
    if not raw:
        return ""
    # Support shell export format like: export ARK_API_KEY="xxx"
    for line in raw.splitlines():
        s = line.strip()
        if not s or s.startswith("#"):
            continue
        if "=" in s:
            left, right = s.split("=", 1)
            if left.strip().startswith("export ") or left.strip().isupper():
                s = right.strip()
        return s.strip().strip('"').strip("'").strip()
    return ""


@dataclass(frozen=True)
class AIConfig:
    provider: ProviderName
    base_url: str
    model: str
    api_key: str
    timeout_seconds: int = 180
    source: str = "file"  # db | env | file

    def public_view(self) -> dict:
        mk = get_mediakit_config().public_view()
        return {
            "provider": self.provider,
            "base_url": self.base_url,
            "model": self.model,
            "api_key_configured": bool(self.api_key),
            "api_key_masked": mask_secret(self.api_key),
            "timeout_seconds": self.timeout_seconds,
            "source": self.source,
            **mk,
        }


def _load_db_override() -> dict | None:
    try:
        from app.database import SessionLocal
        from app.models.system import SystemConfig

        with SessionLocal() as db:
            row = db.query(SystemConfig).filter(SystemConfig.key == CONFIG_KEY).first()
            if row and row.value is not None:
                data = row.value
                if isinstance(data, str):
                    data = json.loads(data)
                if isinstance(data, dict):
                    return data
    except Exception:
        return None
    return None


def _decrypt_key_if_needed(raw: str) -> str:
    if not raw:
        return ""
    if raw.startswith("enc:"):
        try:
            from app.core.crypto import decrypt_str

            return decrypt_str(raw[4:])
        except Exception:
            return ""
    return raw


def get_ai_config() -> AIConfig:
    db_cfg = _load_db_override()
    ark_file_key = _read_root_file("ark_api_key.txt")
    ark_file_ep = _read_root_file("endpoint.txt")

    if db_cfg and db_cfg.get("provider") in ("ark", "gemini", "openai_compat"):
        provider: ProviderName = db_cfg["provider"]
        raw_key = _decrypt_key_if_needed(str(db_cfg.get("api_key", "")).strip())
        # Fall back to env/file key if user kept existing secret blank on save
        if not raw_key:
            if provider == "ark":
                raw_key = _get_env("ARK_API_KEY") or ark_file_key
            elif provider == "gemini":
                raw_key = _get_env("GEMINI_API_KEY")
            else:
                raw_key = _get_env("OPENAI_API_KEY") or ark_file_key
        base_url = str(db_cfg.get("base_url") or "").strip()
        model = str(db_cfg.get("model") or "").strip()
        if provider == "ark":
            base_url = base_url or _get_env("ARK_BASE_URL", DEFAULT_ARK_BASE_URL)
            model = model or _get_env("ARK_ENDPOINT_ID") or ark_file_ep
        elif provider == "gemini":
            base_url = base_url or "https://generativelanguage.googleapis.com/v1beta"
            model = model or DEFAULT_GEMINI_MODEL
        timeout_val = int(db_cfg.get("timeout_seconds") or 180)
        return AIConfig(
            provider=provider,
            base_url=base_url.rstrip("/"),
            model=model,
            api_key=raw_key,
            timeout_seconds=max(30, min(600, timeout_val)),
            source="db",
        )

    env_provider = _get_env("CLIP_AI_PROVIDER").lower()
    if env_provider == "gemini" and _get_env("GEMINI_API_KEY"):
        return AIConfig(
            provider="gemini",
            base_url="https://generativelanguage.googleapis.com/v1beta",
            model=_get_env("GEMINI_MODEL", DEFAULT_GEMINI_MODEL),
            api_key=_get_env("GEMINI_API_KEY"),
            timeout_seconds=int(_get_env("CLIP_AI_TIMEOUT", "180")),
            source="env",
        )
    if env_provider == "openai_compat" and _get_env("OPENAI_BASE_URL"):
        return AIConfig(
            provider="openai_compat",
            base_url=_get_env("OPENAI_BASE_URL").rstrip("/"),
            model=_get_env("OPENAI_MODEL"),
            api_key=_get_env("OPENAI_API_KEY"),
            timeout_seconds=int(_get_env("CLIP_AI_TIMEOUT", "180")),
            source="env",
        )

    ark_key = _get_env("ARK_API_KEY") or ark_file_key
    # Note: endpoint.txt may point to a non-VLM endpoint (e.g. doubao-seedance video generation).
    # Allow explicit env override ARK_VISION_MODEL / ARK_MODEL; otherwise default to flagship VLM.
    ark_model = (
        _get_env("ARK_VISION_MODEL")
        or _get_env("ARK_MODEL")
        or _get_env("ARK_ENDPOINT_ID")
        or DEFAULT_ARK_VISION_MODEL
    )
    ark_base = _get_env("ARK_BASE_URL", DEFAULT_ARK_BASE_URL).rstrip("/")
    source = "env" if (_get_env("ARK_API_KEY") or _get_env("ARK_VISION_MODEL") or _get_env("ARK_MODEL")) else "file"
    return AIConfig(
        provider="ark",
        base_url=ark_base,
        model=ark_model,
        api_key=ark_key,
        timeout_seconds=int(_get_env("CLIP_AI_TIMEOUT", "240")),
        source=source,
    )


def save_ai_config(
    db,
    *,
    provider: ProviderName,
    base_url: str,
    model: str,
    api_key: str | None = None,
    timeout_seconds: int = 180,
    mediakit_endpoint: str | None = None,
    mediakit_api_key: str | None = None,
) -> dict:
    from app.core.crypto import encrypt_str
    from app.models.system import SystemConfig

    row = db.query(SystemConfig).filter(SystemConfig.key == CONFIG_KEY).first()
    existing_data: dict = {}
    if row and row.value is not None:
        try:
            raw_existing = row.value
            if isinstance(raw_existing, str):
                raw_existing = json.loads(raw_existing)
            if isinstance(raw_existing, dict):
                existing_data = raw_existing
        except Exception:
            existing_data = {}

    if api_key is not None and api_key.strip() and not api_key.strip().startswith("****"):
        stored_key = f"enc:{encrypt_str(api_key.strip())}"
    else:
        # Preserve previous encrypted key only if staying on the same provider
        stored_key = existing_data.get("api_key", "") if existing_data.get("provider") == provider else ""

    if mediakit_api_key is not None and mediakit_api_key.strip() and not mediakit_api_key.strip().startswith("****"):
        stored_mk_key = f"enc:{encrypt_str(mediakit_api_key.strip())}"
    else:
        stored_mk_key = str(existing_data.get("mediakit_api_key") or "").strip()

    if mediakit_endpoint is not None and mediakit_endpoint.strip():
        stored_mk_ep = mediakit_endpoint.strip().rstrip("/")
    else:
        stored_mk_ep = str(existing_data.get("mediakit_endpoint") or "").strip()

    payload: dict = {
        "provider": provider,
        "base_url": base_url.strip().rstrip("/"),
        "model": model.strip(),
        "api_key": stored_key,
        "timeout_seconds": max(30, min(600, int(timeout_seconds))),
    }
    if stored_mk_ep:
        payload["mediakit_endpoint"] = stored_mk_ep
    if stored_mk_key:
        payload["mediakit_api_key"] = stored_mk_key

    if row:
        row.value = payload
    else:
        db.add(SystemConfig(key=CONFIG_KEY, value=payload, description="红脉工坊 v1.0 多模态拆片引擎配置"))
    db.commit()
    return get_ai_config().public_view()
