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
    r = client.post("/agents", json=spec("a2", cpus=1), headers=H)
    assert r.status_code == 409  # total cpus 1.2
    assert "1.2 cpus / 1024 MB, from AGENTHOST_TOTAL_CPUS" in r.json()["detail"]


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


class FakeWuji(BaseHTTPRequestHandler):
    """Just enough of wuji's token API (POST /tokens, DELETE /tokens/<id>)."""
    tokens: dict = {}
    calls: list = []

    def _reply(self, code, body=None):
        self.send_response(code)
        self.end_headers()
        self.wfile.write(json.dumps(body).encode() if body is not None else b"")

    def do_POST(self):
        body = json.loads(self.rfile.read(int(self.headers["Content-Length"])))
        self.calls.append(("POST", self.path, self.headers["Authorization"], body))
        tid = f"id{len(self.calls)}"
        self.tokens[tid] = body["name"]
        self._reply(201, {"id": tid, "name": body["name"], "created_at": "now", "token": f"wuji_secret_{tid}"})

    def do_DELETE(self):
        self.calls.append(("DELETE", self.path, self.headers["Authorization"], None))
        self._reply(204) if self.tokens.pop(self.path.rsplit("/", 1)[1], None) else self._reply(404, {"error": "x"})

    def log_message(self, *a):
        pass


@pytest.fixture
def fake_wuji(monkeypatch):
    srv = ThreadingHTTPServer(("127.0.0.1", 0), FakeWuji)
    threading.Thread(target=srv.serve_forever, daemon=True).start()
    FakeWuji.tokens.clear()
    FakeWuji.calls.clear()
    monkeypatch.setattr(ah, "WUJI_URL", f"http://127.0.0.1:{srv.server_port}")
    monkeypatch.setattr(ah, "WUJI_AGENT_URL", "http://wuji:8080")
    monkeypatch.setattr(ah, "WUJI_ADMIN_TOKEN", "wuji-admin-token")
    monkeypatch.setattr(ah, "CLAUDE_CODE_OAUTH_TOKEN", "sk-ant-oat01-rookery-login")
    yield FakeWuji
    srv.shutdown()


def container_env_of(name) -> dict:
    return dict(e.split("=", 1) for e in ah.dk.api.inspect_container(f"ahtest-{name}")["Config"]["Env"])


def test_wuji_token_per_agent(client, fake_wuji):
    # OpenCode: address and token only, no Claude settings and no login.
    r = client.post("/agents", json=spec("w1", wuji="opencode"), headers=H)
    assert r.status_code == 201, r.text
    assert r.json()["wuji"] == "opencode" and "wuji_secret" not in r.text
    (method, path, auth, body), = fake_wuji.calls
    assert (method, path, auth, body) == ("POST", "/tokens", "Bearer wuji-admin-token", {"name": "w1"})
    env = container_env_of("w1")
    assert env["WUJI_URL"] == "http://wuji:8080" and env["WUJI_TOKEN"] == "wuji_secret_id1"
    assert "ANTHROPIC_BASE_URL" not in env and "CLAUDE_CODE_OAUTH_TOKEN" not in env
    assert not any("wuji-admin-token" in v for v in env.values())  # the admin token never reaches an agent
    assert "wuji_secret" not in client.get("/agents", headers=H).text
    # Claude Code: also the base URL, the token as a header, MLflow endpoint names and the rookery's login.
    r = client.post("/agents", json=spec("w2", wuji="claude", env={"ANTHROPIC_MODEL": "praxis-claude-opus"}),
                    headers=H)
    assert r.status_code == 201, r.text
    env = container_env_of("w2")
    assert env["ANTHROPIC_BASE_URL"] == "http://wuji:8080/gateway/anthropic"
    assert env["ANTHROPIC_CUSTOM_HEADERS"] == "X-Wuji-Token: wuji_secret_id2\nX-Multica-Agent: w2"
    assert env["CLAUDE_CODE_OAUTH_TOKEN"] == "sk-ant-oat01-rookery-login"
    assert env["ANTHROPIC_MODEL"] == "praxis-claude-opus"  # the agent's own choice wins over the default
    assert env["ANTHROPIC_DEFAULT_HAIKU_MODEL"] == "praxis-claude-sonnet"
    assert "sk-ant-oat01-rookery-login" not in client.get("/agents/w2", headers=H).text
    # A restart keeps the same token; delete revokes it.
    assert client.post("/agents/w2/restart", headers=H).status_code == 200
    assert len(fake_wuji.calls) == 2
    assert client.delete("/agents/w1", headers=H).status_code == 204
    assert client.delete("/agents/w2", headers=H).status_code == 204
    assert [c[:3] for c in fake_wuji.calls[2:]] == [("DELETE", "/tokens/id1", "Bearer wuji-admin-token"),
                                                    ("DELETE", "/tokens/id2", "Bearer wuji-admin-token")]
    assert not fake_wuji.tokens


