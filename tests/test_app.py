"""Integration tests against the local Docker daemon (uses the 'ahtest' prefix)."""
import os
import stat
from pathlib import Path

import pytest

os.environ.update(AGENTHOST_TOKEN="t" * 32, AGENTHOST_PREFIX="ahtest", AGENTHOST_MAX_AGENTS="3",
                  AGENTHOST_MAX_CPUS="1", AGENTHOST_MAX_MEMORY_MB="512",
                  AGENTHOST_TOTAL_CPUS="1.2", AGENTHOST_TOTAL_MEMORY_MB="1024")
os.environ.setdefault("AGENTHOST_NO_NEW_PRIVILEGES", "true")
docker = pytest.importorskip("docker")
from fastapi.testclient import TestClient  # noqa: E402

from agenthost import app as ah  # noqa: E402

H = {"Authorization": "Bearer " + "t" * 32}
SECRET = "sk-very-secret-value-123"


@pytest.fixture(scope="module")
def client(tmp_path_factory):
    ah.STATE = tmp_path_factory.mktemp("s") / "agents.json"
    ah.IMAGES_DIR = Path(__file__).parent / "image"
    for rt in ah.RUNTIMES:  # force test image
        try:
            ah.dk.images.remove(ah.image(rt), force=True)
        except docker.errors.ImageNotFound:
            pass
    with TestClient(ah.app) as c:
        yield c
    for c_ in ah.dk.containers.list(all=True, filters={"label": "ahtest.managed=true"}):
        c_.remove(force=True)
    for v in ah.dk.volumes.list(filters={"label": "ahtest.managed=true"}):
        v.remove(force=True)


def spec(name="a1", **kw):
    return {"name": name, "runtime": "claude-code", "provider_url": "http://ollama.example:11434",
            "model": "qwen3:8b", "env": {"FOO": "bar"}, "secrets": {"MY_SECRET": SECRET},
            "cpus": 0.5, "memory_mb": 256, **kw}


def test_auth_required(client):
    assert client.get("/agents").status_code == 401
    assert client.get("/agents", headers={"Authorization": "Bearer nope"}).status_code == 401
    assert client.get("/docs", headers=H).status_code == 404


@pytest.mark.parametrize("bad", [
    {"privileged": True}, {"volumes": {"/": "/host"}}, {"runtime": "bash"}, {"name": "../etc"},
    {"env": {"LD_PRELOAD": "x"}}, {"env": {"DOCKER_HOST": "x"}}, {"secrets": {"PATH": "x"}},
    {"cpus": 2}, {"memory_mb": 4096}, {"provider_url": "file:///etc/passwd"},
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
    assert hc["Privileged"] is False and hc["ReadonlyRootfs"] is True and hc["CapDrop"] == ["ALL"]
    assert hc["NanoCpus"] == 500_000_000 and hc["Memory"] == 256 * 2**20 == hc["MemorySwap"]
    assert hc["NetworkMode"] == "ahtest" and hc["RestartPolicy"]["Name"] == "always"
    if ah.NO_NEW_PRIVS:
        assert "no-new-privileges:true" in hc["SecurityOpt"]
    mounts = ah.dk.api.inspect_container("ahtest-a1")["Mounts"]
    assert [(m["Type"], m["Name"], m["Destination"]) for m in mounts] == [("volume", "ahtest-a1-home", "/home/node")]
    env = ah.dk.api.inspect_container("ahtest-a1")["Config"]["Env"]
    assert "ANTHROPIC_BASE_URL=http://ollama.example:11434/" in env and "ANTHROPIC_MODEL=qwen3:8b" in env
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
    assert client.post("/agents/a1/stop", headers=H).json()["status"] == "exited"
    assert client.post("/agents/a1/start", headers=H).json()["status"] == "running"
    assert client.post("/agents/a1/restart", headers=H).json()["status"] == "running"
    ah.dk.containers.get("ahtest-a1").remove(force=True)  # simulate lost container
    ah.state.clear()
    with TestClient(ah.app) as c2:  # service restart: state reloaded, agents started
        r = c2.get("/agents/a1", headers=H)
        assert r.json()["status"] == "running" and r.json()["usage"] is not None


def test_delete(client):
    assert client.delete("/agents/a1", params={"purge": True}, headers=H).status_code == 204
    assert client.get("/agents/a1", headers=H).status_code == 404
    assert not ah.dk.volumes.list(filters={"name": "ahtest-a1-home"})
