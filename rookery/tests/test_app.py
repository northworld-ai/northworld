# SPDX-License-Identifier: AGPL-3.0-only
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
try:  # agenthost.app connects to Docker as it is imported
    docker.from_env().ping()
except docker.errors.DockerException as e:
    pytest.skip(f"needs a Docker daemon, and none answers: {e}", allow_module_level=True)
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
    assert hc["NetworkMode"] == "ahtest" and hc["RestartPolicy"]["Name"] == "unless-stopped"
    assert not hc["Devices"] and hc["PidMode"] == "" and hc["IpcMode"] == "private"
    mounts = ah.dk.api.inspect_container("ahtest-a1")["Mounts"]
    assert sorted((m["Type"], m["Name"], m["Destination"], m["RW"]) for m in mounts) == [
        ("volume", "ahtest-a1-dreams", "/dreams", False), ("volume", "ahtest-a1-home", "/home/node", True)]
    env = ah.dk.api.inspect_container("ahtest-a1")["Config"]["Env"]
    assert "FOO=bar" in env and "AGENTHOST_NAME=a1" in env
    assert stat.S_IMODE(ah.STATE.stat().st_mode) == 0o600


def test_dreams_copy_is_read_only_even_for_root(client):
    """AgentHost's one-shot container fills the dreams volume; in the agent's container /dreams shows it, and
    root there (what sudo gives the agent) can neither write to it nor remount it writable."""
    import io
    import tarfile
    out = io.BytesIO()
    with tarfile.open(fileobj=out, mode="w") as t:
        for name, data in (("README.md", b"data about the past\n"), ("2026-12-31T041200Z/bedtime.md", b"dream\n")):
            info = tarfile.TarInfo(name)
            info.size, info.mode = len(data), 0o644
            t.addfile(info, io.BytesIO(data))
    ah.dreams_copy("a1", out.getvalue())
    c = ah.dk.containers.get("ahtest-a1")
    r = c.exec_run(["cat", "/dreams/README.md", "/dreams/2026-12-31T041200Z/bedtime.md"])
    assert r.exit_code == 0 and r.output == b"data about the past\ndream\n", r.output
    for cmd in (["touch", "/dreams/x"], ["rm", "/dreams/README.md"], ["mount", "-o", "remount,rw", "/dreams"]):
        r = c.exec_run(cmd, user="0")
        assert r.exit_code != 0, (cmd, r.output)
    assert c.exec_run(["cat", "/dreams/README.md"]).output == b"data about the past\n"
    # A second copy replaces the contents: what the tar doesn't have goes.
    out = io.BytesIO()
    with tarfile.open(fileobj=out, mode="w") as t:
        info = tarfile.TarInfo("README.md")
        info.size = 3
        t.addfile(info, io.BytesIO(b"new"))
    ah.dreams_copy("a1", out.getvalue())
    assert c.exec_run(["find", "/dreams", "-mindepth", "1"]).output.split() == [b"/dreams/README.md"]


def test_bedtime_freezes_stops_snapshots_and_restores(client, monkeypatch, tmp_path):
    """On a real daemon: the safe stop pauses the idle agent and stops it while paused (Docker thaws it to
    deliver the signal); the snapshot volume gets the files, root's and readable to uid 1000, and is gone
    after the wake, which starts the agent again."""
    monkeypatch.setattr(ah, "DREAM_FREEZE", 0)
    monkeypatch.setattr(ah, "claimed_tasks", lambda n: [])  # idle, as Multica would say
    d = {"problems": []}
    ah.bedtime_stop("a1", d)
    c = ah.dk.containers.get("ahtest-a1")
    assert d["was_running"] and d["touched"] and c.status == "exited", (d, c.status)
    (tmp_path / "mlflow").mkdir()
    (tmp_path / "mlflow" / "traces.jsonl").write_text('{"a": 1}\n')
    (tmp_path / "bedtime.md").write_text("manifest\n")
    ah.snapshot_write("a1", tmp_path)
    out = ah.dk.containers.run(ah.IMAGE, entrypoint=["sh", "-c", "cat /s/bedtime.md /s/mlflow/traces.jsonl; "
                                                                 "stat -c '%u %a' /s/bedtime.md"],
                               user="1000:1000", volumes={ah.svname("a1"): {"bind": "/s", "mode": "ro"}},
                               network_disabled=True, remove=True)
    assert out == b'manifest\n{"a": 1}\n0 644\n', out
    ah.bedtime_wake("a1", d)
    with pytest.raises(docker.errors.NotFound):
        ah.dk.volumes.get(ah.svname("a1"))
    c.reload()
    assert c.status == "running" and not ah.state["a1"].get("stopped")