def test_wuji_not_configured(client, monkeypatch):
    monkeypatch.setattr(ah, "WUJI_URL", "")
    r = client.post("/agents", json=spec("w3", wuji="opencode"), headers=H)
    assert r.status_code == 422 and "WUJI_URL" in r.text and "w3" not in ah.state


def test_wuji_claude_needs_login(client, fake_wuji, monkeypatch):
    monkeypatch.setattr(ah, "CLAUDE_CODE_OAUTH_TOKEN", "")
    r = client.post("/agents", json=spec("w3", wuji="claude"), headers=H)
    assert r.status_code == 422 and "CLAUDE_CODE_OAUTH_TOKEN" in r.text and not fake_wuji.calls


def test_wuji_unreachable(client, fake_wuji, monkeypatch):
    monkeypatch.setattr(ah, "WUJI_URL", "http://127.0.0.1:9")
    r = client.post("/agents", json=spec("w4", wuji="opencode"), headers=H)
    assert r.status_code == 502 and "wuji: cannot reach" in r.text
    assert ah.state["w4"]["wuji"] is None
    client.delete("/agents/w4", headers=H)


@pytest.mark.parametrize("bad", [
    {"wuji": "codex"},
    {"wuji": "claude", "env": {"ANTHROPIC_BASE_URL": "https://ollama.com"}},
    {"wuji": "claude", "secrets": {"CLAUDE_CODE_OAUTH_TOKEN": "x"}},
    {"wuji": "claude", "secrets": {"ANTHROPIC_API_KEY": "x"}},
    {"secrets": {"WUJI_TOKEN": "x"}}, {"env": {"WUJI_URL": "x"}},
])
def test_wuji_spec_refused(bad):
    with pytest.raises(ValueError):
        ah.Spec(name="x", **bad)


def test_wuji_spec_allowed():
    ah.Spec(name="x", wuji="opencode", env={"ANTHROPIC_BASE_URL": "x"})  # Claude settings only matter for "claude"
    ah.Spec(name="x", wuji="claude", env={"ANTHROPIC_MODEL": "praxis-claude-opus"})


def test_set_wuji_mode(client, fake_wuji):
    """POST /agents/{name}/wuji toggles wuji on and off for an existing agent."""
    r = client.post("/agents", json=spec("w8"), headers=H)
    assert r.status_code == 201
    assert ah.state["w8"]["spec"].get("wuji") is None

    # Enable wuji (opencode)
    r = client.post("/agents/w8/wuji", data={"mode": "opencode"}, headers=H)
    assert r.status_code == 200
    assert ah.state["w8"]["spec"]["wuji"] == "opencode"
    assert ah.state["w8"]["wuji"] is not None  # token was issued

    # Disable wuji
    r = client.post("/agents/w8/wuji", data={"mode": ""}, headers=H)
    assert r.status_code == 200
    assert ah.state["w8"]["spec"].get("wuji") is None
    assert ah.state["w8"]["wuji"] is None  # token was revoked

    client.delete("/agents/w8", headers=H)


