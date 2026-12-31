# SPDX-License-Identifier: AGPL-3.0-only
"""The fixtures the Rookery's tests share, each built on the one before: world (AgentHost with every setup
step on, against fake Forgejo and Multica, the container side stubbed), dreamy (and MLflow, a clock, the
snapshot volume), dreamers (and a dreamers folder, Docker for Dreamer runs) and modelled (and wuji). wuji is
the real one, in process. The fakes and helpers are fakes.py's."""
import shutil
import subprocess
import sys
import tempfile

import pytest

pytest.register_assert_rewrite("fakes")
from fakes import (T0, CountingSecrets, FakeCodeSource, FakeDocker, FakeDreamerDocker, FakeForgejo,  # noqa: E402
                   FakeMLflow, FakeMultica, TestClient, Wuji, ah, copies, files, homes, serve, wuji_tokens)


@pytest.fixture
def world(monkeypatch, tmp_path):
    """A configured AgentHost with every step on: fake Forgejo and Multica, stubbed container side. The
    agents' own wuji tokens are stubbed too (wuji_token, wuji_revoke); modelled brings wuji itself."""
    FakeForgejo.reset()
    FakeMultica.reset()
    fj, mu = serve(FakeForgejo), serve(FakeMultica)
    docker_ = FakeDocker()
    saved = dict(ah.state)
    ah.state.clear()
    for k, v in dict(STATE=tmp_path / "agents.json", FORGEJO_URL=f"http://127.0.0.1:{fj.server_port}",
                     FORGEJO_ADMIN_TOKEN="fj-admin-token", FORGEJO_TEAM="northworld/agents",
                     FORGEJO_TEAM_TOKEN="fj-team-token", FORGEJO_DREAMS_ORG="dreams",
                     FORGEJO_DREAMS_TOKEN=FakeForgejo.DREAMS_TOKEN, MULTICA_TOKEN="mul-token",
                     MULTICA_SERVER_URL="http://multica.example", MULTICA_API_URL=f"http://127.0.0.1:{mu.server_port}",
                     MULTICA_WORKSPACE="northworld", MULTICA_POLL=0.05, MULTICA_RUNTIME_WAIT=10.0,
                     MULTICA_CODE_WAIT=0.5,
                     WUJI_URL="http://wuji", WUJI_ADMIN_TOKEN="wuji-admin",
                     run=docker_.run, container=docker_.container,
                     wuji_token=lambda n: {"id": f"w-{n}", "token": f"wuji-{n}"}, wuji_revoke=lambda n, a: None,
                     home_pubkey=homes(tmp_path), dreams_copy=copies(tmp_path),
                     ).items():
        monkeypatch.setattr(ah, k, v)
    monkeypatch.setitem(ah.AGENT_SECRETS, "CLAUDE_CODE_OAUTH_TOKEN", "sk-ant-login")
    monkeypatch.setattr(ah, "multica_code_container", lambda: FakeCodeSource())
    ah.workers.clear()
    yield {"forgejo": FakeForgejo, "multica": FakeMultica, "running": docker_.running, "docker": docker_,
           "client": TestClient(ah.app),
           "homes": tmp_path / "homes", "dreams": tmp_path / "dreams"}
    for t in list(ah.workers.values()):
        ah.state.clear()  # stops the step-3 threads at their next look
        t.join(5)
    ah.state.clear()
    ah.state.update(saved)
    fj.shutdown()
    mu.shutdown()


