"""Integration tests against the local Docker daemon (uses the 'ahtest' prefix)."""
import json
import os
import stat
import threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

import pytest

os.environ.update(AGENTHOST_TOKEN="t" * 32, AGENTHOST_PREFIX="ahtest", AGENTHOST_MAX_AGENTS="3",
                  AGENTHOST_MAX_CPUS="1", AGENTHOST_MAX_MEMORY_MB="512",
                  AGENTHOST_TOTAL_CPUS="1.2", AGENTHOST_TOTAL_MEMORY_MB="1024")
docker = pytest.importorskip("docker")
from fastapi.testclient import TestClient  # noqa: E402

from agenthost import app as ah  # noqa: E402

H = {"Authorization": "Bearer " + "t" * 32}
SECRET = "sk-very-secret-value-123"


@pytest.fixture(scope="module")
def client(tmp_path_factory):
    ah.STATE = tmp_path_factory.mktemp("s") / "agents.json"
    ah.IMAGES_DIR = Path(__file__).parent / "image"
    try:  # force the test image
        ah.dk.images.remove(ah.IMAGE, force=True)
    except docker.errors.ImageNotFound:
        pass
    with TestClient(ah.app) as c:
        yield c
    for c_ in ah.dk.containers.list(all=True, filters={"label": "ahtest.managed=true"}):
        c_.remove(force=True)
    for v in ah.dk.volumes.list(filters={"label": "ahtest.managed=true"}):
        v.remove(force=True)


def spec(name="a1", **kw):
    return {"name": name, "env": {"FOO": "bar"}, "secrets": {"MY_SECRET": SECRET},
            "cpus": 0.5, "memory_mb": 256, **kw}


def test_auth_required(client):
    assert client.get("/agents").status_code == 401
    assert client.get("/agents", headers={"Authorization": "Bearer nope"}).status_code == 401
    assert client.get("/docs", headers=H).status_code == 404


@pytest.mark.parametrize("bad", [
    {"privileged": True}, {"volumes": {"/": "/host"}}, {"image": "bash"}, {"name": "../etc"},
    {"env": {"LD_PRELOAD": "x"}}, {"env": {"DOCKER_HOST": "x"}}, {"secrets": {"PATH": "x"}},
    {"env": {"FORGEJO_TOKEN": "x"}}, {"secrets": {"MULTICA_TOKEN": "x"}}, {"cpus": 2}, {"memory_mb": 4096},
])
def test_rejects_disallowed_specs(client, bad):
    assert client.post("/agents", json=spec(**bad), headers=H).status_code == 422


def test_create_and_sandbox(client):
    r = client.post("/agents", json=spec(), headers=H)
    assert r.status_code == 201, r.text
    body = r.json()
    assert body["status"] == "running" and body["secrets"] == ["MY_SECRET"]
    assert SECRET not in r.text and SECRET not in client.get("/agents", headers=H).text
    hc = ah.dk.api.inspect_container("ahtest-a1")["HostConfig"]
    assert hc["Privileged"] is False and hc["CapDrop"] == ah.CAP_DROP and not hc["CapAdd"]
    assert hc["NanoCpus"] == 500_000_000 and hc["Memory"] == 256 * 2**20 == hc["MemorySwap"]
    assert hc["NetworkMode"] == "ahtest" and hc["RestartPolicy"]["Name"] == "always"
    assert not hc["Devices"] and hc["PidMode"] == "" and hc["IpcMode"] == "private"
    mounts = ah.dk.api.inspect_container("ahtest-a1")["Mounts"]
    assert [(m["Type"], m["Name"], m["Destination"]) for m in mounts] == [("volume", "ahtest-a1-home", "/home/node")]
    env = ah.dk.api.inspect_container("ahtest-a1")["Config"]["Env"]
    assert "FOO=bar" in env and "AGENTHOST_NAME=a1" in env
    assert stat.S_IMODE(ah.STATE.stat().st_mode) == 0o600


def test_logs_redacted(client):
    import time
    time.sleep(1)
    r = client.get("/agents/a1/logs", headers=H)
    assert r.status_code == 200 and "token=[REDACTED]" in r.text and SECRET not in r.text


def test_capacity(client):
    assert client.post("/agents", json=spec("a1"), headers=H).status_code == 409  # duplicate
    assert client.post("/agents", json=spec("a2", cpus=1), headers=H).status_code == 409  # total cpus 1.2