def test_set_wuji_claude_needs_login(client, fake_wuji, monkeypatch):
    monkeypatch.setattr(ah, "CLAUDE_CODE_OAUTH_TOKEN", "")
    r = client.post("/agents", json=spec("w9"), headers=H)
    assert r.status_code == 201
    r = client.post("/agents/w9/wuji", data={"mode": "claude"}, headers=H)
    assert r.status_code == 422 and "CLAUDE_CODE_OAUTH_TOKEN" in r.text
    client.delete("/agents/w9", headers=H)


def test_set_wuji_invalid_mode(client, fake_wuji):
    r = client.post("/agents", json=spec("w10"), headers=H)
    assert r.status_code == 201
    r = client.post("/agents/w10/wuji", data={"mode": "codex"}, headers=H)
    assert r.status_code == 422 and "mode must be" in r.text
    client.delete("/agents/w10", headers=H)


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


# --- Provider presets -----------------------------------------------------------
from agenthost import web  # noqa: E402

OAT = "sk-ant-oat01-" + "a" * 40
API = "sk-ant-api03-" + "b" * 40
OLLAMA = "0123456789abcdef0123456789abcdef.ABCDEFGHIJKLMNOPQRSTUVWX"


@pytest.mark.parametrize("form,env,secrets", [
    ({"provider": "claude", "claude_auth": "oauth", "claude_key": OAT}, {}, {"CLAUDE_CODE_OAUTH_TOKEN": OAT}),
    ({"provider": "claude", "claude_auth": "api", "claude_key": API}, {}, {"ANTHROPIC_API_KEY": API}),
    # Surrounding whitespace and a token wrapped over two lines are cleaned up.
    ({"provider": "claude", "claude_key": f"  {OAT[:20]}\n{OAT[20:]}\r\n"}, {}, {"CLAUDE_CODE_OAUTH_TOKEN": OAT}),
    ({"provider": "ollama", "ollama_key": f" {OLLAMA}\n"}, {"ANTHROPIC_BASE_URL": "https://ollama.com"},
     {"OLLAMA_API_KEY": OLLAMA, "ANTHROPIC_AUTH_TOKEN": OLLAMA}),
    ({"provider": "ollama", "ollama_key": OLLAMA, "ollama_model": " glm-5.3 "},
     {"ANTHROPIC_BASE_URL": "https://ollama.com", "ANTHROPIC_MODEL": "glm-5.3", "ANTHROPIC_DEFAULT_OPUS_MODEL": "glm-5.3",
      "ANTHROPIC_DEFAULT_SONNET_MODEL": "glm-5.3", "ANTHROPIC_DEFAULT_HAIKU_MODEL": "glm-5.3"},
     {"OLLAMA_API_KEY": OLLAMA, "ANTHROPIC_AUTH_TOKEN": OLLAMA}),
    ({"provider": "manual", "env": "FOO=bar", "secrets": "MY_TOKEN=x"}, {"FOO": "bar"}, {"MY_TOKEN": "x"}),
    ({"env": "FOO=bar"}, {"FOO": "bar"}, {}),  # no provider field (old form, scripts): Manual
    # wuji: AgentHost sets everything itself, so leftovers in other panels are ignored.
    ({"provider": "wuji", "wuji_runtime": "claude", "claude_key": OAT, "env": "ANTHROPIC_BASE_URL=x"}, {}, {}),
])
def test_preset_mapping(form, env, secrets):
    assert web.preset_env(form) == (env, secrets)
    ah.Spec(name="x", env=env, secrets=secrets)  # always a valid Spec


