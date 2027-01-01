"""Isolated Windows developer entry point. Run via start_clip_lab.bat."""
from __future__ import annotations

import json
import os
import re
import secrets
import socket
import subprocess
import sys
import threading
import time
from contextlib import ExitStack
from ipaddress import IPv4Interface, ip_address
from pathlib import Path

ROOT = Path(__file__).resolve().parent
STATE = ROOT / "data" / "clip-lab"
DIST = ROOT.parent / "frontend" / "dist"
MEDIA = Path(os.environ.get("CLIP_MEDIA_ROOT") or r"E:\HongMaiData-Antigravity").resolve()
PORT = 15174
STOP = STATE / "stop-request"


def open_listeners(stack: ExitStack) -> tuple[list[socket.socket], IPv4Interface | None]:
    sockets = [stack.enter_context(socket.create_server(("127.0.0.1", PORT)))]
    config = STATE / "lan.txt"
    if not config.exists():
        return sockets, None
    try:
        lan = IPv4Interface(config.read_text(encoding="utf-8-sig").strip())
        if not lan.network.is_private or lan.ip.is_unspecified or lan.ip.is_loopback:
            raise ValueError("Expected a private LAN address and prefix.")
        sockets.append(stack.enter_context(socket.create_server((str(lan.ip), PORT))))
    except (OSError, ValueError) as exc:
        # A changed DHCP address must not prevent local startup.
        print(f"LAN disabled, check {config}: {exc}", file=sys.stderr)
        return sockets, None
    return sockets, lan


def public_hostname() -> str | None:
    config = STATE / "public-host.txt"
    if not config.exists():
        return None
    host = config.read_text(encoding="utf-8-sig").strip().lower()
    label = r"[a-z0-9](?:[a-z0-9-]{0,61}[a-z0-9])?"
    if len(host) > 253 or not re.fullmatch(rf"(?:{label}\.)+[a-z]{{2,63}}", host):
        raise ValueError(f"Expected one exact DNS hostname in {config}")
    return host


def install_access_controls(app, lan: IPv4Interface | None, public_host: str | None = None) -> None:
    from starlette.middleware.trustedhost import TrustedHostMiddleware
    from starlette.responses import PlainTextResponse

    hosts = ["127.0.0.1", "localhost"]
    if lan:
        hosts.append(str(lan.ip))
    if public_host:
        hosts.append(public_host)

    if lan or public_host:
        @app.middleware("http")
        async def restrict_clients(request, call_next):
            peer = request.client
            if not peer or (peer.host != "127.0.0.1" and (not lan or ip_address(peer.host) not in lan.network)):
                return PlainTextResponse("Forbidden", status_code=403)
            if public_host and request.url.hostname == public_host:
                # Auto TLS terminates HTTPS in the local FRP client.
                if peer.host != "127.0.0.1":
                    return PlainTextResponse("Forbidden", status_code=403)
                if request.url.path.rstrip("/") in {
                    "/__clip_lab", "/api/v1/health", "/docs", "/docs/oauth2-redirect", "/redoc", "/openapi.json",
                }:
                    return PlainTextResponse("Not found", status_code=404)
                request.scope["scheme"] = "https"
            return await call_next(request)

    app.add_middleware(TrustedHostMiddleware, allowed_hosts=hosts)


def _resolve_mysql_url() -> str:
    """Resolve the local MySQL 8 URL from env or ignored backend/data/clip-lab/mysql.txt."""
    url = os.environ.get("DATABASE_URL", "").strip()
    if not url:
        config_file = STATE / "mysql.txt"
        if config_file.is_file():
            for raw in config_file.read_text(encoding="utf-8-sig").splitlines():
                line = raw.strip()
                if line and not line.startswith("#"):
                    url = line
                    break
    if not url or not url.startswith(("mysql+pymysql://", "mysql://")):
        raise RuntimeError(
            "本地 15174 已切换为统一使用 MySQL 8（不再使用 SQLite）。"
            f"请先在本机 MySQL 8 创建独立开发库（如 hongmai_studio_dev），并将 "
            "mysql+pymysql://<user>:<pass>@127.0.0.1:3306/hongmai_studio_dev?charset=utf8mb4 "
            f"写入 {STATE / 'mysql.txt'}（或设置环境变量 DATABASE_URL）。"
        )
    return url


def configure() -> None:
    from cryptography.fernet import Fernet

    STATE.mkdir(parents=True, exist_ok=True)
    MEDIA.mkdir(parents=True, exist_ok=True)
    mysql_url = _resolve_mysql_url()
    settings = STATE / "secrets.json"
    if not settings.exists():
        with settings.open("x", encoding="utf-8") as file:
            json.dump({
                "fernet": Fernet.generate_key().decode("ascii"),
                "jwt": secrets.token_urlsafe(48),
                "password": secrets.token_urlsafe(16),
            }, file)
    keys = json.loads(settings.read_text(encoding="utf-8"))
    login = STATE / "login.txt"
    if not login.exists():
        login.write_text("Username: admin\nInitial password: " + keys["password"] + "\n", encoding="utf-8")
    os.environ.update(
        APP_ENV="development", DEBUG="false", CLIP_LAB_DEV="true",
        CLIP_RECOMMENDATIONS=os.environ.get("CLIP_RECOMMENDATIONS", "true"),
        CLIP_FRAMEWORKS=os.environ.get("CLIP_FRAMEWORKS", "true"),
        CLIP_FRAMEWORK_SUGGESTIONS=os.environ.get("CLIP_FRAMEWORK_SUGGESTIONS", "true"),
        CLIP_SCRIPTS=os.environ.get("CLIP_SCRIPTS", "true"),
        CLIP_CLEAN=os.environ.get("CLIP_CLEAN", "true"),
        DATABASE_URL=mysql_url,
        UPLOAD_DIR=str(STATE / "uploads"), CLIP_MEDIA_ROOT=str(MEDIA),
        FERNET_KEY=keys["fernet"], JWT_SECRET_KEY=keys["jwt"],
        INITIAL_ADMIN_USERNAME="admin", INITIAL_ADMIN_PASSWORD=keys["password"],
        SCHEDULER_ENABLED="false", FEISHU_PUSH_ENABLED="false",
        CORS_ORIGINS=f"http://127.0.0.1:{PORT}",
    )