def test_unmanaged_container_untouchable(client):
    ah.dk.containers.run("node:22-bookworm-slim", "sleep infinity", name="ahtest-intruder", detach=True)
    try:
        assert client.post("/agents", json=spec("intruder"), headers=H).status_code == 409
        assert ah.dk.containers.get("ahtest-intruder").status == "running"
        client.delete("/agents/intruder", headers=H)
    finally:
        ah.dk.containers.get("ahtest-intruder").remove(force=True)


def test_lifecycle_and_restart_service(client):
    ah.dk.containers.get("ahtest-a1").exec_run("touch /drift", user="root")  # an agent installs something
    assert client.post("/agents/a1/stop", headers=H).json()["status"] == "exited"
    assert client.post("/agents/a1/start", headers=H).json()["status"] == "running"
    assert client.post("/agents/a1/restart", headers=H).json()["status"] == "running"
    with TestClient(ah.app) as c2:  # service restart with the container intact
        assert c2.get("/agents/a1", headers=H).json()["status"] == "running"
    assert ah.dk.containers.get("ahtest-a1").exec_run("test -e /drift").exit_code == 0  # drift kept
    ah.dk.containers.get("ahtest-a1").remove(force=True)  # simulate lost container
    ah.state.clear()
    with TestClient(ah.app) as c2:  # service restart: state reloaded, agents started
        r = c2.get("/agents/a1", headers=H)
        assert r.json()["status"] == "running" and r.json()["usage"] is not None


def test_delete(client):
    assert client.delete("/agents/a1", headers=H).status_code == 204
    assert client.get("/agents/a1", headers=H).status_code == 404
    assert not ah.dk.volumes.list(filters={"name": "ahtest-a1-home"})


class FakeForgejo(BaseHTTPRequestHandler):
    """Just enough of the Forgejo API for forgejo_account()."""
    users: dict = {}
    calls: list = []

    def _reply(self, code, body=None):
        self.send_response(code)
        self.end_headers()
        self.wfile.write(json.dumps(body).encode() if body is not None else b"")

    def do_GET(self):
        self.calls.append(("GET", self.path, self.headers["Authorization"]))
        u = self.users.get(self.path.rsplit("/", 1)[1])
        self._reply(200, u) if u else self._reply(404, {"message": "not found"})

    def do_POST(self):
        body = json.loads(self.rfile.read(int(self.headers["Content-Length"])))
        self.calls.append(("POST", self.path, self.headers["Authorization"]))
        if self.path == "/api/v1/admin/users":
            self.users[body["username"]] = body
            self._reply(201, body)
        else:
            self._reply(201, {"sha1": "fj-agent-token-xyz"})

    def do_PATCH(self):
        self.rfile.read(int(self.headers["Content-Length"]))
        self.calls.append(("PATCH", self.path, self.headers["Authorization"]))
        self._reply(200, {})

    def log_message(self, *a):
        pass


def test_forgejo_user_per_agent(client, monkeypatch):
    srv = ThreadingHTTPServer(("127.0.0.1", 0), FakeForgejo)
    threading.Thread(target=srv.serve_forever, daemon=True).start()
    monkeypatch.setattr(ah, "FORGEJO_URL", f"http://127.0.0.1:{srv.server_port}")
    monkeypatch.setattr(ah, "FORGEJO_ADMIN_TOKEN", "fj-admin-token")
    try:
        r = client.post("/agents", json=spec("f1"), headers=H)
        assert r.status_code == 201, r.text
        assert r.json()["forgejo_user"] == "ahtest-f1" and "fj-agent-token-xyz" not in r.text
        assert FakeForgejo.users["ahtest-f1"]["full_name"] == "AgentHost f1"
        (_, _, a1), (_, _, a2), (_, path, a3) = FakeForgejo.calls
        assert a1 == a2 == "token fj-admin-token" and path == "/api/v1/users/ahtest-f1/tokens" and a3.startswith("Basic ")
        env = ah.dk.api.inspect_container("ahtest-f1")["Config"]["Env"]
        assert "FORGEJO_USER=ahtest-f1" in env and "FORGEJO_TOKEN=fj-agent-token-xyz" in env
        assert not any("fj-admin-token" in e for e in env)  # the admin token never reaches an agent
        import time
        time.sleep(1)
        assert "forgejo=[REDACTED]" in client.get("/agents/f1/logs", headers=H).text
        # Recreating reclaims the same user; a user AgentHost didn't create is refused.
        client.delete("/agents/f1", headers=H)
        assert client.post("/agents", json=spec("f1"), headers=H).status_code == 201
        assert FakeForgejo.calls[-2][0] == "PATCH"
        client.delete("/agents/f1", headers=H)
        FakeForgejo.users["ahtest-f2"] = {"login": "ahtest-f2", "full_name": "A Human"}
        r = client.post("/agents", json=spec("f2"), headers=H)
        assert r.status_code == 502 and "not created by AgentHost" in r.text
        client.delete("/agents/f2", headers=H)
    finally:
        srv.shutdown()