@pytest.fixture
def dreamy(world, monkeypatch, tmp_path):
    """`world`, with MLflow, fast bedtime timings, a clock AgentHost reads `now` from, and the snapshot
    volume as a directory. `seen` keeps each snapshot's files as they were before bedtime removed them."""
    FakeMLflow.reset()
    ml = serve(FakeMLflow)
    clock = [T0]
    seen, vols = {}, tmp_path / "snapshots"

    def snapshot_write(n, root):
        vol = vols / n
        shutil.rmtree(vol, ignore_errors=True)
        vol.mkdir(parents=True)
        with tempfile.NamedTemporaryFile() as f:
            ah.snapshot_tar(root, f)
            f.flush()
            subprocess.run(["sh", "-c", ah.SNAPSHOT_SCRIPT], check=True, capture_output=True,
                           env={"SNAPSHOT": str(vol), "TARBALL": f.name, "PATH": "/usr/bin:/bin"})
        seen.setdefault(n, []).append(files(vol))

    def snapshot_remove(n):
        shutil.rmtree(vols / n, ignore_errors=True)

    def home_listing_raw(n):  # AgentHost's own listing script, on the directory standing in for the home volume
        home = tmp_path / "homes" / n
        if not home.is_dir():
            raise ValueError(f"the agent has no home volume (ahtest-{n}-home)")
        return subprocess.run([sys.executable, "-I", "-c", ah.LISTING_SCRIPT], check=True, capture_output=True,
                              env={**ah.listing_env(str(home)), "PATH": "/usr/bin:/bin"}).stdout

    for k, v in dict(MLFLOW_URL=f"http://127.0.0.1:{ml.server_port}", DREAM_SETTLE=0, DREAM_FREEZE=0,
                     DREAM_POLL=0.01, DREAM_DEADLINE=30.0, now=lambda: clock[0],
                     snapshot_write=snapshot_write, snapshot_remove=snapshot_remove,
                     home_listing_raw=home_listing_raw).items():
        monkeypatch.setattr(ah, k, v)
    ah.dreaming.clear()
    yield {**world, "mlflow": FakeMLflow, "clock": clock, "seen": seen, "vols": vols, "world_tmp": tmp_path}
    for t in list(ah.dreaming.values()):
        t.join(10)
    ml.shutdown()


@pytest.fixture
def dreamers(dreamy, tmp_path, monkeypatch):
    """dreamy, with a dreamers folder, FakeDreamerDocker, and /out's one-shot preparation recorded."""
    root = tmp_path / "dreamers"
    root.mkdir()
    parts = {}
    fake = FakeDreamerDocker(parts)
    prepared = []
    monkeypatch.setattr(ah, "DREAMERS_DIR", root)
    monkeypatch.setattr(ah, "dk", fake)
    monkeypatch.setattr(ah, "volume_job", lambda n, job, volume, mount, script, env, tarball, size, labels=None:
                        prepared.append((job, volume, mount, script, env, tarball, labels)))
    ah.dreamer_registry.clear()
    ah.dreamer_tokens.clear()
    ah.dreamer_token_trouble.clear()
    yield {**dreamy, "root": root, "parts": parts, "fake": fake, "prepared": prepared}
    ah.dreamer_registry.clear()
    ah.dreamer_tokens.clear()
    ah.dreamer_token_trouble.clear()


@pytest.fixture
def wuji(monkeypatch):
    """wuji itself (fakes.Wuji), with its tokens counted (id1 and wuji_secret1, then id2 ...), and AgentHost
    pointed at it with its admin token: WUJI_URL at its gateway, WUJI_ADMIN_URL at its token admin API."""
    monkeypatch.setattr(wuji_tokens, "secrets", CountingSecrets())
    w = Wuji()
    monkeypatch.setattr(ah, "WUJI_URL", w.url)
    monkeypatch.setattr(ah, "WUJI_ADMIN_URL", w.admin_url)
    monkeypatch.setattr(ah, "WUJI_ADMIN_TOKEN", w.ADMIN)
    yield w
    w.stop()


@pytest.fixture
def modelled(dreamers, wuji, monkeypatch):
    """`dreamers`, with wuji for the model Dreamers' tokens (agents' own tokens stay stubbed, as in world)."""
    monkeypatch.setattr(ah, "WUJI_AGENT_URL", "http://wuji.agents:8080")
    yield {**dreamers, "wuji": wuji}