def test_home_listing_names_only_from_a_stopped_agent(client, tmp_path):
    """On a real daemon: the snapshot's home listing (5/7) runs the agent image as uid 1000 on the home volume,
    read-only, with no network, and lists names, sizes and times: the checkout's path, never a file's contents,
    and caches shown but not walked."""
    c = ah.dk.containers.get("ahtest-a1")
    c.exec_run(["sh", "-c", "mkdir -p ~/src/repo/.git ~/node_modules/pkg && echo SECRET-CONTENT > ~/src/repo/app.py "
                            "&& touch ~/node_modules/pkg/index.js ~/src/repo/.git/HEAD"], user="node")
    c.stop(timeout=10)
    try:
        got = ah.snapshot_home("a1", {}, tmp_path)
    finally:
        c.start()
    assert got["lines"] > 3 and not got["truncated"], got
    raw = (tmp_path / "home" / "listing.txt").read_text()
    rows = {r.split("\t")[2]: r for r in raw.splitlines() if not r.startswith("#")}
    assert "src/repo/" in rows and rows["src/repo/app.py"].split("\t")[1] == "15", rows
    assert rows["node_modules/"].endswith("(not listed: caches and dependencies)") and "node_modules/pkg/" not in rows
    assert "src/repo/.git/" in rows and "src/repo/.git/HEAD" not in rows and "SECRET-CONTENT" not in raw


DREAMER_SCRIPT = ('{ echo "uid $$(id -u)"; touch /x 2>/dev/null && echo "root writable" || echo "root read-only"; '
                  'echo "snapshot $$(cat /snapshot/bedtime.md)"; touch /snapshot/x 2>/dev/null && echo "snapshot writable"; '
                  'nslookup helper >/dev/null 2>&1 && echo "helper resolves"; '
                  'wget -q -T 3 -O /dev/null http://1.1.1.1/ 2>/dev/null && echo "outside reachable" '
                  '|| echo "outside unreachable"; echo "agent $$DREAM_AGENT"; } > /out/dream.md')


def test_a_dreamer_runs_in_the_template(client, tmp_path):
    """On a real daemon: a Dreamer built from its folder runs as uid 1000 on a read-only root, reads the snapshot
    (read-only), finds its helper by name on its own network and nothing outside it; its /out/dream.md comes back,
    and its containers, network and /out volume are gone afterwards."""
    root = tmp_path / "dreamers" / "probe"
    root.mkdir(parents=True)
    (root / "Dockerfile").write_text("FROM busybox:1.36\n")
    (root / "compose.yaml").write_text(json.dumps({  # JSON is YAML
        "x-dreamer": {"timeout": "2m"},
        "services": {"dreamer": {"build": ".", "command": ["sh", "-c", DREAMER_SCRIPT]},
                     "helper": {"image": "busybox:1.36", "command": ["sleep", "120"]}}}))
    dr = ah.parse_dreamer(root)
    snap = tmp_path / "snap"
    snap.mkdir()
    (snap / "bedtime.md").write_text("manifest\n")
    ah.snapshot_write("a1", snap)
    from datetime import datetime, timezone
    d = {"from": datetime(2026, 12, 30, tzinfo=timezone.utc), "to": datetime(2026, 12, 31, tzinfo=timezone.utc),
         "outputs": {}}
    try:
        r = ah.dream_with("a1", d, dr)
    finally:
        ah.snapshot_remove("a1")
    assert r == {"outcome": "ok", "file": "probe.md"}, r
    assert d["outputs"]["probe"].decode().splitlines() == [
        "uid 1000", "root read-only", "snapshot manifest", "helper resolves", "outside unreachable", "agent a1"]
    flt = {"label": ["ahtest.job=dreamer", "ahtest.name=a1"]}
    assert not ah.dk.containers.list(all=True, filters=flt) and not ah.dk.networks.list(filters=flt)
    assert not ah.dk.volumes.list(filters=flt)