# --- Browser UI ---------------------------------------------------------------
def test_ui_auth(client):
    ui = TestClient(ah.app, base_url="https://testserver")
    assert ui.get("/ui/", follow_redirects=False).headers["location"] == "/ui/login"
    assert ui.get("/ui/agents/x/delete", follow_redirects=False).status_code == 303
    assert ui.post("/ui/login", data={"token": "nope"}).status_code == 401
    ui.cookies.set("agenthost_session", "9999999999.forged", path="/ui")
    assert ui.get("/ui/", follow_redirects=False).status_code == 303  # forged cookie
    assert ui.get("/agents").status_code == 401  # a UI session is not an API credential


def test_root_redirects_to_ui(client):
    for path in ("/", "/ui"):
        assert client.get(path, follow_redirects=False).headers["location"] == "/ui/"


def test_ui_login_over_plain_http(client):
    """Over http the cookie must not be Secure, or the browser drops it and login bounces back."""
    ui = TestClient(ah.app, base_url="http://agenthost.lan")
    r = ui.post("/ui/login", data={"token": "t" * 32}, follow_redirects=False)
    assert r.headers["location"] == "/ui/" and "secure" not in r.headers["set-cookie"].lower()
    page = ui.get("/ui/")
    assert page.status_code == 200 and "<h1>Agents</h1>" in page.text


def test_ui_lifecycle(client):
    ui = TestClient(ah.app, base_url="https://testserver")
    r = ui.post("/ui/login", data={"token": "t" * 32}, follow_redirects=False)
    assert r.status_code == 303 and "httponly" in r.headers["set-cookie"].lower()
    assert "samesite=strict" in r.headers["set-cookie"].lower() and "secure" in r.headers["set-cookie"].lower()
    page = ui.get("/ui/")
    assert page.status_code == 200 and "<h1>Agents</h1>" in page.text
    assert "default-src 'none'" in page.headers["content-security-policy"]
    # no-referrer would make browsers send `Origin: null` on our own forms, which the guard refuses.
    assert page.headers["referrer-policy"] == "same-origin"
    # Validation errors come back on the form, without echoing credentials.
    r = ui.post("/ui/new", data={"name": "u1", "cpus": "9", "memory_mb": "256", "env": "", "secrets": f"S={SECRET}"})
    assert r.status_code == 422 and "per-agent limit" in r.text and SECRET not in r.text
    r = ui.post("/ui/new", data={"name": "u1", "cpus": "0.5", "memory_mb": "256", "env": "LD_PRELOAD=x"})
    assert r.status_code == 422 and "variable not allowed: LD_PRELOAD" in r.text
    r = ui.post("/ui/new", data={"name": "<b>x", "cpus": "0.5", "memory_mb": "256"})
    assert r.status_code == 422 and "<b>x" not in r.text and "&lt;b&gt;x" in r.text
    # Create.
    r = ui.post("/ui/new", data={"name": "u1", "cpus": "0.5", "memory_mb": "256",
                                 "env": "FOO=bar\n", "secrets": f"MY_SECRET={SECRET}"})
    assert r.status_code == 200 and "Agent created." in r.text and "running" in r.text
    assert "MY_SECRET" in r.text and SECRET not in r.text and "FOO=bar" in r.text
    assert SECRET not in ui.get("/ui/").text
    # Cross-origin POSTs are refused.
    assert ui.post("/ui/agents/u1/stop", headers={"Origin": "https://evil.example"}).status_code == 403
    assert ui.post("/ui/agents/u1/stop", headers={"Origin": "null"}).status_code == 403
    assert "Agent stopped." in ui.post("/ui/agents/u1/stop").text
    assert ah.dk.containers.get("ahtest-u1").status == "exited"
    assert "Agent started." in ui.post("/ui/agents/u1/start").text
    assert "Agent restarted." in ui.post("/ui/agents/u1/restart").text
    # Delete needs the name typed.
    assert "Type the agent name" in ui.get("/ui/agents/u1/delete").text
    assert ui.post("/ui/agents/u1/delete", data={"confirm": "nope"}).status_code == 422
    assert "u1" in ah.state
    r = ui.post("/ui/agents/u1/delete", data={"confirm": "u1"})
    assert "Agent deleted." in r.text and "u1" not in ah.state
    assert ui.get("/ui/agents/u1").status_code == 404
    assert ui.post("/ui/logout", follow_redirects=False).headers["location"] == "/ui/login"