def prepare() -> None:
    from alembic import command
    from alembic.config import Config

    command.upgrade(Config(str(ROOT / "alembic.ini")), "head")
    from app.database import engine
    from app.main import _ensure_clip_persona_voice_column, _ensure_multi_platform_schema
    from app.models import Base
    from app.seed import run_seed

    Base.metadata.create_all(bind=engine)
    _ensure_clip_persona_voice_column(engine)
    _ensure_multi_platform_schema(engine)
    run_seed()


def web_server(lan: IPv4Interface | None, public_host: str | None, worker_alive):
    import uvicorn
    from fastapi import HTTPException
    from fastapi.responses import FileResponse
    from fastapi.staticfiles import StaticFiles
    from starlette.middleware.gzip import GZipMiddleware

    from app.main import app

    if "/api/v1/clip-lab/sources" not in app.openapi()["paths"]:
        raise RuntimeError("Clip lab routes were not registered.")
    install_access_controls(app, lan, public_host)
    # Starlette skips 206 responses and already-compressed media. Plans and frame
    # indexes benefit from compression just as much as the JS bundle.
    app.add_middleware(GZipMiddleware, minimum_size=1024, compresslevel=5)
    app.mount("/assets", StaticFiles(directory=DIST / "assets"), name="assets")

    @app.get("/__clip_lab", include_in_schema=False)
    def check_local() -> dict:
        return {"name": "hongmai-clip-lab", "port": PORT, "brand": "红脉工坊", "database": "mysql", "worker": worker_alive()}

    @app.get("/{path:path}", include_in_schema=False)
    def ui(path: str) -> FileResponse:
        if path.startswith("api/"):
            raise HTTPException(404)
        return FileResponse(DIST / "index.html", headers={"Cache-Control": "no-store"})

    # Check the actual TCP peer, never an address supplied in forwarding headers.
    return uvicorn.Server(uvicorn.Config(
        app, port=PORT, proxy_headers=False, timeout_graceful_shutdown=5,
        # Media request URLs can include access tokens.
        access_log=not public_host,
    ))


def serve(sockets: list[socket.socket], lan: IPv4Interface | None, public_host: str | None) -> None:
    STOP.unlink(missing_ok=True)
    worker_lock = threading.Lock()
    with (STATE / "worker.log").open("ab") as output:
        def spawn_worker() -> subprocess.Popen:
            return subprocess.Popen(
                [sys.executable, "-u", "-m", "app.clip_worker", "--local"], cwd=ROOT,
                stdin=subprocess.PIPE, stdout=output, stderr=output,
                creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
            )

        worker_ref = [spawn_worker()]

        def is_worker_alive() -> bool:
            with worker_lock:
                return worker_ref[0].poll() is None

        server = web_server(lan, public_host, is_worker_alive)

        def monitor() -> None:
            while not server.should_exit:
                if STOP.exists():
                    server.should_exit = True
                    break
                with worker_lock:
                    rc = worker_ref[0].poll()
                if rc is not None:
                    print(f"[clip_local] clip_worker exited (code={rc}), restarting in 3s", file=sys.stderr, flush=True)
                    for _ in range(6):
                        if server.should_exit or STOP.exists():
                            break
                        time.sleep(0.5)
                    if server.should_exit or STOP.exists():
                        server.should_exit = True
                        break
                    with worker_lock:
                        worker_ref[0] = spawn_worker()
                    continue
                time.sleep(0.5)

        threading.Thread(target=monitor, daemon=True).start()
        try:
            server.run(sockets=sockets)
        finally:
            # Let the worker finish its active local job before releasing the lock.
            with worker_lock:
                w = worker_ref[0]
            try:
                if w.stdin is not None:
                    w.stdin.close()
            except (OSError, ValueError):
                pass
            w.wait()
            STOP.unlink(missing_ok=True)


if __name__ == "__main__":
    os.chdir(ROOT)
    configure()
    # Keep exclusive ownership until both the listener and its worker have exited.
    with (STATE / "instance.lock").open("a+b") as lock:
        if os.name == "nt":
            import msvcrt

            lock.seek(0)
            try:
                msvcrt.locking(lock.fileno(), msvcrt.LK_NBLCK, 1)
            except OSError:
                raise SystemExit("Clip lab is already running or finishing a previous task.") from None
        with ExitStack() as stack:
            sockets, lan = open_listeners(stack)
            if lan:
                os.environ["CORS_ORIGINS"] += f",http://{lan.ip}:{PORT}"
            public_host = public_hostname()
            if public_host:
                os.environ["CORS_ORIGINS"] += f",https://{public_host}"
            prepare()
            serve(sockets, lan, public_host)
