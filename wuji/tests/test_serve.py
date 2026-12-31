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
