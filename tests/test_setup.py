"""Adding an agent is one operation: container and credentials, Forgejo team, Multica agent.

These tests need no Docker daemon: the container side is stubbed, and Forgejo and Multica are
small fakes. (test_app.py covers the container side against a real daemon.)
"""
import json
import os
import threading
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from unittest import mock
from urllib.parse import urlsplit

import pytest

for k, v in dict(AGENTHOST_TOKEN="t" * 32, AGENTHOST_PREFIX="ahtest", AGENTHOST_MAX_AGENTS="3",
                 AGENTHOST_MAX_CPUS="1", AGENTHOST_MAX_MEMORY_MB="512",
                 AGENTHOST_TOTAL_CPUS="1.2", AGENTHOST_TOTAL_MEMORY_MB="1024").items():
    os.environ.setdefault(k, v)
docker = pytest.importorskip("docker")
from fastapi.testclient import TestClient  # noqa: E402

try:
    from agenthost import app as ah
except docker.errors.DockerException:  # no Docker daemon here: nothing below talks to it
    with mock.patch.object(docker, "from_env", lambda: mock.MagicMock()):
        from agenthost import app as ah

H = {"Authorization": "Bearer " + "t" * 32}


class Fake(BaseHTTPRequestHandler):
    """Records every call; subclasses answer them."""
    def _reply(self, code, body=None):
        self.send_response(code)
        self.end_headers()
        self.wfile.write(json.dumps(body).encode() if body is not None else b"")

    def _body(self):
        n = int(self.headers.get("Content-Length") or 0)
        return json.loads(self.rfile.read(n)) if n else None

    def _record(self, body=None):
        self.calls.append((self.command, self.path, dict(self.headers), body))

    def do_GET(self):
        self._record()
        self._reply(*self.answer())

    def do_POST(self):
        self._record(self._body())
        self._reply(*self.answer())

    do_PUT = do_PATCH = do_POST

    def log_message(self, *a):
        pass


class FakeForgejo(Fake):
    """Users, tokens, and the org's teams with their members."""
    def answer(self):
        method, path, _, body = self.calls[-1]
        path = urlsplit(path).path.removeprefix("/api/v1")
        if method == "GET" and path.startswith("/users/"):
            return (404, {"message": "not found"})
        if method == "POST" and path == "/admin/users":
            return (201, body)
        if method == "POST" and path.endswith("/tokens"):
            return (201, {"sha1": "fj-agent-token"})
        if method == "GET" and path == "/orgs/northworld/teams":
            return (200, [{"id": 3, "name": "owners"}, {"id": 7, "name": "agents"}])
        if method == "PUT" and path.startswith("/teams/7/members/"):
            self.members.add(path.rsplit("/", 1)[1])
            return (204, None)
        return (404, {"message": f"fake forgejo: {method} {path}"})


class FakeMultica(Fake):
    """Agents and runtimes in one workspace. A runtime is there once its daemon "registered"."""
    def answer(self):
        method, path, _, body = self.calls[-1]
        if self.fail:
            return (500, {"error": f"boom {ah.MULTICA_TOKEN}"})
        if method == "GET" and path == "/api/agents":
            return (200, {"agents": list(self.agents)})
        if method == "GET" and path == "/api/runtimes":
            return (200, {"runtimes": [{"id": f"rt-{d}", "daemon_id": d, "provider": p} for d, p in self.runtimes]})
        if method == "POST" and path == "/api/agents":
            self.agents.append({"id": f"ag{len(self.agents)}", **body})
            return (201, self.agents[-1])
        return (404, {"error": "fake multica"})


def serve(handler):
    srv = ThreadingHTTPServer(("127.0.0.1", 0), handler)
    threading.Thread(target=srv.serve_forever, daemon=True).start()
    return srv


class Container:
    status = "running"

    def stats(self, stream=False):
        return {}