def test_preset_owns_its_variables():
    """Leftovers from another provider's panel are ignored, so a stale base URL can't redirect a Claude agent."""
    form = {"provider": "claude", "claude_key": OAT, "env": "ANTHROPIC_BASE_URL=https://ollama.com",
            "secrets": "OLLAMA_API_KEY=x", "ollama_key": OLLAMA, "ollama_model": "glm-5.3"}
    assert web.preset_env(form) == ({}, {"CLAUDE_CODE_OAUTH_TOKEN": OAT})
    form |= {"provider": "ollama", "claude_key": OAT}
    assert set(web.preset_env(form)[0]) == {"ANTHROPIC_BASE_URL", *web.OLLAMA_MODEL_VARS}


@pytest.mark.parametrize("form,msg", [
    ({"provider": "claude", "claude_auth": "oauth", "claude_key": API}, "looks like a Claude api key"),
    ({"provider": "claude", "claude_auth": "api", "claude_key": OAT}, "looks like a Claude subscription token"),
    ({"provider": "claude", "claude_auth": "oauth", "claude_key": "hello"}, "should start with sk-ant-oat"),
    ({"provider": "claude", "claude_auth": "api", "claude_key": "sk-proj-123"}, "should start with sk-ant-api"),
    ({"provider": "claude", "claude_key": " \n\t "}, "paste a key"),
    ({"provider": "claude", "claude_auth": "other", "claude_key": OAT}, "choose an auth type"),
    ({"provider": "ollama", "ollama_key": ""}, "paste a key"),
    ({"provider": "ollama", "ollama_key": API}, "not an Ollama API key"),
    ({"provider": "ollama", "ollama_key": OLLAMA, "ollama_model": 'x"\ny'}, "Default model"),
    ({"provider": "nope"}, "choose a provider"),
    ({"provider": "wuji", "wuji_runtime": "codex"}, "choose a runtime"),
])
def test_preset_validation(form, msg):
    with pytest.raises(ValueError, match=msg):
        web.preset_env(form)


@pytest.mark.parametrize("name", ["OPENAI_API_KEY", "GH_TOKEN", "AWS_SECRET", "DB_PASSWORD", "PASSWORD_FILE"])
def test_secret_names_refused_in_env(client, name):
    with pytest.raises(ValueError, match="Put this under Credentials"):
        web.preset_env({"provider": "manual", "env": f"{name}=x"})
    r = client.post("/agents", json=spec(env={name: "x"}), headers=H)  # the API refuses it too
    assert r.status_code == 422 and "put it under secrets" in r.text
    assert web.preset_env({"provider": "manual", "secrets": f"{name}=x"})[1] == {name: "x"}  # fine as a secret


def test_secret_like_names_still_allowed_in_env():
    ah.Spec(name="x", env={"MAX_THINKING_TOKENS": "1", "CLAUDE_CODE_MAX_OUTPUT_TOKENS": "2", "KEYBOARD": "us"})


def test_provider_of():
    assert web.provider_of({}, ["CLAUDE_CODE_OAUTH_TOKEN"]) == "Claude (subscription token)"
    assert web.provider_of({}, ["ANTHROPIC_API_KEY"]) == "Claude (api key)"
    env, secrets = web.preset_env({"provider": "ollama", "ollama_key": OLLAMA, "ollama_model": "glm-5.3"})
    assert web.provider_of(env, sorted(secrets)) == "Ollama Cloud (glm-5.3)"
    assert web.provider_of({"ANTHROPIC_BASE_URL": "https://ollama.com"}, sorted(web.OLLAMA_SECRETS)) == "Ollama Cloud"
    assert web.provider_of({"FOO": "1"}, ["CLAUDE_CODE_OAUTH_TOKEN"]) == "Manual"
    assert web.provider_of({"ANTHROPIC_BASE_URL": "https://ollama.com"}, ["OLLAMA_API_KEY"]) == "Manual"
    assert web.provider_of({}, [], "claude") == "wuji → MLflow (Claude Code)"
    assert web.provider_of({}, [], "opencode") == "wuji → MLflow (OpenCode)"