def test_logs_redacted(client):
    import time
    time.sleep(1)
    r = client.get("/agents/a1/logs", headers=H)
    assert r.status_code == 200 and "token=[REDACTED]" in r.text and SECRET not in r.text


def test_heartbeat_open_and_safe(client):
    r = client.get("/heartbeat")  # no Authorization header: the home page shows it
    assert r.status_code == 200, r.text
    body = r.json()
    assert body["agents"] == [{"name": "a1", "status": "running", "error": False}]
    cap = body["capacity"]
    assert cap["agents"] == 1 and cap["max_agents"] == 3 and cap["memory_mb"] == 256
    assert all(set(s) == {"name", "state", "health"} for s in body["services"])
    assert SECRET not in r.text and H["Authorization"] not in r.text  # states only: no secrets, no token
    assert client.get("/heartbeat/", headers=H).status_code == 404  # exactly /heartbeat is open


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
    # Stopped here, it stays stopped when the service starts again; stopped by `docker stop` (the
    # stack stopping its agents), it is started again.
    assert client.post("/agents/a1/stop", headers=H).json()["stopped"] is True
    with TestClient(ah.app) as c2:
        assert c2.get("/agents/a1", headers=H).json()["status"] == "exited"
    assert client.post("/agents/a1/start", headers=H).json()["status"] == "running"
    ah.dk.containers.get("ahtest-a1").stop(timeout=10)
    with TestClient(ah.app) as c2:
        assert c2.get("/agents/a1", headers=H).json()["status"] == "running"
    assert ah.dk.containers.get("ahtest-a1").exec_run("test -e /drift").exit_code == 0  # same container
    # A container an older AgentHost made with restart policy "always" is moved to "unless-stopped".
    ah.dk.containers.get("ahtest-a1").update(restart_policy={"Name": "always"})
    assert client.post("/agents/a1/start", headers=H).status_code == 200
    assert ah.dk.api.inspect_container("ahtest-a1")["HostConfig"]["RestartPolicy"]["Name"] == "unless-stopped"
    ah.dk.containers.get("ahtest-a1").remove(force=True)  # simulate lost container
    ah.state.clear()
    with TestClient(ah.app) as c2:  # service restart: state reloaded, agents started
        r = c2.get("/agents/a1", headers=H)
        assert r.json()["status"] == "running" and r.json()["usage"] is not None


def test_delete(client):
    assert client.delete("/agents/a1", headers=H).status_code == 204
    assert client.get("/agents/a1", headers=H).status_code == 404
    assert not ah.dk.volumes.list(filters={"name": "ahtest-a1-home"})
    assert not ah.dk.volumes.list(filters={"name": "ahtest-a1-dreams"})


