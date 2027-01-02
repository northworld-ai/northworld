# SPDX-License-Identifier: AGPL-3.0-only
"""`wuji serve`'s two listeners in one process: the gateway everywhere it is told, the token
admin API on its own address alone, one token list between them."""
import asyncio
import os
import signal
import socket

import httpx
import pytest

from wuji import config as config_mod
from wuji.__main__ import _listeners, _serve_all, _servers
from wuji.admin import create_admin_app
from wuji.proxy import create_app
from wuji.tokens import TokenStore

ADMIN = "a" * 40
# Another loopback address, standing in for wuji's address on the control network.
ADMIN_HOST = "127.0.0.2"


def _can_bind(host):
    with socket.socket() as s:
        try:
            s.bind((host, 0))
        except OSError:
            return False
    return True


needs_second_loopback = pytest.mark.skipif(not _can_bind(ADMIN_HOST), reason=f"cannot bind {ADMIN_HOST}")


def _port(server):
    return server.servers[0].sockets[0].getsockname()[1]


async def _started(servers, task):
    for _ in range(500):
        if all(s.started for s in servers):
            return
        assert not task.done(), task
        await asyncio.sleep(0.01)
    raise AssertionError("wuji did not start")


@pytest.fixture
def apps():
    store = TokenStore(None)
    upstream = httpx.AsyncClient(base_url="http://mlflow.invalid")
    return create_app(upstream, None, tokens=store), create_admin_app(store, ADMIN)


@needs_second_loopback
async def test_two_listeners_one_token_list(apps):
    servers = _servers(*apps, ("127.0.0.1", 0, ADMIN_HOST, 0))
    task = asyncio.ensure_future(_serve_all(servers, signals=False))
    await _started(servers, task)
    gw, adm = f"http://127.0.0.1:{_port(servers[0])}", f"http://{ADMIN_HOST}:{_port(servers[1])}"
    admin = {"authorization": f"Bearer {ADMIN}"}
    try:
        async with httpx.AsyncClient(timeout=5) as c:
            # The gateway has no token API, even with the admin token.
            r = await c.post(f"{gw}/tokens", json={"name": "x"}, headers=admin)
            assert (r.status_code, r.json()) == (404, {"error": "not found"})
            # The admin API is on its own address only: not on the gateway's address, at its port.
            with pytest.raises(httpx.ConnectError):
                await c.get(f"http://127.0.0.1:{_port(servers[1])}/tokens", headers=admin)
            # A token issued there works on the gateway at once, and is gone from it once revoked.
            t = (await c.post(f"{adm}/tokens", json={"name": "bernard-north"}, headers=admin)).json()
            models = f"{gw}/gateway/openai/v1/models"
            assert (await c.get(models, headers={"x-wuji-token": t["token"]})).status_code == 200
            assert (await c.get(f"{adm}/tokens", headers=admin)).json()["tokens"] == [
                {"id": t["id"], "name": "bernard-north", "created_at": t["created_at"]}
            ]
            assert (await c.delete(f"{adm}/tokens/{t['id']}", headers=admin)).status_code == 200
            assert (await c.get(models, headers={"x-wuji-token": t["token"]})).status_code == 401
            assert (await c.get(f"{adm}/health")).json() == {"status": "ok"}
        # One server stopping stops the other.
        servers[1].should_exit = True
        await asyncio.wait_for(task, 10)
        assert all(s.should_exit for s in servers)
    finally:
        for s in servers:
            s.should_exit = True
        await asyncio.wait_for(task, 10)


async def test_one_sigterm_stops_both(apps):
    servers = _servers(*apps, ("127.0.0.1", 0, "127.0.0.1", 0))
    task = asyncio.ensure_future(_serve_all(servers))
    await _started(servers, task)
    os.kill(os.getpid(), signal.SIGTERM)
    await asyncio.wait_for(task, 10)
    assert all(s.should_exit for s in servers)
    assert signal.getsignal(signal.SIGTERM) is signal.SIG_DFL  # wuji's handler is gone again