def test_wuji_mode():
    assert web.wuji_mode({"provider": "wuji"}) == "claude"
    assert web.wuji_mode({"provider": "wuji", "wuji_runtime": "opencode"}) == "opencode"
    assert web.wuji_mode({"provider": "claude", "wuji_runtime": "opencode"}) is None


def test_ui_wuji(client, fake_wuji):
    ui = TestClient(ah.app, base_url="https://testserver")
    ui.post("/ui/login", data={"token": "t" * 32})
    page = ui.get("/ui/new").text
    assert 'id="provider-wuji" checked' in page and "not configured" not in page  # the default once configured
    r = ui.post("/ui/new", data={"name": "pw", "cpus": "0.5", "memory_mb": "256", "provider": "wuji",
                                 "wuji_runtime": "opencode"})
    assert "Agent created." in r.text and "wuji → MLflow (OpenCode)" in r.text and "wuji_secret" not in r.text
    assert container_env_of("pw")["WUJI_TOKEN"].startswith("wuji_secret_")
    assert ui.post("/ui/agents/pw/delete", data={"confirm": "pw"}).status_code == 200
    assert fake_wuji.calls[-1][0] == "DELETE"


def test_ui_presets(client):
    ui = TestClient(ah.app, base_url="https://testserver")
    ui.post("/ui/login", data={"token": "t" * 32})
    page = ui.get("/ui/new").text
    assert 'id="provider-claude" checked' in page and 'name="claude_key" type="password"' in page
    assert 'name="ollama_key" type="password"' in page and "<script" not in page
    # Errors keep the chosen provider and non-secret fields, but never echo a key.
    for form in ({"provider": "claude", "claude_auth": "oauth", "claude_key": API},
                 {"provider": "ollama", "ollama_key": OLLAMA, "ollama_model": "glm-5.3", "cpus": "9"},
                 {"provider": "manual", "env": "OPENAI_API_KEY=" + SECRET, "secrets": "S=" + SECRET}):
        r = ui.post("/ui/new", data={"name": "p1", "cpus": "0.5", "memory_mb": "256", **form})
        assert r.status_code == 422, r.text
        assert API not in r.text and OLLAMA not in r.text and SECRET not in r.text
        assert f'id="provider-{form["provider"]}" checked' in r.text
    assert "looks like a Claude api key" in ui.post("/ui/new", data={
        "name": "p1", "cpus": "0.5", "memory_mb": "256", "provider": "claude", "claude_key": API}).text
    # Create with each preset; the agent page names the provider and never shows a key.
    r = ui.post("/ui/new", data={"name": "p1", "cpus": "0.5", "memory_mb": "256", "provider": "claude",
                                 "claude_auth": "oauth", "claude_key": OAT + "\n", "env": "ANTHROPIC_BASE_URL=x"})
    assert "Agent created." in r.text and "Claude (subscription token)" in r.text and OAT not in r.text
    env = ah.dk.api.inspect_container("ahtest-p1")["Config"]["Env"]
    assert f"CLAUDE_CODE_OAUTH_TOKEN={OAT}" in env and not any(e.startswith("ANTHROPIC_BASE_URL") for e in env)
    assert ui.post("/ui/agents/p1/delete", data={"confirm": "p1"}).status_code == 200
    r = ui.post("/ui/new", data={"name": "p2", "cpus": "0.5", "memory_mb": "256", "provider": "ollama",
                                 "ollama_key": OLLAMA, "ollama_model": "glm-5.3"})
    assert "Agent created." in r.text and "Ollama Cloud (glm-5.3)" in r.text and OLLAMA not in r.text
    assert "ANTHROPIC_BASE_URL=https://ollama.com" in r.text  # non-secret env is shown, as before
    assert OLLAMA not in ui.get("/ui/").text and OLLAMA not in client.get("/agents", headers=H).text
    env = ah.dk.api.inspect_container("ahtest-p2")["Config"]["Env"]
    assert f"OLLAMA_API_KEY={OLLAMA}" in env and f"ANTHROPIC_AUTH_TOKEN={OLLAMA}" in env
    assert ui.post("/ui/agents/p2/delete", data={"confirm": "p2"}).status_code == 200