class FakeForgejo(BaseHTTPRequestHandler):
    """Just enough of the Forgejo API for forgejo_account(), ssh_key() and forgejo_retire(). The users
    have no tokens to list; `patches` records each admin edit of a user."""
    users: dict = {}
    keys: list = []
    calls: list = []
    patches: list = []

    def _reply(self, code, body=None):
        self.send_response(code)
        self.end_headers()
        self.wfile.write(json.dumps(body).encode() if body is not None else b"")

    def do_GET(self):
        self.calls.append(("GET", self.path, self.headers["Authorization"]))
        path, _, query = self.path.partition("?")
        if path.endswith("/keys"):
            return self._reply(200, list(self.keys) if "page=1" in query else [])
        if path.endswith("/tokens"):
            return self._reply(200, [])
        u = self.users.get(path.rsplit("/", 1)[1])
        self._reply(200, u) if u else self._reply(404, {"message": "not found"})

    def do_POST(self):
        body = json.loads(self.rfile.read(int(self.headers["Content-Length"])))
        self.calls.append(("POST", self.path, self.headers["Authorization"]))
        if self.path == "/api/v1/admin/users":
            self.users[body["username"]] = body
            self._reply(201, body)
        elif self.path.endswith("/keys"):
            self.keys.append({"id": len(self.keys) + 1, "key": body["key"]})
            self._reply(201, self.keys[-1])
        else:
            self._reply(201, {"sha1": "fj-agent-token-xyz"})

    def do_PATCH(self):
        self.patches.append(json.loads(self.rfile.read(int(self.headers["Content-Length"]))))
        self.calls.append(("PATCH", self.path, self.headers["Authorization"]))
        self._reply(200, {})

    def do_DELETE(self):
        self.calls.append(("DELETE", self.path, self.headers["Authorization"]))
        self.keys[:] = [k for k in self.keys if not self.path.endswith(f"/keys/{k['id']}")]
        self._reply(204)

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
        (_, _, a1), (_, _, a2), (_, path, a3), *key_calls = FakeForgejo.calls
        assert a1 == a2 == "token fj-admin-token" and path == "/api/v1/users/ahtest-f1/tokens" and a3.startswith("Basic ")
        # The SSH key pair is made in its home volume; its public key is registered with the admin token.
        assert [(m, p.partition("?")[0]) for m, p, _ in key_calls] == [
            ("GET", "/api/v1/users/ahtest-f1/keys"), ("POST", "/api/v1/admin/users/ahtest-f1/keys")]
        assert all(a == "token fj-admin-token" for _, _, a in key_calls)
        pub = ah.dk.containers.run(ah.IMAGE, entrypoint=["cat", "/home/node/.ssh/id_ed25519.pub"],
                                   volumes={"ahtest-f1-home": {"bind": "/home/node", "mode": "ro"}},
                                   remove=True).decode()
        assert [k["key"] for k in FakeForgejo.keys] == [" ".join(pub.split()[:2])]
        assert "SSH key SHA256:" in r.json()["setup"]["steps"][0]["detail"]
        assert client.post("/agents/f1/restart", headers=H).status_code == 200
        assert len(FakeForgejo.keys) == 1 and len([c for c in FakeForgejo.calls if c[0] == "POST"]) == 3
        env = ah.dk.api.inspect_container("ahtest-f1")["Config"]["Env"]
        assert "FORGEJO_USER=ahtest-f1" in env and "FORGEJO_TOKEN=fj-agent-token-xyz" in env
        assert not any("fj-admin-token" in e for e in env)  # the admin token never reaches an agent
        import time
        time.sleep(1)
        assert "forgejo=[REDACTED]" in client.get("/agents/f1/logs", headers=H).text
        # Delete locks the user (it keeps its history) and takes its key off; recreating reclaims it,
        # and lets it sign in again. A user AgentHost didn't create is refused.
        assert client.delete("/agents/f1", headers=H).status_code == 204
        assert FakeForgejo.keys == [] and FakeForgejo.patches[-1]["prohibit_login"] is True
        n = len(FakeForgejo.calls)
        assert client.post("/agents", json=spec("f1"), headers=H).status_code == 201
        assert [m for m, *_ in FakeForgejo.calls[n:n + 5]] == ["GET", "PATCH", "GET", "GET", "POST"]
        assert FakeForgejo.patches[-1]["prohibit_login"] is False
        assert len(FakeForgejo.keys) == 1  # a new home, a new key
        assert client.delete("/agents/f1", headers=H).status_code == 204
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