def test_listeners(monkeypatch):
    for k in ("WUJI_HOST", "WUJI_PORT", "WUJI_ADMIN_HOST", "WUJI_ADMIN_PORT"):
        monkeypatch.delenv(k, raising=False)
    # Without settings, the admin API is on this machine alone.
    assert _listeners() == ("0.0.0.0", 8080, "127.0.0.1", 8081)
    monkeypatch.setenv("WUJI_ADMIN_HOST", "wuji-admin")
    assert _listeners() == ("0.0.0.0", 8080, "wuji-admin", 8081)
    monkeypatch.setenv("WUJI_ADMIN_PORT", "8080")
    with pytest.raises(config_mod.ConfigError, match="WUJI_ADMIN_PORT must not be WUJI_PORT"):
        _listeners()
    monkeypatch.setenv("WUJI_ADMIN_PORT", "8081")
    # Never every address: the admin API must not be reachable where agents are.
    for wildcard in ("", " ", "0.0.0.0", "::", "[::]", "*"):
        monkeypatch.setenv("WUJI_ADMIN_HOST", wildcard)
        with pytest.raises(config_mod.ConfigError, match="WUJI_ADMIN_HOST must name one address"):
            _listeners()


@pytest.mark.parametrize("wildcard", ["0", "0.0", "0.0.0", "000.000.000.000", "0x0", "00", "::0", "[::0]",
                                      "0:0:0:0:0:0:0:0", "0000::", "::0.0.0.0", "::ffff:0.0.0.0", " 0 "])
def test_every_spelling_of_every_address_is_refused(monkeypatch, wildcard):
    """Not only the usual spellings: whatever resolves to the unspecified address listens everywhere."""
    monkeypatch.delenv("WUJI_PORT", raising=False)
    monkeypatch.delenv("WUJI_ADMIN_PORT", raising=False)
    monkeypatch.setenv("WUJI_ADMIN_HOST", wildcard)
    with pytest.raises(config_mod.ConfigError, match="WUJI_ADMIN_HOST must name one address"):
        _listeners()


def test_a_name_that_resolves_to_every_address_is_refused(monkeypatch):
    real = socket.getaddrinfo
    everywhere = {"everywhere.test": "0.0.0.0", "everywhere6.test": "::", "half.test": "127.0.0.1"}

    def getaddrinfo(host, *a, **kw):
        if host not in everywhere:
            return real(host, *a, **kw)
        found = [(socket.AF_INET, socket.SOCK_STREAM, 6, "", ("127.0.0.2", 0))]  # one good address …
        ip = everywhere[host]
        return found + [(socket.AF_INET6 if ":" in ip else socket.AF_INET, socket.SOCK_STREAM, 6, "", (ip, 0))]

    monkeypatch.setattr(socket, "getaddrinfo", getaddrinfo)
    monkeypatch.delenv("WUJI_PORT", raising=False)
    monkeypatch.delenv("WUJI_ADMIN_PORT", raising=False)
    for name in ("everywhere.test", "everywhere6.test"):  # … and one that is every address: refused
        monkeypatch.setenv("WUJI_ADMIN_HOST", name)
        with pytest.raises(config_mod.ConfigError, match="WUJI_ADMIN_HOST must name one address"):
            _listeners()
    # Names and addresses that are one machine's pass; one that doesn't resolve is left to the bind.
    for ok in ("half.test", "127.0.0.1", "::1", "localhost", "wuji-admin.invalid"):
        monkeypatch.setenv("WUJI_ADMIN_HOST", ok)
        assert _listeners()[2] == ok


