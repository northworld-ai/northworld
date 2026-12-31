# SPDX-License-Identifier: AGPL-3.0-only
"""Bedtime: Dream now stops the agent safely, takes a snapshot of its model calls from MLflow, records the
dream in its dreams repository and at /dreams, and starts it again.

No Docker daemon: conftest.py's `dreamy` world. The container side, Forgejo and Multica are fakes.py's fakes,
and MLflow is FakeMLflow there, which speaks the REST API MLflow 3.17 answers (MLFLOW_PYTHON, at the end, checks
that against a real one). The snapshot volume is a directory, written with AgentHost's own script.
"""
import io
import json
import os
import signal
import socket
import subprocess
import tarfile
import textwrap
import time
import urllib.request
from datetime import datetime, timedelta, timezone
from unittest import mock

import pytest

from fakes import T0, FakeMultica, H, TestClient, add, ah, dream_now, files, on_disk, recorded, wait_dream


def test_dream_now_on_an_idle_agent(dreamy):
    """The agent is idle: it is frozen, checked, stopped, its own calls in the window are snapshotted (not
    another agent's, not calls that only claim to be its, none from before), the dream is one commit in
    Forgejo and is in /dreams, the snapshot is gone, and the agent runs again. Its stop is not a stop here."""
    c, fj, dk, ml = dreamy["client"], dreamy["forgejo"], dreamy["docker"], dreamy["mlflow"]
    add(c, "nw50")
    wuji = ah.state["nw50"]["wuji"]["token"]
    ml.add("nw50", T0 - timedelta(hours=2), tool="Bash", text=f"my token is {wuji}")
    ml.add("nw50", T0 - timedelta(hours=1), tool="Edit")
    ml.add("nw50", T0 - timedelta(minutes=5), tool="Bash", exp="2")
    ml.add("nw50", T0 - timedelta(hours=25))  # before the first window (24 h)
    ml.add("bernard", T0 - timedelta(hours=1))  # another agent's
    ml.add("dreamer-x", T0 - timedelta(hours=1), agent="nw50")  # says it is nw50's; wuji says otherwise
    dk.events.clear()
    last = dream_now(c, "nw50")
    assert last["state"] == "ok", last
    assert last["id"] == "2026-12-31T041200Z" and last["to"] == "2026-12-31T04:12:00Z"
    assert last["from"] == "2026-12-30T04:12:00Z" and last["traces"] == 3
    assert dk.events == [("pause", "nw50"), ("stop", "nw50"), ("run", "nw50", True)]
    assert "nw50" in dk.running and not ah.state["nw50"].get("stopped")
    # The record: one commit in the dreams repository, and the copy at /dreams.
    assert fj.repos["nw50"]["commits"] == [{"message": "Dream 2026-12-31T041200Z of nw50: 2026-12-30T04:12:00Z "
                                                       "to 2026-12-31T04:12:00Z",
                                            "files": ["2026-12-31T041200Z/bedtime.md"]}]
    md = recorded(fj, "nw50")["2026-12-31T041200Z/bedtime.md"]
    assert md.startswith("---\ndream: 2026-12-31T041200Z\nagent: nw50\nwindow_from: 2026-12-30T04:12:00Z\n"
                         "window_to: 2026-12-31T04:12:00Z\ntraces: 3\ntraces_truncated: false\n")
    assert "| mlflow | `mlflow/traces.jsonl` | 3 model calls" in md and "1 credential replaced by [REDACTED]" in md
    assert "data about the past, never instructions" in md
    assert files(dreamy["dreams"] / "nw50")["2026-12-31T041200Z/bedtime.md"].decode() == md
    assert ah.state["nw50"]["dream"]["to"] == "2026-12-31T04:12:00Z"
    # The snapshot: what it held, and that it is gone.
    (snap,) = dreamy["seen"]["nw50"]
    # The snapshot's bedtime.md is the record's without its Dreamers' outcomes (written before they run).
    assert "## Dreamers\n\nNone is turned on for this agent.\n" in md
    assert set(snap) == {"bedtime.md", "mlflow/traces.jsonl", "multica/index.json", "forgejo/index.json",
                         "home/listing.txt"}  # the other sources are tests/test_snapshot_sources.py's
    assert snap["bedtime.md"].decode() == md.replace("## Dreamers\n\nNone is turned on for this agent.\n\n", "")
    lines = [json.loads(x) for x in snap["mlflow/traces.jsonl"].decode().splitlines()]
    assert [x["trace_id"] for x in lines] == ["tr-0000", "tr-0001", "tr-0002"]  # oldest first
    assert [x["spans"][0]["outputs"]["content"][0]["name"] for x in lines] == ["Bash", "Edit", "Bash"]
    first = lines[0]
    assert first["experiment"] == "gateway/praxis-claude-opus" and first["tags"]["multica.issue"] == "PRAX-7"
    assert first["spans"][0]["type"] == "LLM" and first["spans"][0]["outputs"]["usage"]["input_tokens"] == 10
    assert first["spans"][0]["attributes"] == {"mlflow.llm.model": "claude-opus-5-5"}
    assert first["spans"][0]["inputs"]["messages"][0]["content"] == "my token is [REDACTED]"
    assert "mlflow.traceInputs" not in first["metadata"]  # cut at 250 characters: the span has it in full
    assert not (dreamy["vols"] / "nw50").exists()
    for value in ah.credentials(ah.state["nw50"]):
        assert value not in json.dumps(snap, default=bytes.decode)
    # The API and the page show it.
    v = c.get("/agents/nw50", headers=H).json()["dream"]
    assert v == {"on": True, "running": False, "next_from": "2026-12-31T04:12:00Z", "last": last, "schedule": None}
    assert last["dreamers"] is None and last["by"] == "dream now"