@pytest.fixture(autouse=True)
def fake_wuji(monkeypatch):
    """wuji is required, so every test runs against a fake one. Tests that need it unset monkeypatch it away."""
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
    # All agents automatically get wuji tokens and env vars.
    r = client.post("/agents", json=spec("w1"), headers=H)
    assert r.status_code == 201, r.text
    assert "wuji_secret" not in r.text
    (method, path, auth, body), = fake_wuji.calls
    assert (method, path, auth, body) == ("POST", "/tokens", "Bearer wuji-admin-token", {"name": "w1"})
    env = container_env_of("w1")
    assert env["WUJI_URL"] == "http://wuji:8080" and env["WUJI_TOKEN"] == "wuji_secret_id1"
    assert env["ANTHROPIC_BASE_URL"] == "http://wuji:8080/gateway/anthropic"
    assert env["ANTHROPIC_CUSTOM_HEADERS"] == "X-Wuji-Token: wuji_secret_id1\nX-Multica-Agent: w1"
    # No model names: Claude Code's own defaults work, and opencode asks wuji (entrypoint.sh).
    assert not any(k.startswith("ANTHROPIC_") and k.endswith("_MODEL") for k in env)
    assert "WUJI_OPENCODE_MODELS" not in env
    assert env["CLAUDE_CODE_OAUTH_TOKEN"] == "sk-ant-oat01-rookery-login"
    assert not any("wuji-admin-token" in v for v in env.values())  # the admin token never reaches an agent
    assert "wuji_secret" not in client.get("/agents", headers=H).text
    # A restart keeps the same token; delete revokes it.
    assert client.post("/agents/w1/restart", headers=H).status_code == 200
    assert len(fake_wuji.calls) == 1
    assert client.delete("/agents/w1", headers=H).status_code == 204
    assert fake_wuji.calls[-1][:3] == ("DELETE", "/tokens/id1", "Bearer wuji-admin-token")
    assert not fake_wuji.tokens


def test_wuji_not_configured(client, monkeypatch):
    monkeypatch.setattr(ah, "WUJI_URL", "")
    r = client.post("/agents", json=spec("w3"), headers=H)
    assert r.status_code == 422 and "WUJI_URL" in r.text and "w3" not in ah.state


class FakeMultica(BaseHTTPRequestHandler):
    """Just enough of Multica's API to provision a runtime account: one workspace, an
    invitation, a sign-in code (delivered through a stubbed container-log source) and its
    tokens. `pats` records each mint's body; `revoked` the tokens deleted again."""
    calls: list = []
    pats: list = []
    revoked: set = set()
    members: set = set()

    def _reply(self, code, body=None):
        self.send_response(code)
        self.end_headers()
        self.wfile.write(json.dumps(body).encode() if body is not None else b"")

    def _body(self):
        n = int(self.headers.get("Content-Length") or 0)
        return json.loads(self.rfile.read(n)) if n else None

    def _record(self, body=None):
        self.calls.append((self.command, self.path, self.headers["Authorization"], body))

    def do_GET(self):
        self._record()
        if self.path == "/api/workspaces":
            self._reply(200, {"workspaces": [{"id": "ws-1", "slug": "northworld", "name": "Northworld"}]})
        elif self.path == "/api/workspaces/ws-1/invitations":
            self._reply(200, [])
        elif self.path == "/api/agents":
            self._reply(200, {"agents": []})
        elif self.path == "/api/runtimes":
            self._reply(200, {"runtimes": []})
        else:
            self._reply(404, {"error": "fake multica"})

    def do_POST(self):
        body = self._body()
        self._record(body)
        if self.path == "/api/workspaces/ws-1/members":
            if body["email"] in self.members:
                self._reply(409, {"error": "user is already a member"})
            else:
                self.members.add(body["email"])
                self._reply(201, {"id": "inv-1", "invitee_email": body["email"], "status": "pending"})
        elif self.path == "/auth/send-code":
            self._reply(200, {"message": "Verification code sent"})
        elif self.path == "/auth/verify-code":
            assert body["code"] == "654321", body
            self._reply(200, {"token": f"jwt-{body['email']}"})
        elif self.path == "/api/invitations/inv-1/accept":
            self._reply(200, {"user_id": "u", "role": "member"})
        elif self.path == "/api/tokens":
            self.pats.append(body)
            self._reply(201, {"id": f"pat-{len(self.pats)}", "token": f"mul_runtime_{len(self.pats)}"})
        else:
            self._reply(404, {"error": "fake multica"})

    def do_DELETE(self):
        self._record()
        self.revoked.add(self.path.rsplit("/", 1)[1])
        self._reply(204)

    def log_message(self, *a):
        pass


