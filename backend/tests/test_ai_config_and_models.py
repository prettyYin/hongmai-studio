from __future__ import annotations

import json
import sys
from pathlib import Path

import pytest
from sqlalchemy import create_engine
from sqlalchemy.orm import sessionmaker

from app.models.base import Base
from app.models.system import SystemConfig
from app.services.v1_engine import ai_config, model_adapter
from app.services.v1_engine.ai_config import AIConfig

SCRIPTS_DIR = Path(__file__).resolve().parents[1] / "scripts"
if str(SCRIPTS_DIR) not in sys.path:
    sys.path.insert(0, str(SCRIPTS_DIR))

import setup_models  # noqa: E402


def test_save_and_load_ai_config_uses_system_config_key_value(monkeypatch):
    engine = create_engine("sqlite:///:memory:", future=True)
    Base.metadata.create_all(bind=engine)
    TestingSession = sessionmaker(bind=engine, autoflush=False, autocommit=False)
    monkeypatch.setattr("app.database.SessionLocal", TestingSession)
    monkeypatch.setattr("app.core.crypto.encrypt_str", lambda v: f"enc({v})")
    monkeypatch.setattr("app.core.crypto.decrypt_str", lambda v: v.removeprefix("enc(").removesuffix(")"))

    with TestingSession() as db:
        result = ai_config.save_ai_config(
            db,
            provider="ark",
            base_url="https://ark.cn-beijing.volces.com/api/v3/",
            model="doubao-seed-test",
            api_key="sk-test-123456",
            timeout_seconds=180,
        )
        assert result["provider"] == "ark"
        assert result["model"] == "doubao-seed-test"
        row = db.query(SystemConfig).filter(SystemConfig.key == ai_config.CONFIG_KEY).first()
        assert row is not None
        assert isinstance(row.value, dict)
        assert row.value["model"] == "doubao-seed-test"

    loaded = ai_config._load_db_override()
    assert loaded is not None
    assert loaded["base_url"] == "https://ark.cn-beijing.volces.com/api/v3"
    assert loaded["model"] == "doubao-seed-test"


def test_save_and_preserve_mediakit_encrypted_and_dotenv_fallback(tmp_path: Path, monkeypatch):
    engine = create_engine("sqlite:///:memory:", future=True)
    Base.metadata.create_all(bind=engine)
    TestingSession = sessionmaker(bind=engine, autoflush=False, autocommit=False)
    monkeypatch.setattr("app.database.SessionLocal", TestingSession)
    monkeypatch.setattr("app.core.crypto.encrypt_str", lambda v: f"enc({v})")
    monkeypatch.setattr("app.core.crypto.decrypt_str", lambda v: v.removeprefix("enc(").removesuffix(")"))

    with TestingSession() as db:
        ai_config.save_ai_config(
            db,
            provider="ark",
            base_url="https://ark.cn-beijing.volces.com/api/v3",
            model="doubao-seed-v1",
            api_key="ark-secret-key",
            mediakit_endpoint="https://mediakit.cn-beijing.volces.com/",
            mediakit_api_key="mk-secret-key",
        )
        # Updating only Ark fields must preserve encrypted MediaKit key & endpoint
        ai_config.save_ai_config(
            db,
            provider="ark",
            base_url="https://ark.cn-beijing.volces.com/api/v3",
            model="doubao-seed-v2",
            api_key="****MASKED",
        )
        row = db.query(SystemConfig).filter(SystemConfig.key == ai_config.CONFIG_KEY).first()
        assert row is not None
        assert row.value["api_key"] == "enc:enc(ark-secret-key)"
        assert row.value["mediakit_api_key"] == "enc:enc(mk-secret-key)"
        assert row.value["mediakit_endpoint"] == "https://mediakit.cn-beijing.volces.com"

    mk_cfg = ai_config.get_mediakit_config()
    assert mk_cfg.source == "db"
    assert mk_cfg.api_key == "mk-secret-key"

    # Test _get_env reads .env file when variable is absent from os.environ
    fake_repo = tmp_path / "repo"
    fake_backend = fake_repo / "backend"
    fake_backend.mkdir(parents=True)
    (fake_repo / ".env").write_text("ARK_API_KEY=from-dotenv-ark\nMEDIAKIT_API_KEY=from-dotenv-mk\n", encoding="utf-8")
    monkeypatch.delenv("ARK_API_KEY", raising=False)
    monkeypatch.delenv("MEDIAKIT_API_KEY", raising=False)
    monkeypatch.setattr(ai_config, "REPO_ROOT", fake_repo)
    monkeypatch.setattr(ai_config, "BACKEND_DIR", fake_backend)
    assert ai_config._get_env("ARK_API_KEY") == "from-dotenv-ark"
    assert ai_config._get_env("MEDIAKIT_API_KEY") == "from-dotenv-mk"


def test_openai_compatible_adapter_fails_fast_when_cloud_key_missing():
    cfg = AIConfig(
        provider="ark",
        base_url="https://ark.cn-beijing.volces.com/api/v3",
        model="doubao-seed-2-1-pro-260915",
        api_key="",
        timeout_seconds=60,
        source="env",
    )
    adapter = model_adapter.VolcengineArkAdapter(cfg)
    with pytest.raises(model_adapter.ModelAdapterError, match="未配置多模态模型 API Key"):
        adapter.complete_json(system_prompt="sys", user_text="hi")


def test_setup_models_manifest_and_offline_copy(tmp_path: Path):
    manifest_path = Path(__file__).resolve().parents[1] / "models.manifest.json"
    manifest = setup_models.load_manifest(manifest_path)
    assert manifest["version"] == 1
    core = setup_models.select_models(manifest, "core")
    all_entries = setup_models.select_models(manifest, "all")
    assert len(core) >= 6
    assert len(all_entries) >= len(core)

    # Create a tiny synthetic manifest entry and test --from-dir + SHA-256 verification
    src_dir = tmp_path / "src"
    dst_dir = tmp_path / "dst"
    src_dir.mkdir()
    sample = src_dir / "tiny.onnx"
    sample.write_bytes(b"fake-model-bytes")
    digest = setup_models.sha256_file(sample)

    custom_manifest = tmp_path / "manifest.json"
    custom_manifest.write_text(
        json.dumps(
            {
                "version": 1,
                "models": [
                    {
                        "id": "tiny",
                        "profile": "core",
                        "kind": "file",
                        "path": "tiny.onnx",
                        "size_bytes": len(b"fake-model-bytes"),
                        "sha256": digest,
                        "urls": [],
                        "mirrors": [],
                    }
                ],
            }
        ),
        encoding="utf-8",
    )
    rc = setup_models.main(
        ["--manifest", str(custom_manifest), "--from-dir", str(src_dir), "--dir", str(dst_dir)]
    )
    assert rc == 0
    assert (dst_dir / "tiny.onnx").read_bytes() == b"fake-model-bytes"
    assert setup_models.main(["--manifest", str(custom_manifest), "--check", "--dir", str(dst_dir)]) == 0