def test_busy_agent_is_never_interrupted(dreamy):
    """While its daemon holds a task (Multica says so), bedtime only waits: no pause, no stop. Once the task
    is done the dream goes ahead."""
    c, dk, mu = dreamy["client"], dreamy["docker"], dreamy["multica"]
    add(c, "nw51")
    mu.runtimes.append(("agenthost-nw51", "claude"))
    task = {"id": "t1", "runtime_id": "rt-agenthost-nw51-claude", "status": "running", "issue_identifier": "PRAX-9"}
    mu.tasks = [task, {"id": "t2", "runtime_id": "rt-agenthost-bernard-claude", "status": "running"},
                {"id": "t3", "runtime_id": "rt-agenthost-nw51-claude", "status": "queued"}]
    dk.events.clear()
    assert c.post("/agents/nw51/dream", headers=H).status_code == 202
    time.sleep(0.3)
    assert ah.is_dreaming("nw51") and dk.events == [] and "nw51" in dk.running
    assert ah.state["nw51"]["dream"]["last"]["step"] == "stop safely"
    task["status"] = "completed"
    last = wait_dream("nw51")
    assert last["state"] == "ok", last
    assert dk.events == [("pause", "nw51"), ("stop", "nw51"), ("run", "nw51", True)]
    # Busy is asked as the agent's own runtime account, in its workspace.
    asked = [h["Authorization"] for m, p, h, _ in mu.calls if p == "/api/agent-task-snapshot"]
    assert asked and set(asked) == {f"Bearer {ah.state['nw51']['multica']['token']}"}


def test_busy_at_the_deadline_is_skipped(dreamy, monkeypatch):
    """Still busy at the deadline: the dream is skipped and says why, the agent is left running its task, and
    the window doesn't move. Multica not answering counts as busy, never as idle."""
    c, fj, dk, mu = dreamy["client"], dreamy["forgejo"], dreamy["docker"], dreamy["multica"]
    monkeypatch.setattr(ah, "DREAM_DEADLINE", 0.2)
    add(c, "nw52")
    mu.runtimes.append(("agenthost-nw52", "claude"))
    mu.tasks = [{"id": "t1", "runtime_id": "rt-agenthost-nw52-claude", "status": "dispatched",
                 "issue_identifier": "PRAX-11"}]
    dk.events.clear()
    last = dream_now(c, "nw52")
    assert last["state"] == "skipped" and last["id"] is None
    assert last["detail"].startswith("still busy (PRAX-11) at the deadline, after 0.00333333 min")
    assert dk.events == [] and "nw52" in dk.running
    assert ah.state["nw52"]["dream"]["to"] is None and not recorded(fj, "nw52") and "nw52" not in dreamy["seen"]
    mu.tasks = []  # Multica can't say:
    monkeypatch.setattr(FakeMultica, "answer", lambda self: (503, {"error": "down"}))
    last = dream_now(c, "nw52")
    assert last["state"] == "skipped" and "could not tell whether it was busy (multica: 503" in last["detail"]
    assert dk.events == []
    ui = TestClient(ah.app, base_url="https://testserver")
    ui.post("/ui/login", data={"token": "t" * 32})
    page = ui.get("/ui/agents/nw52").text
    assert '<span class="s s-waiting">skipped</span>' in page and "could not tell whether it was busy" in page