def test_multica_account_per_agent(client, monkeypatch):
    """Each agent's daemon gets its own runtime account's workspace-bound token; AgentHost's
    own token never enters the container, and delete revokes the account's token."""
    srv = ThreadingHTTPServer(("127.0.0.1", 0), FakeMultica)

    class Logs:  # the API container's logs, where Multica prints the sign-in code
        def logs(self, since=None, tail=None):
            return b"[DEV] Verification code for runtime-m1@noreply.multica.example: 654321\n"
    monkeypatch.setattr(ah, "MULTICA_SERVER_URL", "http://multica.example")
    monkeypatch.setattr(ah, "MULTICA_API_URL", f"http://127.0.0.1:{srv.server_port}")
    monkeypatch.setattr(ah, "MULTICA_TOKEN", "mul-rookery-token")
    monkeypatch.setattr(ah, "MULTICA_WORKSPACE", "northworld")
    monkeypatch.setattr(ah, "MULTICA_POLL", 0.05)
    monkeypatch.setattr(ah, "MULTICA_CODE_WAIT", 1.0)
    monkeypatch.setattr(ah, "multica_code_container", lambda: Logs())
    threading.Thread(target=srv.serve_forever, daemon=True).start()
    try:
        r = client.post("/agents", json=spec("m1"), headers=H)
        assert r.status_code == 201, r.text
        body = r.json()
        assert body["multica_account"] == "runtime-m1@noreply.multica.example"
        assert FakeMultica.pats == [{"name": "ahtest-m1", "workspace_id": "ws-1", "expires_in_days": 90}]
        env = container_env_of("m1")
        assert env["MULTICA_SERVER_URL"] == "http://multica.example" and env["MULTICA_TOKEN"] == "mul_runtime_1"
        assert not any("mul-rookery-token" in v for v in env.values())  # AgentHost's token never reaches it
        assert "mul_runtime_1" not in r.text and "mul-rookery-token" not in r.text
        # AgentHost's token does the inviting; the account's own session signs in and mints.
        for method, path, auth, _ in FakeMultica.calls:
            if path.startswith("/api/workspaces"):
                assert auth == "Bearer mul-rookery-token", path
            else:
                assert auth != "Bearer mul-rookery-token", path
        assert client.delete("/agents/m1", headers=H).status_code == 204
        assert FakeMultica.revoked == {"pat-1"}  # revoked before the delete returns
    finally:
        srv.shutdown()
        FakeMultica.calls, FakeMultica.pats, FakeMultica.revoked, FakeMultica.members = [], [], [], set()


def test_wuji_unreachable(client, fake_wuji, monkeypatch):
    monkeypatch.setattr(ah, "WUJI_URL", "http://127.0.0.1:9")
    r = client.post("/agents", json=spec("w4"), headers=H)
    assert r.status_code == 502 and "wuji: cannot reach" in r.text
    assert ah.state["w4"]["wuji"] is None
    client.delete("/agents/w4", headers=H)


@pytest.mark.parametrize("bad", [
    {"env": {"ANTHROPIC_BASE_URL": "https://ollama.com"}},
    {"secrets": {"CLAUDE_CODE_OAUTH_TOKEN": "x"}},
    {"secrets": {"ANTHROPIC_API_KEY": "x"}},
    {"secrets": {"WUJI_TOKEN": "x"}}, {"env": {"WUJI_URL": "x"}},
])
def test_wuji_spec_refused(bad):
    with pytest.raises(ValueError):
        ah.Spec(name="x", **bad)


def test_wuji_spec_allowed():
    ah.Spec(name="x", env={"ANTHROPIC_MODEL": "claude-opus-5-5"})