@pytest.fixture
def world(monkeypatch, tmp_path):
    """A configured AgentHost with every step on: fake Forgejo and Multica, stubbed container side."""
    FakeForgejo.calls, FakeForgejo.members = [], set()
    FakeMultica.calls, FakeMultica.agents, FakeMultica.runtimes, FakeMultica.fail = [], [], [], False
    fj, mu = serve(FakeForgejo), serve(FakeMultica)
    running = set()
    saved = dict(ah.state)
    ah.state.clear()
    for k, v in dict(STATE=tmp_path / "agents.json", FORGEJO_URL=f"http://127.0.0.1:{fj.server_port}",
                     FORGEJO_ADMIN_TOKEN="fj-admin-token", FORGEJO_TEAM="northworld/agents",
                     FORGEJO_TEAM_TOKEN="fj-team-token", MULTICA_TOKEN="mul-token",
                     MULTICA_SERVER_URL="http://multica.example", MULTICA_API_URL=f"http://127.0.0.1:{mu.server_port}",
                     MULTICA_WORKSPACE="northworld", MULTICA_POLL=0.05, MULTICA_RUNTIME_WAIT=10.0,
                     WUJI_URL="http://wuji", WUJI_ADMIN_TOKEN="wuji-admin", CLAUDE_CODE_OAUTH_TOKEN="sk-ant-login",
                     run=lambda n: running.add(n), container=lambda n: Container() if n in running else None,
                     wuji_token=lambda n: {"id": f"w-{n}", "token": f"wuji-{n}"}, wuji_revoke=lambda n, a: None,
                     ).items():
        monkeypatch.setattr(ah, k, v)
    ah.workers.clear()
    yield {"forgejo": FakeForgejo, "multica": FakeMultica, "running": running, "client": TestClient(ah.app)}
    for t in list(ah.workers.values()):
        ah.state.clear()  # stops the step-3 threads at their next look
        t.join(5)
    ah.state.clear()
    ah.state.update(saved)
    fj.shutdown()
    mu.shutdown()


def wait_step(name, step, until, seconds=5, saying=""):
    deadline = time.monotonic() + seconds
    while time.monotonic() < deadline:
        s = ah.state[name]["setup"].get(step, {})
        if s.get("state") == until and saying in s.get("detail", ""):
            return s
        time.sleep(0.02)
    raise AssertionError(f"{name}: {step} is {ah.state[name]['setup'].get(step)}, not {until}")


def steps(body) -> dict:
    return {s["step"]: s["state"] for s in body["setup"]["steps"]}


def test_add_agent_does_every_step(world):
    c, mu = world["client"], world["multica"]
    r = c.post("/agents", json={"name": "nw1", "cpus": 0.5, "memory_mb": 256}, headers=H)
    assert r.status_code == 201, r.text
    body = r.json()
    # 1. container and credentials, 2. the team, at once; 3. waits for the runtime to register.
    assert steps(body) == {"rookery": "done", "forgejo_team": "done", "multica_agent": "working"}
    assert body["setup"]["complete"] is False and body["multica_agent"] == "Nw1"
    assert world["forgejo"].members == {"ahtest-nw1"}
    team_calls = [x for x in world["forgejo"].calls if "/teams" in x[1]]
    assert team_calls and all(h["Authorization"] == "token fj-team-token" for _, _, h, _ in team_calls)
    wait_step("nw1", "multica_agent", "working", saying="register its claude runtime")
    # The container's daemon registers its runtimes; the Multica agent follows on its own.
    mu.runtimes += [("agenthost-nw1", "codex"), ("agenthost-nw1", "claude"), ("agenthost-other", "claude")]
    s = wait_step("nw1", "multica_agent", "done")
    assert "created: claude, claude-sonnet-5-5" in s["detail"]
    assert mu.agents == [{"id": "ag0", "name": "Nw1", "runtime_id": "rt-agenthost-nw1",
                          "model": "claude-sonnet-5-5"}]
    assert all(h["Authorization"] == "Bearer mul-token" and h["X-Workspace-Slug"] == "northworld"
               for _, _, h, _ in mu.calls)
    body = c.get("/agents/nw1", headers=H).json()
    assert body["setup"]["complete"] is True and set(steps(body).values()) == {"done"}
    assert "fj-team-token" not in json.dumps(body) and "mul-token" not in json.dumps(body)
    hb = c.get("/heartbeat").json()
    assert hb["agents"] == [{"name": "nw1", "status": "running", "error": False}]