async def test_a_real_socket_refuses_a_path_that_leaves_its_route():
    """The same through uvicorn, with the bytes an agent would send: nothing reaches upstream."""
    seen = []

    def handler(request):
        seen.append(request.url.path)
        return httpx.Response(200, json={"ok": True})

    store = TokenStore(None)
    _, token = store.create("agent")
    upstream = httpx.AsyncClient(base_url="http://mlflow.test", transport=httpx.MockTransport(handler))
    servers = _servers(create_app(upstream, None, tokens=store), create_admin_app(store, ADMIN),
                       ("127.0.0.1", 0, "127.0.0.1", 0))
    task = asyncio.ensure_future(_serve_all(servers, signals=False))
    await _started(servers, task)
    try:
        port = _port(servers[0])
        for target in ("/gateway/openai/v1/../../../api/2.0/mlflow/experiments/search",
                       "/gateway/openai/v1/%2e%2e/%2e%2e/%2e%2e/api/2.0/mlflow/experiments/search"):
            reader, writer = await asyncio.open_connection("127.0.0.1", port)
            writer.write(f"GET {target} HTTP/1.1\r\nHost: wuji\r\nX-Wuji-Token: {token}\r\n"
                         "Connection: close\r\n\r\n".encode())
            await writer.drain()
            status = (await reader.readline()).decode()
            writer.close()
            assert " 404 " in status, (target, status)
        assert seen == []
    finally:
        for s in servers:
            s.should_exit = True
        await asyncio.wait_for(task, 10)


def test_a_missing_config_says_so(caplog):
    """No `wuji.toml` (e.g. its mount is missing): one clear line and exit 1, no traceback."""
    from wuji.__main__ import main

    with caplog.at_level("ERROR"):
        assert main(["serve", "--config", "/nonexistent/wuji.toml"]) == 1
    assert [r.getMessage() for r in caplog.records if r.levelname == "ERROR"] == [
        "could not read /nonexistent/wuji.toml: [Errno 2] No such file or directory: '/nonexistent/wuji.toml'"]


# `wuji serve` with no MLflow behind it: no models to sync, and the gateway's lifespan says when
# its shutdown runs (Tagger.drain is the last thing before the clients close).
_SERVE_WITHOUT_MLFLOW = """
import asyncio, sys
import wuji.__main__ as m
from wuji.reconcile import Plan

async def plan(cfg, dry_run=False):
    return Plan()

async def sync_forever(self):
    await asyncio.Event().wait()

async def drain(self):
    print("gateway lifespan shut down", flush=True)

m._reconcile_with_retry = plan
m.Syncer.run_forever = sync_forever
m.Tagger.drain = drain
sys.exit(m.main(["serve", "--config", sys.argv[1]]))
"""


@pytest.mark.parametrize("listen, error", [
    # A name that doesn't resolve, and an address that isn't this machine's (TEST-NET-1).
    (("127.0.0.1", "0", "wuji-admin.invalid", "8081"), "token admin API cannot listen on wuji-admin.invalid:8081: "),
    (("127.0.0.1", "0", "192.0.2.1", "8081"), "token admin API cannot listen on 192.0.2.1:8081: "),
    (("192.0.2.1", "8080", "127.0.0.1", "0"), "gateway cannot listen on 192.0.2.1:8080: "),
])
def test_a_listener_that_cannot_bind_stops_both(tmp_path, listen, error):
    """Either listener failing to bind stops the other through its normal shutdown (the gateway's
    lifespan runs its end), then one clear line and exit 1: no traceback, nothing left serving."""
    import subprocess
    import sys
    from pathlib import Path

    host, port, admin_host, admin_port = listen
    env = {**os.environ, "WUJI_ADMIN_TOKEN": ADMIN, "WUJI_MLFLOW_URL": "http://mlflow.invalid",
           "OLLAMA_API_KEY": "k", "WUJI_TOKEN_FILE": str(tmp_path / "tokens.json"), "WUJI_LOG_LEVEL": "INFO",
           "WUJI_HOST": host, "WUJI_PORT": port, "WUJI_ADMIN_HOST": admin_host, "WUJI_ADMIN_PORT": admin_port}
    config = Path(__file__).resolve().parent.parent / "wuji.toml"
    p = subprocess.run([sys.executable, "-c", _SERVE_WITHOUT_MLFLOW, str(config)], env=env,
                       capture_output=True, text=True, timeout=30)
    assert p.returncode == 1, p.stderr
    assert p.stdout == "gateway lifespan shut down\n", p.stderr
    errors = [line for line in p.stderr.splitlines() if "ERROR" in line or "Traceback" in line]
    assert len(errors) == 1, p.stderr
    assert errors[0].partition(" ERROR wuji: ")[2].startswith(error), p.stderr