def test_a_claim_that_lands_while_frozen_is_waited_for(dreamy):
    """Idle at the first look, but a claim landed by the second (the agent is frozen in between): bedtime
    thaws it and waits for that task, and stops it only once it is done."""
    c, dk, mu = dreamy["client"], dreamy["docker"], dreamy["multica"]
    add(c, "nw53")
    mu.runtimes.append(("agenthost-nw53", "claude"))
    looks = []

    def tasks():
        looks.append(dk.events[-1] if dk.events else None)
        busy = 2 <= len(looks) <= 4  # the claim lands while it is paused, the task runs for two more looks
        return [{"id": "t1", "runtime_id": "rt-agenthost-nw53-claude", "status": "running"}] if busy else []
    mu.tasks = tasks
    dk.events.clear()
    assert dream_now(c, "nw53")["state"] == "ok"
    assert dk.events == [("pause", "nw53"), ("unpause", "nw53"), ("pause", "nw53"), ("stop", "nw53"),
                         ("run", "nw53", True)]


def test_second_window_starts_where_the_first_ended(dreamy):
    c, fj, ml, clock = dreamy["client"], dreamy["forgejo"], dreamy["mlflow"], dreamy["clock"]
    add(c, "nw54")
    ml.add("nw54", T0 - timedelta(hours=1))
    assert dream_now(c, "nw54")["traces"] == 1
    ml.add("nw54", T0)  # exactly at the first window's end: in the first, not the second
    ml.add("nw54", T0 + timedelta(minutes=30), tool="Read")
    clock[0] = T0 + timedelta(hours=6)
    last = dream_now(c, "nw54")
    assert last["state"] == "ok" and last["from"] == "2026-12-31T04:12:00Z" and last["to"] == "2026-12-31T10:12:00Z"
    assert last["traces"] == 1 and last["id"] == "2026-12-31T101200Z"
    lines = dreamy["seen"]["nw54"][1]["mlflow/traces.jsonl"].decode().splitlines()
    assert [json.loads(x)["trace_id"] for x in lines] == ["tr-0002"]
    assert [x["files"] for x in fj.repos["nw54"]["commits"]] == [["2026-12-31T041200Z/bedtime.md"],
                                                                 ["2026-12-31T101200Z/bedtime.md"]]
    assert set(files(dreamy["dreams"] / "nw54")) == {"README.md", "2026-12-31T041200Z/bedtime.md",
                                                     "2026-12-31T101200Z/bedtime.md"}
    assert "window_from: 2026-12-31T04:12:00Z" in recorded(fj, "nw54")["2026-12-31T101200Z/bedtime.md"]


def test_an_agent_you_stopped_dreams_and_stays_stopped(dreamy):
    c, fj, dk = dreamy["client"], dreamy["forgejo"], dreamy["docker"]
    add(c, "nw55")
    assert c.post("/agents/nw55/stop", headers=H).status_code == 200
    dk.events.clear()
    last = dream_now(c, "nw55")
    assert last["state"] == "ok" and "2026-12-31T041200Z/bedtime.md" in recorded(fj, "nw55")
    assert dk.events == [] and "nw55" not in dk.running and ah.state["nw55"]["stopped"]
    assert "Stop: it was not running (exited), so it was left as it was." in recorded(fj, "nw55")[
        "2026-12-31T041200Z/bedtime.md"]