def test_repair_redoes_what_went_missing(world):
    c, mu, fj = world["client"], world["multica"], world["forgejo"]
    mu.runtimes.append(("agenthost-nw2", "claude"))
    assert c.post("/agents", json={"name": "nw2", "cpus": 0.5, "memory_mb": 256}, headers=H).status_code == 201
    wait_step("nw2", "multica_agent", "done")
    # Someone removes it from the team, deletes its Multica agent, and its container is lost.
    fj.members.clear()
    mu.agents.clear()
    world["running"].discard("nw2")
    body = c.get("/agents/nw2", headers=H).json()
    assert steps(body)["rookery"] == "failed" and body["setup"]["complete"] is False
    r = c.post("/agents/nw2/repair", headers=H)
    assert r.status_code == 200, r.text
    assert steps(r.json())["rookery"] == "done" and steps(r.json())["forgejo_team"] == "done"
    assert fj.members == {"ahtest-nw2"} and "nw2" in world["running"]
    wait_step("nw2", "multica_agent", "done")
    assert [a["name"] for a in mu.agents] == ["Nw2"]
    # Repairing a complete agent changes nothing: the Multica agent is found, not created again.
    c.post("/agents/nw2/repair", headers=H)
    wait_step("nw2", "multica_agent", "done")
    time.sleep(0.2)
    assert [a["name"] for a in mu.agents] == ["Nw2"]
    assert c.post("/agents/nope/repair", headers=H).status_code == 404


def test_existing_multica_agent_is_kept(world):
    """An agent made by hand in Multica, or by an older agents-init, is recognised by name."""
    c, mu = world["client"], world["multica"]
    mu.agents.append({"id": "mine", "name": "Nw3", "runtime_id": "rt-elsewhere"})
    c.post("/agents", json={"name": "nw3", "cpus": 0.5, "memory_mb": 256}, headers=H)
    assert wait_step("nw3", "multica_agent", "done")["detail"] == "Nw3 in Multica"
    assert not [x for x in mu.calls if x[0] == "POST"]
    mu.agents[0]["archived_at"] = "2026-12-01T00:00:00Z"
    c.post("/agents/nw3/repair", headers=H)
    assert "archived" in wait_step("nw3", "multica_agent", "failed")["detail"]


def test_runtime_that_never_registers_fails_the_step(world, monkeypatch):
    monkeypatch.setattr(ah, "MULTICA_RUNTIME_WAIT", 0.2)
    monkeypatch.setattr(ah, "CLAUDE_CODE_OAUTH_TOKEN", "")  # no Claude login: OpenCode
    c = world["client"]
    c.post("/agents", json={"name": "nw4", "cpus": 0.5, "memory_mb": 256}, headers=H)
    s = wait_step("nw4", "multica_agent", "failed")
    assert "opencode runtime" in s["detail"] and "Repair" in s["detail"]
    body = c.get("/agents/nw4", headers=H).json()
    assert body["setup"]["failed"] and not body["setup"]["complete"]
    assert c.get("/heartbeat").json()["agents"][0]["error"] is True  # the home page flags it
    # It registers after all; Repair finishes the job, as OpenCode.
    world["multica"].runtimes.append(("agenthost-nw4", "opencode"))
    c.post("/agents/nw4/repair", headers=H)
    wait_step("nw4", "multica_agent", "done")
    assert world["multica"].agents[0]["model"] == "wuji/glm-5.3"