# --- Browser UI ---------------------------------------------------------------
def test_ui_auth(client):
    ui = TestClient(ah.app, base_url="https://testserver")
    assert ui.get("/ui/", follow_redirects=False).headers["location"] == "/ui/login"
    assert ui.get("/ui/agents/x/delete", follow_redirects=False).status_code == 303
    assert ui.post("/ui/login", data={"token": "nope"}).status_code == 401
    ui.cookies.set("agenthost_session", "9999999999.forged", path="/ui")
    assert ui.get("/ui/", follow_redirects=False).status_code == 303  # forged cookie
    assert ui.get("/agents").status_code == 401  # a UI session is not an API credential


def test_ui_bearer(client):
    """A proxy holding the token signs its user in: the API's bearer header works for the UI too."""
    ui = TestClient(ah.app, base_url="http://rookery.northworld.internal")
    page = ui.get("/ui/", headers=H, follow_redirects=False)
    assert page.status_code == 200 and "<h1>Agents</h1>" in page.text
    assert "Log out" not in page.text  # it would sign you straight back in
    assert ui.get("/ui/", headers={"Authorization": "Bearer nope"}, follow_redirects=False).status_code == 303
    assert ui.get("/ui/", headers={"Authorization": "t" * 32}, follow_redirects=False).status_code == 303
    # Still refused from another origin, even with the header.
    r = ui.post("/ui/images/rebuild", headers={**H, "Origin": "http://evil.example"}, follow_redirects=False)
    assert r.status_code == 403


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
    assert r.status_code == 200 and "Agent added." in r.text and "running" in r.text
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


from agenthost import web  # noqa: E402


@pytest.mark.parametrize("name", ["OPENAI_API_KEY", "GH_TOKEN", "AWS_SECRET", "DB_PASSWORD", "PASSWORD_FILE"])
def test_secret_names_refused_in_env(client, name):
    ui = TestClient(ah.app, base_url="https://testserver")
    ui.post("/ui/login", data={"token": "t" * 32})
    r = ui.post("/ui/new", data={"name": "s1", "cpus": "0.5", "memory_mb": "256", "env": f"{name}={SECRET}"})
    assert r.status_code == 422 and "Put this under Credentials" in r.text and SECRET not in r.text
    r = client.post("/agents", json=spec(env={name: "x"}), headers=H)  # the API refuses it too
    assert r.status_code == 422 and "put it under secrets" in r.text
    ah.Spec(name="x", secrets={name: "x"})  # fine as a secret


def test_secret_like_names_still_allowed_in_env():
    ah.Spec(name="x", env={"MAX_THINKING_TOKENS": "1", "CLAUDE_CODE_MAX_OUTPUT_TOKENS": "2", "KEYBOARD": "us"})


def test_ui_wuji(client, fake_wuji):
    ui = TestClient(ah.app, base_url="https://testserver")
    ui.post("/ui/login", data={"token": "t" * 32})
    page = ui.get("/ui/new").text
    assert "wuji" in page and "not configured" not in page
    r = ui.post("/ui/new", data={"name": "pw", "cpus": "0.5", "memory_mb": "256"})
    assert "Agent added." in r.text and "wuji → MLflow" in r.text and "wuji_secret" not in r.text
    assert container_env_of("pw")["WUJI_TOKEN"].startswith("wuji_secret_")
    assert ui.post("/ui/agents/pw/delete", data={"confirm": "pw"}).status_code == 200
    assert fake_wuji.calls[-1][0] == "DELETE"


def test_parse_kv():
    assert web.parse_kv("A=1\n\n B = x=y\n", "Environment") == {"A": "1", "B": " x=y"}
    with pytest.raises(ValueError, match="line 1: expected NAME=value"):
        web.parse_kv("nope", "Environment")


def test_ui_new_has_no_provider_choice(client):
    ui = TestClient(ah.app, base_url="https://testserver")
    ui.post("/ui/login", data={"token": "t" * 32})
    page = ui.get("/ui/new").text
    assert "provider" not in page.lower() and "<script" not in page
    assert 'name="secrets"' in page