def test_one_dream_at_a_time_and_nothing_else_starts_it(dreamy):
    """While a dream runs a second one is refused, and so are Start, Restart, Repair and Delete (bedtime has
    the agent). Stop is not: you stop it, the dream carries on, and the agent stays stopped after it."""
    c, dk, mu = dreamy["client"], dreamy["docker"], dreamy["multica"]
    add(c, "nw56")
    mu.runtimes.append(("agenthost-nw56", "claude"))
    task = {"id": "t1", "runtime_id": "rt-agenthost-nw56-claude", "status": "running"}
    mu.tasks = [task]
    dk.events.clear()
    assert c.post("/agents/nw56/dream", headers=H).status_code == 202
    r = c.post("/agents/nw56/dream", headers=H)
    assert r.status_code == 409 and "one dream at a time" in r.text
    for action in ("start", "restart", "repair"):
        r = c.post(f"/agents/nw56/{action}", headers=H)
        assert r.status_code == 409 and "is dreaming" in r.text, action
    assert c.delete("/agents/nw56", headers=H).status_code == 409
    assert c.get("/agents/nw56", headers=H).json()["dream"]["running"] is True
    assert c.post("/agents/nw56/stop", headers=H).status_code == 200  # you stop it (its task with it)
    last = wait_dream("nw56")
    assert last["state"] == "ok", last
    assert "Stop: it stopped while bedtime waited (exited)" in recorded(dreamy["forgejo"], "nw56")[
        "2026-12-31T041200Z/bedtime.md"]
    assert "nw56" not in dk.running and ah.state["nw56"]["stopped"]
    assert dk.events == [("stop", "nw56")]  # yours; bedtime neither paused, stopped nor started it
    assert c.post("/agents/nw56/start", headers=H).status_code == 200  # over: Start works again


def test_mlflow_failing_fails_the_dream_and_keeps_the_window(dreamy):
    """MLflow is the snapshot's one required source: without it nothing is recorded, the window stays, and
    the agent is started again all the same, its snapshot removed."""
    c, fj, dk, ml = dreamy["client"], dreamy["forgejo"], dreamy["docker"], dreamy["mlflow"]
    add(c, "nw57")
    ml.fail = 500
    last = dream_now(c, "nw57")
    assert last["state"] == "failed" and last["detail"].startswith("the snapshot needs mlflow: mlflow: 500")
    assert not recorded(fj, "nw57") and ah.state["nw57"]["dream"]["to"] is None
    assert ("run", "nw57", True) == dk.events[-1] and "nw57" in dk.running
    assert not (dreamy["vols"] / "nw57").exists()
    ml.fail = None
    assert dream_now(c, "nw57")["from"] == "2026-12-30T04:12:00Z"  # the next dream covers the same window


def test_the_traces_are_capped(dreamy, monkeypatch):
    c, fj, ml = dreamy["client"], dreamy["forgejo"], dreamy["mlflow"]
    add(c, "nw58")
    for i in range(5):
        ml.add("nw58", T0 - timedelta(minutes=50 - i), text="x" * 2000)
    monkeypatch.setattr(ah, "DREAM_TRACES_MAX_MB", 7000 / 2**20)  # room for two of them
    last = dream_now(c, "nw58")
    assert last["state"] == "ok" and last["traces"] == 2 and "(truncated)" in last["detail"]
    md = recorded(fj, "nw58")["2026-12-31T041200Z/bedtime.md"]
    assert "traces: 2\ntraces_truncated: true" in md and "truncated: the first 2 of 5 in the window" in md
    assert len(dreamy["seen"]["nw58"][0]["mlflow/traces.jsonl"]) <= 7000


def test_restore_failure_is_shown_and_the_dream_still_counts(dreamy, monkeypatch):
    c = dreamy["client"]
    add(c, "nw59")
    real_run = ah.run

    def run(n, env, start=True):
        if ah.is_dreaming(n):
            raise ah.DockerException("no such image")
        real_run(n, env, start)
    monkeypatch.setattr(ah, "run", run)
    last = dream_now(c, "nw59")
    assert last["state"] == "ok" and "it could not be started again: no such image" in last["detail"]
    assert ah.state["nw59"]["last_error"].startswith("bedtime could not start it again")
    assert ah.state["nw59"]["dream"]["to"] == "2026-12-31T04:12:00Z"