def test_failures_are_recorded_and_redacted(world, monkeypatch):
    c, mu = world["client"], world["multica"]
    mu.fail = True
    monkeypatch.setattr(ah, "FORGEJO_TEAM", "northworld/nobody")
    r = c.post("/agents", json={"name": "nw5", "cpus": 0.5, "memory_mb": 256}, headers=H)
    assert r.status_code == 201  # the container is fine; the other steps say what's wrong
    assert "no team 'nobody'" in ah.state["nw5"]["setup"]["forgejo_team"]["detail"]
    s = wait_step("nw5", "multica_agent", "failed")
    assert "multica: 500" in s["detail"] and "mul-token" not in s["detail"] and "[REDACTED]" in s["detail"]


def test_container_failure_holds_the_later_steps(world, monkeypatch):
    def broken(n):
        raise ValueError("image build failed")
    monkeypatch.setattr(ah, "run", broken)
    r = world["client"].post("/agents", json={"name": "nw6", "cpus": 0.5, "memory_mb": 256}, headers=H)
    assert r.status_code == 502
    st = ah.state["nw6"]["setup"]
    assert st["multica_agent"]["state"] == "waiting" and "nw6" not in ah.workers
    assert st["forgejo_team"]["state"] == "done"  # its Forgejo user exists, so it can join already


def test_steps_off_when_not_configured(world, monkeypatch):
    monkeypatch.setattr(ah, "FORGEJO_TEAM", "")
    monkeypatch.setattr(ah, "MULTICA_WORKSPACE", "")
    body = world["client"].post("/agents", json={"name": "nw7", "cpus": 0.5, "memory_mb": 256}, headers=H).json()
    assert steps(body) == {"rookery": "done"} and body["setup"]["complete"] and body["multica_agent"] is None
    assert not world["multica"].calls and not world["forgejo"].members


def test_ui_shows_the_steps_and_repair(world):
    ui = TestClient(ah.app, base_url="https://testserver")
    ui.post("/ui/login", data={"token": "t" * 32})
    new = ui.get("/ui/new").text
    assert "<h1>Add agent</h1>" in new and "<code>northworld/agents</code>" in new
    assert "workspace <code>northworld</code>" in new
    assert '<option value="claude" selected>Claude Code</option>' in new and "<code>wuji/glm-5.3</code>" in new
    r = ui.post("/ui/new", data={"name": "nw8", "cpus": "0.5", "memory_mb": "256"})
    assert "Agent added." in r.text and "<h2>Setup</h2>" in r.text
    assert "1. Container and credentials" in r.text and "2. Forgejo team northworld/agents" in r.text
    assert "3. Multica agent Nw8" in r.text and "Not set up yet" in r.text
    assert 'href="/ui/agents/nw8/repair"' in r.text
    assert 's-working">working</span> 2 of 3' in ui.get("/ui/").text
    world["multica"].runtimes.append(("agenthost-nw8", "claude"))
    wait_step("nw8", "multica_agent", "done")
    page = ui.get("/ui/agents/nw8").text
    assert "Set up: assign Nw8 an issue in Multica." in page
    assert 'href="/ui/agents/nw8/repair"' not in ui.get("/ui/").text  # complete: no Repair in the list
    assert "redoes any that is missing" in ui.get("/ui/agents/nw8/repair").text
    assert "Setup checked again" in ui.post("/ui/agents/nw8/repair").text


