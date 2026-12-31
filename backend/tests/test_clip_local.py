from contextlib import ExitStack
from ipaddress import IPv4Interface

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

import clip_local


@pytest.mark.parametrize("config", [None, "0.0.0.0/0", "invalid"])
def test_default_or_invalid_lan_config_only_binds_loopback(tmp_path, monkeypatch, config):
    monkeypatch.setattr(clip_local, "STATE", tmp_path)
    monkeypatch.setattr(clip_local, "PORT", 0)
    if config:
        (tmp_path / "lan.txt").write_text(config)
    with ExitStack() as stack:
        sockets, lan = clip_local.open_listeners(stack)
        assert lan is None
        assert [sock.getsockname()[0] for sock in sockets] == ["127.0.0.1"]


@pytest.mark.parametrize(("peer", "host", "expected"), [
    ("127.0.0.1", "127.0.0.1", 200),
    ("127.0.0.1", "localhost", 200),
    ("192.168.47.20", "192.168.47.248", 200),
    ("192.168.46.20", "192.168.47.248", 403),
    ("192.168.48.20", "localhost", 403),
    ("192.168.47.20", "other.example", 400),
])
def test_lan_checks_peer_and_host(peer, host, expected):
    app = FastAPI()
    clip_local.install_access_controls(app, IPv4Interface("192.168.47.248/24"))

    @app.get("/")
    def home():
        return "ok"

    with TestClient(app, client=(peer, 50000)) as client:
        response = client.get(f"http://{host}:15174/", headers={"X-Forwarded-For": "192.168.47.20"})
        assert response.status_code == expected


def test_public_host_requires_explicit_dns_name(tmp_path, monkeypatch):
    monkeypatch.setattr(clip_local, "STATE", tmp_path)
    assert clip_local.public_hostname() is None
    config = tmp_path / "public-host.txt"
    for invalid in ("*", "*.example.org", "https://lab.example.org", "127.0.0.1", "a.org,b.org"):
        config.write_text(invalid)
        with pytest.raises(ValueError):
            clip_local.public_hostname()
    config.write_text("Lab.example.org\n")
    assert clip_local.public_hostname() == "lab.example.org"


def test_tunnel_accepts_only_local_client_and_hides_internal_routes():
    from fastapi import Request

    app = FastAPI()
    clip_local.install_access_controls(app, IPv4Interface("192.168.47.248/24"), "lab.example.org")

    @app.get("/{path:path}")
    def home(request: Request):
        return request.url.scheme

    with TestClient(app, client=("127.0.0.1", 50000)) as client:
        assert client.get("http://lab.example.org/login").json() == "https"
        assert client.get("http://other.example.org/login").status_code == 400
        for path in ("/__clip_lab", "/docs", "/openapi.json", "/redoc", "/api/v1/health"):
            assert client.get("http://lab.example.org" + path).status_code == 404
            assert client.get("http://127.0.0.1" + path).status_code == 200
    with TestClient(app, client=("192.168.47.12", 50000)) as client:
        assert client.get("http://lab.example.org/").status_code == 403


def test_file_sqlite_uses_nullpool_without_breaking_memory_sqlite(tmp_path):
    from sqlalchemy.pool import NullPool

    from app.database import create_db_engine

    file_engine = create_db_engine(f"sqlite:///{(tmp_path / 'pool.db').as_posix()}")
    mem_engine = create_db_engine("sqlite:///:memory:")
    try:
        assert isinstance(file_engine.pool, NullPool)
        assert not isinstance(mem_engine.pool, NullPool)
    finally:
        file_engine.dispose()
        mem_engine.dispose()