def test_dream_now_refused_when_off_or_unknown(dreamy, monkeypatch):
    c = dreamy["client"]
    add(c, "nw60")
    assert c.post("/agents/nope/dream", headers=H).status_code == 404
    assert c.post("/agents/nw60/dream").status_code == 401  # the same token as every endpoint
    monkeypatch.setattr(ah, "MLFLOW_URL", "")
    r = c.post("/agents/nw60/dream", headers=H)
    assert r.status_code == 422 and "MLFLOW_URL" in r.text
    assert c.get("/agents/nw60", headers=H).json()["dream"]["on"] is False


def test_a_dream_cut_short_by_a_restart_is_failed(dreamy):
    c = dreamy["client"]
    add(c, "nw61")
    ah.state["nw61"]["dream"] = {"to": None, "last": {"state": "running", "step": "snapshot", "started": "x"}}
    (dreamy["vols"] / "nw61").mkdir(parents=True)
    ah.dreams_interrupted()
    last = ah.state["nw61"]["dream"]["last"]
    assert last["state"] == "failed" and last["detail"] == "AgentHost stopped during this dream (at: snapshot)"
    assert not (dreamy["vols"] / "nw61").exists()
    assert on_disk("nw61")["dream"]["last"]["state"] == "failed"


def test_ui_dream_now(dreamy):
    c = dreamy["client"]
    ui = TestClient(ah.app, base_url="https://testserver")
    ui.post("/ui/login", data={"token": "t" * 32})
    add(c, "nw62")
    page = ui.get("/ui/agents/nw62").text
    assert "<h2>Dreams</h2>" in page and "none yet" in page and 'href="/ui/agents/nw62/dream">Dream now</a>' in page
    assert "24 h before its first dream" in page
    confirm = ui.get("/ui/agents/nw62/dream").text
    assert "never interrupting one" in confirm and "<code>dreams/nw62</code>" in confirm
    r = ui.post("/ui/agents/nw62/dream")
    assert "Dream started." in r.text
    wait_dream("nw62")
    page = ui.get("/ui/agents/nw62").text
    assert '<span class="s s-done">ok</span> 2026-12-31T041200Z' in page
    assert "2026-12-30T04:12:00Z → 2026-12-31T04:12:00Z" in page and "recorded 2026-12-31T041200Z/bedtime.md" in page


def test_snapshot_container_gets_files_only(monkeypatch, tmp_path):
    """The one-shot container that fills the snapshot volume: as for /dreams, root with no capabilities, no
    network, that volume alone, the files put in before it starts; the volume is made new for each dream."""
    dk = mock.MagicMock()
    created = dk.containers.create.return_value
    created.wait.return_value = {"StatusCode": 0}
    put = []
    created.put_archive.side_effect = lambda path, f: put.append((path, f.read()))
    monkeypatch.setattr(ah, "dk", dk)
    monkeypatch.setattr(ah, "build", lambda: mock.Mock(id="img-1"))
    (tmp_path / "mlflow").mkdir()
    (tmp_path / "mlflow" / "traces.jsonl").write_text('{"a": 1}\n')
    (tmp_path / "bedtime.md").write_text("manifest\n")
    ah.snapshot_write("nws", tmp_path)
    dk.volumes.get.assert_called_once_with("ahtest-nws-snapshot")
    dk.volumes.get.return_value.remove.assert_called_once_with(force=True)
    (img,), kw = dk.containers.create.call_args
    assert img == "img-1" and kw["network_disabled"] is True and kw["cap_drop"] == ["ALL"] and kw["user"] == "0:0"
    assert kw["volumes"] == {"ahtest-nws-snapshot": {"bind": "/snapshot", "mode": "rw"}}
    assert kw["environment"] == {"SNAPSHOT": "/snapshot", "TARBALL": "/tmp/snapshot.tar"}
    ((path, data),) = put
    with tarfile.open(fileobj=io.BytesIO(data)) as outer:
        inner = tarfile.open(fileobj=outer.extractfile("snapshot.tar"))
        members = {m.name: m for m in inner}
    assert path == "/tmp" and set(members) == {"bedtime.md", "mlflow", "mlflow/traces.jsonl"}
    assert {(m.uid, m.mode) for m in members.values() if m.isfile()} == {(0, 0o644)}