def test_harness_and_model_per_agent(world, monkeypatch):
    """Each agent is added with its own harness and model, by their real names; empty means the defaults."""
    c, mu = world["client"], world["multica"]
    r = c.post("/agents", json={"name": "nw9", "cpus": 0.5, "memory_mb": 256, "harness": "opencode",
                                "model": "wuji/gpt-oss:20b"}, headers=H)
    assert r.status_code == 201, r.text
    assert (r.json()["harness"], r.json()["model"]) == ("opencode", "wuji/gpt-oss:20b")
    mu.runtimes += [("agenthost-nw9", "claude"), ("agenthost-nw9", "opencode")]
    wait_step("nw9", "multica_agent", "done")
    assert mu.agents == [{"id": "ag0", "name": "Nw9", "runtime_id": "rt-agenthost-nw9", "model": "wuji/gpt-oss:20b"}]
    # Only the harness: its default model. Neither: Claude Code (there is a login) and its default.
    v = c.post("/agents", json={"name": "nw10", "cpus": 0.25, "memory_mb": 256, "harness": "claude"}, headers=H).json()
    assert (v["harness"], v["model"]) == ("claude", "claude-sonnet-5-5")
    v = c.post("/agents", json={"name": "nw11", "cpus": 0.25, "memory_mb": 256}, headers=H).json()
    assert (v["harness"], v["model"]) == ("claude", "claude-sonnet-5-5")


def test_harness_refused(world, monkeypatch):
    c = world["client"]
    base = {"name": "nw12", "cpus": 0.5, "memory_mb": 256}
    r = c.post("/agents", json=base | {"harness": "vim"}, headers=H)
    assert r.status_code == 422 and "unknown harness" in r.text and "claude, opencode" in r.text
    assert c.post("/agents", json=base | {"model": "x y"}, headers=H).status_code == 422
    assert c.post("/agents", json=base | {"model": "a" * 200}, headers=H).status_code == 422
    monkeypatch.setattr(ah, "CLAUDE_CODE_OAUTH_TOKEN", "")
    r = c.post("/agents", json=base | {"harness": "claude"}, headers=H)
    assert r.status_code == 422 and "CLAUDE_CODE_OAUTH_TOKEN" in r.text and "nw12" not in ah.state
    ui = TestClient(ah.app, base_url="https://testserver")
    ui.post("/ui/login", data={"token": "t" * 32})
    new = ui.get("/ui/new").text
    assert '<option value="opencode" selected>OpenCode</option>' in new and 'value="claude" disabled' in new


def test_existing_multica_agent_with_another_model_is_kept(world):
    c, mu = world["client"], world["multica"]
    mu.agents.append({"id": "mine", "name": "Nw13", "runtime_id": "rt-x", "model": "claude-opus-5-5"})
    c.post("/agents", json={"name": "nw13", "cpus": 0.5, "memory_mb": 256}, headers=H)
    s = wait_step("nw13", "multica_agent", "done")
    assert "kept, with its own model claude-opus-5-5" in s["detail"] and mu.agents[0]["model"] == "claude-opus-5-5"


def test_older_state_gets_a_harness(world, tmp_path, monkeypatch):
    """Agents saved before harnesses: their old `model` field meant something else and is dropped."""
    ah.STATE.write_text(json.dumps({"old": {"spec": {"name": "old", "env": {}, "cpus": 1, "memory_mb": 512,
                                                     "model": "glm-4.6", "runtime": "opencode"},
                                            "secrets": {}, "forgejo": None, "wuji": None, "last_error": None}}))
    ah.load()
    assert ah.state["old"]["spec"] == {"name": "old", "env": {}, "cpus": 1, "memory_mb": 512,
                                       "harness": "claude", "model": "claude-sonnet-5-5"}


def test_ui_add_with_harness(world):
    ui = TestClient(ah.app, base_url="https://testserver")
    ui.post("/ui/login", data={"token": "t" * 32})
    r = ui.post("/ui/new", data={"name": "nw14", "cpus": "0.5", "memory_mb": "256", "harness": "opencode",
                                 "model": " wuji/glm-5.3 "})
    assert "Agent added." in r.text and "OpenCode · wuji/glm-5.3" in r.text
    assert ah.state["nw14"]["spec"]["model"] == "wuji/glm-5.3"
    assert "OpenCode · wuji/glm-5.3" in ui.get("/ui/").text
    r = ui.post("/ui/new", data={"name": "nw15", "cpus": "0.5", "memory_mb": "256", "harness": "opencode",
                                 "model": "bad model"})
    assert r.status_code == 422 and 'value="bad model"' in r.text