def run_entrypoint(home: Path, **env) -> str:
    """Run the real entrypoint.sh up to its final exec, with `sleep` stubbed out."""
    import shutil
    import subprocess
    if not shutil.which("ssh-keygen"):
        pytest.skip("ssh-keygen not installed")
    stub = home.parent / "bin"
    stub.mkdir(exist_ok=True)
    (stub / "sleep").write_text("#!/bin/sh\nexit 0\n")
    (stub / "sleep").chmod(0o755)
    script = Path(ah.__file__).parent / "images" / "entrypoint.sh"
    return subprocess.run(["bash", str(script)], env={"HOME": str(home), "AGENTHOST_NAME": "t",
                                                      "PATH": f"{stub}:/usr/bin:/bin", **env},
                          capture_output=True, text=True, check=True).stdout


def test_entrypoint_codex_config(tmp_path):
    home = tmp_path / "home"
    home.mkdir()
    cfg = home / ".codex" / "config.toml"
    run_entrypoint(home, OLLAMA_API_KEY="k", ANTHROPIC_MODEL="glm-5.3")
    text = cfg.read_text()
    assert 'model_provider = "ollama-cloud"' in text and 'model = "glm-5.3"' in text
    assert 'base_url = "https://ollama.com/v1"' in text and 'env_key = "OLLAMA_API_KEY"' in text
    assert '"k"' not in text
    import tomllib
    assert tomllib.loads(text)["model_providers"]["ollama-cloud"]["wire_api"] == "responses"
    run_entrypoint(home, OLLAMA_API_KEY="k", ANTHROPIC_MODEL='x"\n[evil]')  # not a model name: left out
    assert "model =" not in cfg.read_text() and "evil" not in cfg.read_text()
    run_entrypoint(home)  # provider switched away: our file is removed
    assert not cfg.exists()
    cfg.write_text('model = "mine"\n')  # a config the user wrote is never touched
    assert "not managed by AgentHost" in run_entrypoint(home, OLLAMA_API_KEY="k")
    run_entrypoint(home)
    assert cfg.read_text() == 'model = "mine"\n'


def test_entrypoint_opencode_wuji_config(tmp_path):
    home = tmp_path / "home"
    home.mkdir()
    cfg = home / ".config" / "opencode" / "opencode.json"
    run_entrypoint(home, WUJI_URL="http://wuji:8080", WUJI_TOKEN="wuji_tok",
                   WUJI_OPENCODE_MODELS=" praxis-large, praxis-small ,bad name,")
    lines = cfg.read_text().splitlines()
    assert lines[0].startswith("// Managed by AgentHost")
    c = json.loads("\n".join(lines[1:]))
    assert "wuji_tok" not in cfg.read_text()  # the token stays in the environment
    p = c["provider"]["wuji"]
    assert p["options"]["baseURL"] == "{env:WUJI_URL}/gateway/openai/v1" and p["options"]["apiKey"] == "{env:WUJI_TOKEN}"
    assert p["options"]["headers"]["X-Multica-Agent"] == "{env:AGENTHOST_NAME}"
    assert list(p["models"]) == ["praxis-large", "praxis-small"]
    assert c["model"] == "wuji/praxis-large" and c["small_model"] == "wuji/praxis-small"
    run_entrypoint(home)  # no token any more: our file is removed
    assert not cfg.exists()
    cfg.write_text("{}")  # a config the user wrote is never touched
    assert "not managed by AgentHost" in run_entrypoint(home, WUJI_TOKEN="wuji_tok")
    assert cfg.read_text() == "{}"