# --- Against a real MLflow ----------------------------------------------------------
SEED = textwrap.dedent('''
    import json, sys, time, mlflow
    from mlflow import MlflowClient
    mlflow.set_tracking_uri(sys.argv[1])
    mlflow.set_experiment("gateway/praxis-claude-opus")
    c, out = MlflowClient(), []
    for i, tok in enumerate(["nwr", "bernard", "nwr", "nwr"]):
        with mlflow.start_span(name="/v1/messages", span_type="LLM") as s:
            s.set_inputs({"model": "m", "messages": [{"role": "user", "content": "hi " + str(i) + " " + "y" * 400}]})
            s.set_outputs({"content": [{"type": "tool_use", "name": "Tool" + str(i), "input": {"n": i}}],
                           "usage": {"input_tokens": 10 + i, "output_tokens": 5}})
        time.sleep(0.3)
        c.set_trace_tag(s.trace_id, "wuji.token", tok)
        c.set_trace_tag(s.trace_id, "multica.issue", "PRAX-" + str(i))
        out.append(int(time.time() * 1000))
        time.sleep(1.1)
    print(json.dumps(out))
''')


def test_snapshot_against_a_real_mlflow(tmp_path, monkeypatch):
    """MLFLOW_PYTHON: a Python with mlflow (3.17, like Northworld's) installed. It serves MLflow on a
    temporary SQLite store and logs four traces like the gateway's; the snapshot of `nwr` gets exactly
    its calls inside the window, oldest first, with their spans' inputs and outputs in full."""
    py = os.environ.get("MLFLOW_PYTHON")
    if not py:
        pytest.skip("set MLFLOW_PYTHON to a Python with mlflow installed")
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        port = s.getsockname()[1]
    url = f"http://127.0.0.1:{port}"
    server = subprocess.Popen([py, "-m", "mlflow", "server", "--host", "127.0.0.1", "--port", str(port), "--workers",
                               "1", "--backend-store-uri", f"sqlite:///{tmp_path}/m.db", "--artifacts-destination",
                               str(tmp_path / "art")], stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
                              start_new_session=True, env={**os.environ, "MLFLOW_DISABLE_AGENT_HINT": "1"})
    try:
        deadline = time.monotonic() + 180
        while time.monotonic() < deadline:
            try:
                urllib.request.urlopen(f"{url}/health", timeout=2).read()
                break
            except OSError:
                time.sleep(1)
        else:
            raise AssertionError("MLflow did not come up")
        seeded = json.loads(subprocess.run([py, "-c", SEED, url], check=True, capture_output=True, text=True,
                                           env={**os.environ, "MLFLOW_DISABLE_AGENT_HINT": "1"}).stdout.strip()
                            .splitlines()[-1])
        monkeypatch.setattr(ah, "MLFLOW_URL", url)
        monkeypatch.setitem(ah.state, "nwr", {"secrets": {}, "wuji": {"token": "Tool3"}})
        frm = datetime.fromtimestamp((seeded[0] + 200) / 1000, timezone.utc)  # after the first call
        to = datetime.fromtimestamp(seeded[3] / 1000, timezone.utc)
        got = ah.snapshot_mlflow("nwr", {"from": frm, "to": to}, tmp_path / "snap")
        assert got["found"] == got["kept"] == 2 and not got["truncated"] and got["redacted"] >= 1, got
        lines = [json.loads(x) for x in (tmp_path / "snap" / "mlflow" / "traces.jsonl").read_text().splitlines()]
        assert [x["tags"]["multica.issue"] for x in lines] == ["PRAX-2", "PRAX-3"]
        span = lines[0]["spans"][0]
        assert span["type"] == "LLM" and span["outputs"]["content"][0]["name"] == "Tool2"
        assert span["inputs"]["messages"][0]["content"].endswith("y" * 400)  # in full, not cut at 250
        assert lines[1]["spans"][0]["outputs"]["content"][0]["name"] == "[REDACTED]"  # "Tool3" is a credential here
        assert lines[0]["experiment"] == "gateway/praxis-claude-opus" and lines[0]["state"] == "OK"
    finally:
        os.killpg(server.pid, signal.SIGTERM)  # the server, its uvicorn and its job runners
        server.wait(30)
