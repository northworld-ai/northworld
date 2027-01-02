# SPDX-License-Identifier: AGPL-3.0-only
"""Adding an agent is one operation: container and credentials, Forgejo team, Multica agent, dreams.

These tests need no Docker daemon: the container side is stubbed, and Forgejo and Multica are
small fakes (conftest.py's world, from fakes.py). (test_app.py covers the container side against a real daemon.)
"""
import hashlib
import io
import json
import shutil
import subprocess
import tarfile
import time
import urllib.error
from pathlib import Path
from unittest import mock
from urllib.parse import urlsplit

import pytest

from fakes import Container, H, TestClient, ah, files, on_disk, steps, wait_step
import agenthost
from agenthost import board, forge, web


def test_add_agent_does_every_step(world):
    c, mu = world["client"], world["multica"]
    r = c.post("/agents", json={"name": "nw1", "cpus": 0.5, "memory_mb": 256}, headers=H)
    assert r.status_code == 201, r.text
    body = r.json()
    # 1. container and credentials, 2. the team, at once; 3. waits for the runtime to register.
    assert steps(body) == {"rookery": "done", "forgejo_team": "done", "multica_agent": "working", "dreams": "done"}
    assert body["setup"]["complete"] is False and body["multica_agent"] == "Nw1"
    assert world["forgejo"].members == {"ahtest-nw1"}
    team_calls = [x for x in world["forgejo"].calls if "/teams" in x[1]]
    assert team_calls and all(h["Authorization"] == "token fj-team-token" for _, _, h, _ in team_calls)
    wait_step("nw1", "multica_agent", "working", saying="register its claude runtime")
    # The container's daemon registers its runtimes; the Multica agent follows on its own.
    mu.runtimes += [("agenthost-nw1", "codex"), ("agenthost-nw1", "claude"), ("agenthost-other", "claude")]
    s = wait_step("nw1", "multica_agent", "done")
    assert "created: claude, claude-sonnet-5-5" in s["detail"]
    # Created by the runtime account, which owns the (private) runtime, and public to the workspace.
    # Its instructions say how to open a pull request here: Forgejo's API, not GitHub's gh.
    assert mu.agents == [{"id": "ag0", "name": "Nw1", "runtime_id": "rt-agenthost-nw1-claude",
                          "model": "claude-sonnet-5-5", "permission_mode": "public_to",
                          "instructions": forge.NOTE, "owner_id": "runtime-nw1@noreply.multica.example"}]
    # Its container's runtimes, and no one else's, are shared with the operator alone, and stay private:
    # that is what lets the operator's model picker list their models.
    assert mu.shared == {"rt-agenthost-nw1-codex": ["operator"], "rt-agenthost-nw1-claude": ["operator"]}
    assert {r["visibility"] for r in mu.runtimes_view()} == {"private"}
    # AgentHost's token only invites the runtime account and asks who the operator is; the account's
    # own session signs it up and mints its token, and that token runs step 3 — never AgentHost's token.
    for method, path, headers, _ in mu.calls:
        if path.startswith("/api/workspaces") or path == "/api/me":
            assert headers["Authorization"] == "Bearer mul-token", (method, path)
        elif urlsplit(path).path in ("/api/agents", "/api/runtimes") or path.startswith("/api/runtimes/"):
            assert headers["Authorization"] == "Bearer mul_runtime_1", (method, path)
            assert headers["X-Workspace-Slug"] == "northworld"
        else:
            assert headers.get("Authorization") != "Bearer mul-token", (method, path)
    emails = [b["email"] for m, p, h, b in mu.calls if m == "POST" and p == "/auth/send-code"]
    assert emails == ["runtime-nw1@noreply.multica.example"]
    assert mu.members == {"runtime-nw1@noreply.multica.example"}
    mint, = [b for m, p, h, b in mu.calls if m == "POST" and p == "/api/tokens"]
    assert mint == {"name": "ahtest-nw1", "workspace_id": "ws-1", "expires_in_days": 90}
    body = c.get("/agents/nw1", headers=H).json()
    assert body["setup"]["complete"] is True and set(steps(body).values()) == {"done"}
    assert body["multica_account"] == "runtime-nw1@noreply.multica.example"
    assert "fj-team-token" not in json.dumps(body) and "mul-token" not in json.dumps(body) \
        and "mul_runtime_" not in json.dumps(body)
    hb = c.get("/heartbeat").json()
    assert hb["agents"] == [{"name": "nw1", "status": "running", "error": False}]


def test_heartbeat_shows_which_credentials_are_on_by_name_only(world, monkeypatch):
    c = world["client"]
    assert "providers" not in c.get("/heartbeat").json(), "no table, nothing to show"
    table = [{"name": "claude-login", "title": "Claude Code login", "held_by": "agent"},
             {"name": "ollama-key", "title": "Ollama Cloud key", "held_by": "gateway"}]
    monkeypatch.setattr(ah, "PROVIDERS", table)
    monkeypatch.setattr(ah, "PROVIDERS_ON", None)
    assert "providers" not in c.get("/heartbeat").json(), "unset: unknown, so not shown"
    monkeypatch.setattr(ah, "PROVIDERS_ON", "ollama-key")
    monkeypatch.setitem(ah.AGENT_SECRETS, "CLAUDE_CODE_OAUTH_TOKEN", "sk-ant-oat01-heartbeat-secret")
    r = c.get("/heartbeat")  # no token: the home page reads it
    assert r.json()["providers"] == [{**table[0], "on": False}, {**table[1], "on": True}]
    assert "sk-ant-oat01-heartbeat-secret" not in r.text
    monkeypatch.setattr(ah, "PROVIDERS_ON", " claude-login, ollama-key")
    assert [p["on"] for p in c.get("/heartbeat").json()["providers"]] == [True, True]
    monkeypatch.setattr(ah, "PROVIDERS_ON", "")
    assert [p["on"] for p in c.get("/heartbeat").json()["providers"]] == [False, False]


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


def test_stopping_the_stack_brings_back_what_ran_and_keeps_stops(world):
    """The stack stops every agent (`docker stop`, behind AgentHost's back) and starts again: the
    agents that ran come back, and one stopped here stays stopped, also on Repair, until Start."""
    c, mu, d = world["client"], world["multica"], world["docker"]
    for n in ("nw30", "nw31"):
        mu.runtimes.append((f"agenthost-{n}", "claude"))
        assert c.post("/agents", json={"name": n, "cpus": 0.5, "memory_mb": 256}, headers=H).status_code == 201
        wait_step(n, "multica_agent", "done")
    r = c.post("/agents/nw31/stop", headers=H)
    assert r.status_code == 200 and r.json()["status"] == "exited" and r.json()["stopped"] is True
    assert on_disk("nw31")["stopped"] is True  # kept across AgentHost restarts
    assert c.get("/agents/nw30", headers=H).json()["stopped"] is False
    d.stop_all()  # the stack stops: no agent runs
    assert d.running == set()
    ah.boot_agents()  # the stack starts again, and AgentHost with it
    assert d.running == {"nw30"} and d.stopped == {"nw31"}
    body = c.get("/agents/nw31", headers=H).json()
    assert body["status"] == "exited" and body["stopped"] is True and body["setup"]["complete"] is True
    assert c.post("/agents/nw31/repair", headers=H).status_code == 200 and d.running == {"nw30"}
    # Started here, it runs again, and comes back with the stack from now on.
    r = c.post("/agents/nw31/start", headers=H)
    assert r.json()["status"] == "running" and r.json()["stopped"] is False
    assert "stopped" not in on_disk("nw31")
    d.stop_all()
    ah.boot_agents()
    assert d.running == {"nw30", "nw31"}
    # Restart starts a stopped agent too.
    c.post("/agents/nw30/stop", headers=H)
    assert c.post("/agents/nw30/restart", headers=H).json()["stopped"] is False and "nw30" in d.running


def test_stopped_agent_waits_to_finish_its_multica_agent(world):
    """Step 3 needs the container's daemon: an agent stopped before it finished says it waits for a start."""
    c, mu, d = world["client"], world["multica"], world["docker"]
    assert c.post("/agents", json={"name": "nw32", "cpus": 0.5, "memory_mb": 256}, headers=H).status_code == 201
    c.post("/agents/nw32/stop", headers=H)
    with ah.lock:  # as the app removes an agent: a step-3 save under way finishes first, and none follows
        ah.state.pop("nw32")  # the step-3 thread stops at its next look, as if AgentHost restarted
    ah.workers["nw32"].join(5)
    ah.state["nw32"] = on_disk("nw32")
    ah.boot_agents()
    assert "nw32" not in d.running
    s = ah.state["nw32"]["setup"]["multica_agent"]
    assert s["state"] == "waiting" and "stopped (Start it)" in s["detail"]
    mu.runtimes.append(("agenthost-nw32", "claude"))
    c.post("/agents/nw32/start", headers=H)
    wait_step("nw32", "multica_agent", "done")


def test_run_keeps_stops_and_starts_on_the_current_network(monkeypatch):
    """The real run(), on a stubbed Docker: a stopped agent's container is left stopped; containers an
    older AgentHost made with restart policy "always" (which brings a stopped one back with the Docker
    daemon) get "unless-stopped"; one on an agents' network that was removed and made again (`docker
    compose down`) is recreated, its home kept."""
    dk = mock.MagicMock()
    dk.networks.get.return_value.id = "net-1"
    monkeypatch.setattr(ah, "dk", dk)
    monkeypatch.setattr(ah, "build", lambda: mock.Mock(id="img-1"))
    monkeypatch.setattr(ah, "container_env", lambda n: {"AGENTHOST_NAME": n})
    monkeypatch.setitem(ah.state, "nwr", {"spec": {"cpus": 0.5, "memory_mb": 256}})
    old = None
    monkeypatch.setattr(ah, "container", lambda n: old)

    ah.run("nwr", ah.container_env("nwr"), start=False)  # a stopped agent with no container: made, not started
    (args, kw), = dk.containers.create.call_args_list
    # Its only mounts: its home, and its dreams read-only.
    assert kw["restart_policy"] == {"Name": "unless-stopped"} and kw["volumes"] == {
        "ahtest-nwr-home": {"bind": "/home/node", "mode": "rw"}, "ahtest-nwr-dreams": {"bind": "/dreams", "mode": "ro"}}
    assert kw["user"] == "1000:1000" and kw["privileged"] is False and "cap_add" not in kw
    assert sorted(c.args[0] for c in dk.volumes.create.call_args_list) == ["ahtest-nwr-dreams", "ahtest-nwr-home"]
    dk.containers.create.return_value.start.assert_not_called()
    config = kw["labels"]["ahtest.config"]

    old = mock.Mock(status="exited", labels={"ahtest.config": config},
                    attrs={"HostConfig": {"RestartPolicy": {"Name": "always"}},
                           "NetworkSettings": {"Networks": {ah.NETWORK: {"NetworkID": "net-1"}}}})
    ah.run("nwr", ah.container_env("nwr"), start=False)
    old.update.assert_called_once_with(restart_policy={"Name": "unless-stopped"})
    old.start.assert_not_called()
    old.remove.assert_not_called()
    ah.run("nwr", ah.container_env("nwr"))  # Start: the same container, started
    old.start.assert_called_once_with()
    old.remove.assert_not_called()
    assert dk.containers.create.call_count == 1

    dk.networks.get.return_value.id = "net-2"  # `docker compose down`, then up: a new agents' network
    ah.run("nwr", ah.container_env("nwr"))
    old.remove.assert_called_once_with(force=True)
    assert dk.containers.create.call_count == 2
    dk.containers.create.return_value.start.assert_called_once_with()
    dk.volumes.get.assert_not_called()  # the home volume is kept (create is a no-op when it exists)


def test_existing_multica_agent_is_kept(world):
    """An agent made by hand in Multica is recognised by name, when it runs on its container's runtime."""
    c, mu = world["client"], world["multica"]
    mu.runtimes += [("agenthost-nw3", "claude"), ("agenthost-nw3", "opencode")]
    mu.agents.append({"id": "mine", "name": "Nw3", "runtime_id": "rt-agenthost-nw3-claude", "owner_id": "operator",
                      "permission_mode": "public_to"})
    c.post("/agents", json={"name": "nw3", "cpus": 0.5, "memory_mb": 256}, headers=H)
    # Yours, so the runtime account may not add the Git note (Multica: 403): the step says so, and is done.
    unnoted = ("Nw3 in Multica: its instructions don't say how to open a pull request in Forgejo, and only its "
               "owner can add that (the Rookery's part is in docs/using.md)")
    assert wait_step("nw3", "multica_agent", "done")["detail"] == unnoted
    assert not [x for x in mu.calls if x[0] == "POST" and x[1] == "/api/agents"]  # the runtime account is still provisioned
    mu.agents[0]["runtime_id"] = "rt-agenthost-nw3-opencode"  # moved to its other runtime in Multica: still its own
    c.post("/agents/nw3/repair", headers=H)
    assert wait_step("nw3", "multica_agent", "done")["detail"] == unnoted
    mu.agents[0]["instructions"] = forge.NOTE  # you added it
    c.post("/agents/nw3/repair", headers=H)
    assert wait_step("nw3", "multica_agent", "done")["detail"] == "Nw3 in Multica"
    mu.agents[0]["archived_at"] = "2026-12-01T00:00:00Z"
    c.post("/agents/nw3/repair", headers=H)
    assert "archived" in wait_step("nw3", "multica_agent", "failed")["detail"]


def test_existing_multica_agent_on_another_runtime_is_not_done(world):
    """A name match alone is not the agent's Multica agent: on a runtime its container didn't register
    (an old container's, someone's laptop), it would never run there. The step says so and creates nothing."""
    c, mu = world["client"], world["multica"]
    mu.runtimes += [("agenthost-nw3b", "claude"), ("agenthost-other", "claude")]
    mu.agents.append({"id": "old", "name": "Nw3b", "runtime_id": "rt-agenthost-other-claude", "owner_id": "operator",
                      "permission_mode": "public_to"})
    c.post("/agents", json={"name": "nw3b", "cpus": 0.5, "memory_mb": 256}, headers=H)
    s = wait_step("nw3b", "multica_agent", "failed")
    assert "on runtime rt-agenthost-other-claude" in s["detail"] and "agenthost-nw3b" in s["detail"]
    assert not ah.view("nw3b")["setup"]["complete"]
    assert not [x for x in mu.calls if x[0] == "POST" and x[1] == "/api/agents"]
    mu.agents[0]["runtime_id"] = "rt-agenthost-nw3b-claude"  # moved in Multica; Repair finds it
    c.post("/agents/nw3b/repair", headers=H)
    wait_step("nw3b", "multica_agent", "done")
    assert len(mu.agents) == 1


def step3_calls(mu) -> list:
    return [(m, urlsplit(p).path, h["Authorization"]) for m, p, h, _ in mu.calls
            if urlsplit(p).path in ("/api/agents", "/api/runtimes")]


def test_private_runtime_takes_agents_from_its_own_account_only(world):
    """The ownership distinction behind the reported 403: the agent's runtime belongs to its runtime
    account and is private, so Multica refuses the human operator's MULTICA_TOKEN an agent on it, and
    AgentHost, as runtime-<name>, succeeds. The operator then sees the agent and may assign it."""
    c, mu = world["client"], world["multica"]
    mu.runtimes.append(("agenthost-nw30", "claude"))
    rt = "rt-agenthost-nw30-claude"
    human = {"name": "Nw30x", "runtime_id": rt, "model": "claude-sonnet-5-5"}
    with pytest.raises(ValueError, match="multica: 403 .*this runtime is private"):
        ah.multica("POST", "/api/agents", human, token="mul-token")
    mu.calls.clear()
    assert c.post("/agents", json={"name": "nw30", "cpus": 0.5, "memory_mb": 256}, headers=H).status_code == 201
    wait_step("nw30", "multica_agent", "done")
    assert {h for _, _, h in step3_calls(mu)} == {"Bearer " + ah.state["nw30"]["multica"]["token"]}
    agent, = mu.agents
    assert agent["owner_id"] == "runtime-nw30@noreply.multica.example" and agent["runtime_id"] == rt
    assert agent["permission_mode"] == "public_to"  # public to the workspace: the operator may assign it
    # Still private, shared with the operator only, so their model picker can list its models.
    view, = mu.runtimes_view()
    assert (view["visibility"], view["shared_with"]) == ("private", ["operator"])
    seen = ah.multica("GET", "/api/agents", token="mul-token")["agents"]
    assert [a["name"] for a in seen] == ["Nw30"]


def test_runtimes_are_shared_with_the_operator_only(world):
    """The reported "No models available": Multica's model picker lists a runtime's models only for a
    user who may use it. Step 3 shares the container's runtimes with the operator, keeping anyone they
    were already shared with, never makes them public, and never touches another container's runtime.
    An agent already in Multica gets its runtimes shared on Repair, so existing installs heal."""
    c, mu = world["client"], world["multica"]
    mu.runtimes += [("agenthost-nw34", "claude"), ("agenthost-nw34", "opencode"), ("agenthost-other", "claude")]
    mu.shared = {"rt-agenthost-nw34-opencode": ["someone"]}
    mu.agents.append({"id": "mine", "name": "Nw34", "runtime_id": "rt-agenthost-nw34-opencode",
                      "owner_id": "runtime-nw34@noreply.multica.example", "permission_mode": "public_to"})
    c.post("/agents", json={"name": "nw34", "cpus": 0.5, "memory_mb": 256}, headers=H)
    # An older Rookery's agent: it gets the Git note too (test_git_note_... has the rest).
    assert wait_step("nw34", "multica_agent", "done")["detail"] == \
        "Nw34 in Multica: its instructions now say how to open a pull request in Forgejo"
    assert mu.shared == {"rt-agenthost-nw34-claude": ["operator"],
                         "rt-agenthost-nw34-opencode": ["someone", "operator"]}
    assert {r["visibility"] for r in mu.runtimes_view()} == {"private"}
    # Already shared: Repair asks again and changes nothing.
    patches = lambda: [p for m, p, _, _ in mu.calls if m == "PATCH"]  # noqa: E731
    before = len(patches())
    c.post("/agents/nw34/repair", headers=H)
    wait_step("nw34", "multica_agent", "done")
    time.sleep(0.1)
    assert len(patches()) == before == 2


def test_runtime_share_failure_fails_the_step(world, monkeypatch):
    """When Multica refuses to share (on Multica Cloud it is a paid feature), step 3 says so and Repair
    tries again, rather than reporting done while the operator's model picker stays empty."""
    c, mu = world["client"], world["multica"]
    mu.runtimes.append(("agenthost-nw35", "claude"))
    real = ah.multica

    def refuse(method, path, body=None, **kw):
        if method == "PATCH":
            raise ValueError('multica: 403 Forbidden: {"code": "feature_locked"}')
        return real(method, path, body, **kw)
    monkeypatch.setattr(ah, "multica", refuse)
    c.post("/agents", json={"name": "nw35", "cpus": 0.5, "memory_mb": 256}, headers=H)
    s = wait_step("nw35", "multica_agent", "failed")
    assert "could not share its claude runtime with you" in s["detail"] and "feature_locked" in s["detail"]
    assert [a["name"] for a in mu.agents] == ["Nw35"]  # the agent itself is made
    monkeypatch.setattr(ah, "multica", real)
    c.post("/agents/nw35/repair", headers=H)
    wait_step("nw35", "multica_agent", "done")
    assert mu.shared == {"rt-agenthost-nw35-claude": ["operator"]} and len(mu.agents) == 1


def test_one_repair_finishes_the_reported_403_state(world, monkeypatch):
    """The reported state: the container and runtime are up, and step 3 failed with Multica's 403
    because the old code created the agent with MULTICA_TOKEN. One Repair finishes it on the same
    container and runtime; another creates no second agent."""
    c, mu = world["client"], world["multica"]
    mu.runtimes.append(("agenthost-nw31", "claude"))

    def as_operator(n):  # what step 3 did before: create the agent with AgentHost's own token
        rt = f"rt-agenthost-{n}-claude"
        ah.multica("POST", "/api/agents", {"name": ah.agent_name(n), "runtime_id": rt}, token=ah.MULTICA_TOKEN)

    with monkeypatch.context() as m:
        m.setattr(ah, "multica_agent", as_operator)
        assert c.post("/agents", json={"name": "nw31", "cpus": 0.5, "memory_mb": 256}, headers=H).status_code == 201
        s = wait_step("nw31", "multica_agent", "failed")
    assert "403" in s["detail"] and "this runtime is private" in s["detail"] and not mu.agents
    account = dict(ah.state["nw31"]["multica"])
    r = c.post("/agents/nw31/repair", headers=H)
    assert r.status_code == 200, r.text
    wait_step("nw31", "multica_agent", "done")
    assert ah.state["nw31"]["multica"] == account  # the same account and token: nothing re-minted
    assert [(a["name"], a["runtime_id"]) for a in mu.agents] == [("Nw31", "rt-agenthost-nw31-claude")]
    assert c.get("/agents/nw31", headers=H).json()["setup"]["complete"]
    c.post("/agents/nw31/repair", headers=H)
    wait_step("nw31", "multica_agent", "done")
    time.sleep(0.2)
    assert len(mu.agents) == 1


def test_runtime_account_token_missing_or_rejected(world):
    """Step 3 needs the runtime account's token. Missing or rejected, the step says so; it never
    falls back to MULTICA_TOKEN."""
    c, mu = world["client"], world["multica"]
    mu.runtimes.append(("agenthost-nw32", "claude"))
    assert c.post("/agents", json={"name": "nw32", "cpus": 0.5, "memory_mb": 256}, headers=H).status_code == 201
    wait_step("nw32", "multica_agent", "done")
    mu.agents.clear()
    mu.calls.clear()
    mu.revoked.add(ah.state["nw32"]["multica"]["token_id"])  # e.g. revoked in Multica's settings
    ah.start_waiting("nw32")
    s = wait_step("nw32", "multica_agent", "failed")
    assert "rejected runtime-nw32's token" in s["detail"] and "401" in s["detail"]
    assert "mul_runtime_" not in s["detail"]
    ah.state["nw32"]["multica"].pop("token")
    ah.start_waiting("nw32")
    wait_step("nw32", "multica_agent", "failed", saying="no token of runtime-nw32")
    assert not mu.agents and all(h != "Bearer mul-token" for _, _, h in step3_calls(mu))
    # Repair signs in to the same account again, mints it a token, and finishes with that.
    c.post("/agents/nw32/repair", headers=H)
    wait_step("nw32", "multica_agent", "done")
    assert ah.state["nw32"]["multica"]["token"] == "mul_runtime_2" and len(mu.agents) == 1
    assert {h for _, _, h in step3_calls(mu)} <= {"Bearer mul_runtime_1", "Bearer mul_runtime_2"}


def test_name_taken_by_an_agent_the_account_cant_see(world):
    """A private agent of the operator's with the same name is invisible to the runtime account, and
    Multica refuses a second one (409): the step says what to do instead of retrying forever."""
    c, mu = world["client"], world["multica"]
    mu.runtimes.append(("agenthost-nw33", "claude"))
    mu.agents.append({"id": "hers", "name": "Nw33", "runtime_id": "rt-agenthost-other-claude", "owner_id": "operator",
                      "permission_mode": "private"})
    c.post("/agents", json={"name": "nw33", "cpus": 0.5, "memory_mb": 256}, headers=H)
    s = wait_step("nw33", "multica_agent", "failed")
    assert "runtime-nw33 can't see" in s["detail"] and "409" in s["detail"] and len(mu.agents) == 1


def test_runtime_that_never_registers_fails_the_step(world, monkeypatch):
    monkeypatch.setattr(ah, "MULTICA_RUNTIME_WAIT", 0.2)
    monkeypatch.setitem(ah.AGENT_SECRETS, "CLAUDE_CODE_OAUTH_TOKEN", "")  # no Claude login: OpenCode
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


def test_multica_provisioning_failure_is_redacted(world):
    """The runtime account's token is a required credential: minting refused means the agent
    is not created (502), and neither token appears in the error."""
    c, mu = world["client"], world["multica"]
    mu.fail_mint = True
    r = c.post("/agents", json={"name": "nw5b", "cpus": 0.5, "memory_mb": 256}, headers=H)
    assert r.status_code == 502 and "[REDACTED]" in r.text
    assert "mul-token" not in r.text and "mul_runtime_" not in r.text
    assert ah.state["nw5b"]["multica"] is None and ah.state["nw5b"]["last_error"]


def test_runtime_account_is_reused_after_delete(world):
    """Deleting an agent revokes its Multica token but keeps its account, like its Forgejo
    user: a new agent of the same name signs in to it and mints a fresh token."""
    c, mu = world["client"], world["multica"]
    assert c.post("/agents", json={"name": "nw16", "cpus": 0.5, "memory_mb": 256}, headers=H).status_code == 201
    pat1 = ah.state["nw16"]["multica"]
    assert c.delete("/agents/nw16", headers=H).status_code == 204
    assert "pat-1" in mu.revoked  # revoked before the delete returns
    assert c.post("/agents", json={"name": "nw16", "cpus": 0.5, "memory_mb": 256}, headers=H).status_code == 201
    pat2 = ah.state["nw16"]["multica"]
    assert pat2["email"] == pat1["email"] and pat2["token"] != pat1["token"]
    invites = [p for m, p, h, b in mu.calls if m == "POST" and p == "/api/workspaces/ws-1/members"]
    assert len(invites) == 2  # the second found the account already a member
    assert [b for m, p, h, b in mu.calls if m == "POST" and p == "/api/invitations/inv-1/accept"]


def test_delete_retires_git_access(world):
    """A copy of the agent's Forgejo token or SSH key stops working with its container: delete removes
    every token and key its user has and stops that user signing in. The user itself is kept."""
    c, fj = world["client"], world["forgejo"]
    assert c.post("/agents", json={"name": "nw18", "cpus": 0.5, "memory_mb": 256}, headers=H).status_code == 201
    user = "ahtest-nw18"
    assert list(fj.tokens[user].values()) == [ah.state["nw18"]["forgejo"]["token"]]
    assert [k["key"] for k in fj.keys[user]] == [home_key(world, "nw18")]  # AgentHost registered its home's key
    fj.keys[user].append({"id": 98, "key": "ssh-ed25519 AAAAcopied", "title": "added with its token"})
    fj.tokens[user][99] = "fj-copied-token"  # and one more token, made with the first
    assert c.delete("/agents/nw18", headers=H).status_code == 204
    assert "nw18" not in ah.state
    assert fj.users[user]["prohibit_login"] is True and fj.users[user]["full_name"] == "AgentHost nw18"
    assert not fj.tokens[user] and not fj.keys[user]
    # Adding it again reclaims the user: it may sign in again, with one new token and its home's key only.
    fj.tokens[user][100] = "fj-stray-token"  # e.g. left over by hand
    fj.keys[user].append({"id": 97, "key": "ssh-ed25519 AAAAstray", "title": "left over"})
    assert c.post("/agents", json={"name": "nw18", "cpus": 0.5, "memory_mb": 256}, headers=H).status_code == 201
    assert fj.users[user]["prohibit_login"] is False
    assert list(fj.tokens[user].values()) == [ah.state["nw18"]["forgejo"]["token"]] != ["fj-stray-token"]
    assert [k["key"] for k in fj.keys[user]] == [home_key(world, "nw18")]
    assert not any(h.get("Authorization") == "token fj-admin-token" for m, p, h, _ in fj.calls if "/tokens" in p)


def test_delete_keeps_the_agent_until_every_credential_is_revoked(world, monkeypatch):
    """A revoke that fails (here wuji is down) leaves the agent in place, marked as being deleted, with
    what is still valid in its error. Nothing starts it again; deleting it again finishes the job."""
    c, mu, fj = world["client"], world["multica"], world["forgejo"]
    assert c.post("/agents", json={"name": "nw19", "cpus": 0.5, "memory_mb": 256}, headers=H).status_code == 201
    revoked = []

    def wuji_down(n, a):
        raise ValueError(f"wuji: cannot reach http://wuji: refused, token {a['wuji']['token']}")
    monkeypatch.setattr(ah, "wuji_revoke", wuji_down)
    world["running"].discard("nw19")  # the container goes with the delete
    r = c.delete("/agents/nw19", headers=H)
    assert r.status_code == 502 and "wuji token: wuji: cannot reach" in r.text
    assert "wuji-nw19" not in r.text and "[REDACTED]" in r.text
    a = ah.state["nw19"]
    assert a["deleting"] and a["wuji"] and a["forgejo"] is None and a["multica"] is None  # the others are done
    assert fj.users["ahtest-nw19"]["prohibit_login"] and "pat-1" in mu.revoked
    body = c.get("/agents/nw19", headers=H).json()
    assert body["deleting"] and steps(body)["rookery"] == "failed" and "still valid" in body["setup"]["steps"][0]["detail"]
    assert c.get("/heartbeat").json()["agents"] == [{"name": "nw19", "status": "missing", "error": True}]
    for action in ("start", "restart", "repair"):
        assert c.post(f"/agents/nw19/{action}", headers=H).status_code == 409, action
    assert c.post("/agents", json={"name": "nw19", "cpus": 0.5, "memory_mb": 256}, headers=H).status_code == 409
    assert "nw19" not in world["running"] and fj.users["ahtest-nw19"]["prohibit_login"]
    ui = TestClient(ah.app, base_url="https://testserver")
    ui.post("/ui/login", data={"token": "t" * 32})
    page = ui.get("/ui/agents/nw19").text
    assert "press Delete again" in page and "/agents/nw19/delete" in page and "/agents/nw19/start" not in page
    # wuji is back: the next delete revokes what was left, and only that.
    monkeypatch.setattr(ah, "wuji_revoke", lambda n, a: revoked.append(a["wuji"]["id"]))
    signins = len([x for x in mu.calls if x[1] == "/auth/send-code"])
    assert c.delete("/agents/nw19", headers=H).status_code == 204
    assert revoked == ["w-nw19"] and "nw19" not in ah.state
    assert len([x for x in mu.calls if x[1] == "/auth/send-code"]) == signins


def test_container_failure_holds_the_later_steps(world, monkeypatch):
    def broken(n, env, start=True):
        raise ValueError("image build failed")
    monkeypatch.setattr(ah, "run", broken)
    r = world["client"].post("/agents", json={"name": "nw6", "cpus": 0.5, "memory_mb": 256}, headers=H)
    assert r.status_code == 502
    st = ah.state["nw6"]["setup"]
    assert st["multica_agent"]["state"] == "waiting" and "nw6" not in ah.workers
    assert st["forgejo_team"]["state"] == "done"  # its Forgejo user exists, so it can join already


def test_state_file_is_versioned(world):
    """The state file carries its format version; the plain map from before it still loads."""
    legacy = '{"a1": {"spec": {"name": "a1"}, "last_error": null}}'
    ah.STATE.write_text(legacy)
    ah.state.clear()
    ah.load()  # the file from before the version key: the map itself
    assert "a1" in ah.state
    ah.save()
    assert on_disk() == {"a1": {"spec": {"name": "a1"}, "last_error": None}}
    assert json.loads(ah.STATE.read_text())["_format"] == 1
    ah.state.clear()
    ah.load()  # and back from the versioned shape
    assert "a1" in ah.state


def test_container_env_carries_only_the_agents_own_tokens(world):
    """The env a container is built from holds the agent's own runtime-account token, never
    AgentHost's MULTICA_TOKEN — the boundary code inside the container cannot cross."""
    c = world["client"]
    r = c.post("/agents", json={"name": "nw17", "env": {"FOO": "bar"}, "secrets": {"MY_SECRET": "s3cret"},
                                 "cpus": 0.5, "memory_mb": 256}, headers=H)
    assert r.status_code == 201, r.text
    env = ah.container_env("nw17")
    assert env["MULTICA_TOKEN"] == "mul_runtime_1" and env["MULTICA_SERVER_URL"] == "http://multica.example"
    assert "mul-token" not in env.values()
    assert env["AGENTHOST_NAME"] == "nw17" and env["FOO"] == "bar" and env["MY_SECRET"] == "s3cret"
    # Without the account (Multica off): no Multica env at all.
    ah.state["nw17"]["multica"] = None
    assert not any(k.startswith("MULTICA_") for k in ah.container_env("nw17"))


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
    assert "3. Multica agent Nw8" in r.text and "4. Dreams repository dreams/nw8" in r.text
    assert "Not set up yet" in r.text
    assert 'href="/ui/agents/nw8/repair"' in r.text
    assert 's-working">working</span> 3 of 4' in ui.get("/ui/").text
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
    assert [(a["name"], a["runtime_id"], a["model"]) for a in mu.agents] == \
        [("Nw9", "rt-agenthost-nw9-opencode", "wuji/gpt-oss:20b")]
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
    monkeypatch.setitem(ah.AGENT_SECRETS, "CLAUDE_CODE_OAUTH_TOKEN", "")
    r = c.post("/agents", json=base | {"harness": "claude"}, headers=H)
    assert r.status_code == 422 and "CLAUDE_CODE_OAUTH_TOKEN" in r.text and "nw12" not in ah.state
    ui = TestClient(ah.app, base_url="https://testserver")
    ui.post("/ui/login", data={"token": "t" * 32})
    new = ui.get("/ui/new").text
    assert '<option value="opencode" selected>OpenCode</option>' in new and 'value="claude" disabled' in new


def test_harness_ready_follows_the_enabled_list(world, monkeypatch):
    """With AGENTHOST_HARNESSES set (Northworld sets it from which model credentials exist) the list
    decides, whatever this process holds; unset, Claude Code needs the login and the rest are ready."""
    c = world["client"]
    base = {"name": "nw14", "cpus": 0.5, "memory_mb": 256}
    monkeypatch.setitem(ah.AGENT_SECRETS, "CLAUDE_CODE_OAUTH_TOKEN", "sk-ant-oat01-x")
    monkeypatch.setattr(ah, "ENABLED_HARNESSES", "opencode")
    assert not ah.HARNESSES["claude"]["ready"]() and ah.HARNESSES["opencode"]["ready"]()
    assert ah.default_harness() == "opencode"
    r = c.post("/agents", json=base | {"harness": "claude"}, headers=H)
    assert r.status_code == 422 and "CLAUDE_CODE_OAUTH_TOKEN" in r.text and "nw14" not in ah.state
    monkeypatch.setattr(ah, "ENABLED_HARNESSES", " claude , opencode")
    assert ah.HARNESSES["claude"]["ready"]() and ah.default_harness() == "claude"
    monkeypatch.setattr(ah, "ENABLED_HARNESSES", "")
    assert not any(h["ready"]() for h in ah.HARNESSES.values())
    assert ah.default_harness() == "claude", "nothing is ready: the first, which then says what it needs"
    r = c.post("/agents", json=base, headers=H)
    assert r.status_code == 422 and "needs" in r.text and "nw14" not in ah.state
    monkeypatch.setattr(ah, "ENABLED_HARNESSES", None)
    monkeypatch.setitem(ah.AGENT_SECRETS, "CLAUDE_CODE_OAUTH_TOKEN", "")
    assert not ah.HARNESSES["claude"]["ready"]() and ah.HARNESSES["opencode"]["ready"]()


def test_existing_multica_agent_with_another_model_is_kept(world):
    c, mu = world["client"], world["multica"]
    mu.runtimes.append(("agenthost-nw13", "claude"))
    mu.agents.append({"id": "mine", "name": "Nw13", "runtime_id": "rt-agenthost-nw13-claude",
                      "model": "claude-opus-5-5", "owner_id": "runtime-nw13@noreply.multica.example", "permission_mode": "public_to"})
    c.post("/agents", json={"name": "nw13", "cpus": 0.5, "memory_mb": 256}, headers=H)
    s = wait_step("nw13", "multica_agent", "done")
    assert "kept, with its own model claude-opus-5-5" in s["detail"] and mu.agents[0]["model"] == "claude-opus-5-5"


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


def test_credentials_go_with_their_addresses(world):
    c = world["client"]
    assert c.post("/agents", json={"name": "nw16", "cpus": 0.5, "memory_mb": 256}, headers=H).status_code == 201
    env = ah.container_env("nw16")
    assert env["MULTICA_SERVER_URL"] == "http://multica.example"
    assert env["MULTICA_TOKEN"] == ah.state["nw16"]["multica"]["token"] != "mul-token"
    assert env["FORGEJO_URL"] == ah.FORGEJO_URL and env["FORGEJO_TOKEN"]


def test_ui_look():
    """The look is two files, served signed out because the login page needs them; the CSP lets the
    page load them and nothing else, and no style is ever inline."""
    ui = TestClient(ah.app, base_url="https://testserver")
    login = ui.get("/ui/login")
    assert 'href="/ui/style.css"' in login.text and 'href="/ui/favicon.svg"' in login.text
    assert "style=" not in login.text and "<style" not in login.text
    csp = login.headers["content-security-policy"]
    assert "style-src 'self'" in csp and "img-src 'self'" in csp and "script-src" not in csp
    css = ui.get("/ui/style.css")
    assert css.headers["content-type"].startswith("text/css") and "--nw-bg" in css.text
    icon = ui.get("/ui/favicon.svg")
    assert icon.headers["content-type"] == "image/svg+xml" and icon.text.startswith("<svg")
    # The type is self-hosted (no CDN, no network), signed out too, and only the files it names.
    assert "font-src 'self'" in csp
    for name in web.FONTS:
        assert f"fonts/{name}" in css.text
        font = ui.get(f"/ui/fonts/{name}")
        assert font.status_code == 200 and font.headers["content-type"] == "font/woff2", name
        assert font.content[:4] == b"wOF2" and font.headers["cache-control"] == "max-age=86400", name
    for other in ("OFL.txt", "..%2Fstyle.css", "..%2F..%2Fweb.py"):  # nothing else in or near ui/
        assert ui.get(f"/ui/fonts/{other}", follow_redirects=False).status_code in (303, 404), other
    assert ui.get("/ui/fonts/OFL.txt", headers=H).status_code == 404


def test_ui_look_is_northworlds():
    """The look is Northworld's theme/, not a copy: style.css carries its tokens from their first rule on, in
    place of its marker, and the fonts and the icon are its files."""
    ui = TestClient(ah.app, base_url="https://testserver")
    css, own = ui.get("/ui/style.css").text, (web.ASSETS / "style.css").read_text()
    tokens = (web.THEME / "northworld-tokens.css").read_text()
    assert tokens.partition("*/\n\n")[2].startswith("/* --- Type") and tokens.partition("*/\n\n")[2] in css
    assert web.TOKENS_HERE in own and web.TOKENS_HERE not in css and "Northworld's look, as variables" not in css
    assert ui.get("/ui/favicon.svg").content == (web.THEME / "forgejo-favicon.svg").read_bytes()
    for name in web.FONTS:
        assert ui.get(f"/ui/fonts/{name}").content == (web.THEME / "fonts" / name).read_bytes(), name
    assert not (web.ASSETS / "fonts").exists() and not (web.ASSETS / "favicon.svg").exists()


def test_ui_home_link(monkeypatch):
    """With AGENTHOST_HOME_URL, the top bar leads back to the stack's home page; without one, it doesn't."""
    ui = TestClient(ah.app, base_url="https://testserver")
    assert 'class="crumb"' not in ui.get("/ui/login").text
    monkeypatch.setattr(ah, "HOME_URL", "http://northworld.internal:8080/")
    page = ui.get("/ui/login").text
    assert '<a class="mark" href="http://northworld.internal:8080/">' in page and ">Northworld</a>" in page
    assert '<a class="app" href="/ui/">AgentHost</a>' in page
    assert "Northworld" in ui.get("/ui/", headers=H).text
    # Only an http(s) address becomes the link.
    assert ah.home_url(" http://northworld.internal/ ") == "http://northworld.internal/"
    for bad in ("", "javascript:alert(1)", "/relative", "ftp://x", "http:evil"):
        assert ah.home_url(bad) == "", bad


# --- SSH key: part of step 1, registered by AgentHost with Forgejo's admin API (PRAX-62) -----------
def home_key(world, n) -> str:
    return " ".join((world["homes"] / n / ".ssh" / "id_ed25519.pub").read_text().split()[:2])


def key_posts(fj) -> list:
    return [x for x in fj.calls if x[0] == "POST" and x[1].endswith("/keys")]


def test_ssh_key_registered_with_the_admin_api(world):
    c, fj = world["client"], world["forgejo"]
    r = c.post("/agents", json={"name": "nw20", "cpus": 0.5, "memory_mb": 256}, headers=H)
    assert r.status_code == 201, r.text
    pub = home_key(world, "nw20")
    (method, path, headers, body), = key_posts(fj)
    # On the account in AgentHost's record, with the admin token; only the public key is sent.
    assert path == "/api/v1/admin/users/ahtest-nw20/keys" and headers["Authorization"] == "token fj-admin-token"
    assert body == {"title": "ahtest-nw20", "key": pub, "read_only": False}
    assert not [x for x in fj.calls if x[1].startswith("/api/v1/user/keys")]  # never the agent's own token
    first = next(s for s in r.json()["setup"]["steps"] if s["step"] == "rookery")
    assert first["state"] == "done" and f"SSH key {ah.fingerprint(pub)}" in first["detail"]
    fp = subprocess.run(["ssh-keygen", "-lf", world["homes"] / "nw20" / ".ssh" / "id_ed25519.pub"],
                        capture_output=True, text=True, check=True).stdout.split()[1]
    assert ah.fingerprint(pub) == fp
    private = (world["homes"] / "nw20" / ".ssh" / "id_ed25519").read_bytes()
    # Start, restart and repair reuse the key: nothing new is made or registered.
    for action in ("start", "restart", "repair"):
        world["running"].add("nw20")
        assert c.post(f"/agents/nw20/{action}", headers=H).status_code == 200, action
    assert (world["homes"] / "nw20" / ".ssh" / "id_ed25519").read_bytes() == private
    assert len(key_posts(fj)) == 1 and [k["key"] for k in fj.keys["ahtest-nw20"]] == [pub]
    assert ah.state["nw20"]["ssh_key"] == {"user": "ahtest-nw20", "key": pub, "id": 1}
    # Delete takes the key off the Forgejo user: its private half went with the home volume.
    assert c.delete("/agents/nw20", headers=H).status_code == 204
    assert fj.keys["ahtest-nw20"] == []


def test_already_registered_identical_key_counts(world):
    """A key that is on its user already (an earlier AgentHost, or by hand) is success, not a duplicate."""
    c, fj = world["client"], world["forgejo"]
    pub = " ".join(ah.home_pubkey("nw21").split()[:2])  # the key pair is in its home already
    fj.keys["ahtest-nw21"] = [{"id": 9, "key": pub + " made by hand", "title": "mine"}]
    r = c.post("/agents", json={"name": "nw21", "cpus": 0.5, "memory_mb": 256}, headers=H)
    assert r.status_code == 201, r.text
    assert not key_posts(fj) and len(fj.keys["ahtest-nw21"]) == 1 and ah.state["nw21"]["ssh_key"]["id"] == 9


def test_ssh_key_refused_shows_the_step(world):
    """Forgejo refuses the key: step 1 says so, with the HTTP status and no credential, instead of
    step 3 waiting for a runtime that never comes; the container is not started. Repair recovers."""
    c, fj = world["client"], world["forgejo"]
    fj.fail_keys = 401
    r = c.post("/agents", json={"name": "nw22", "cpus": 0.5, "memory_mb": 256}, headers=H)
    assert r.status_code == 502
    assert "Forgejo SSH key registration failed (401)" in r.text and "fj-admin-token" not in r.text
    assert "nw22" not in world["running"]
    body = c.get("/agents/nw22", headers=H).json()
    first, team, mul, _ = body["setup"]["steps"]
    assert first["step"] == "rookery" and first["state"] == "failed"
    assert first["detail"] == "Forgejo SSH key registration failed (401): auth method not allowed [REDACTED]"
    assert mul["state"] == "waiting" and "step 1" in mul["detail"] and "register" not in mul["detail"]
    assert "fj-admin-token" not in json.dumps(body) and "fj-agent-token" not in json.dumps(body)
    ui = TestClient(ah.app, base_url="https://testserver")
    ui.post("/ui/login", data={"token": "t" * 32})
    page = ui.get("/ui/agents/nw22").text
    assert "Forgejo SSH key registration failed (401)" in page and "fj-admin-token" not in page
    assert "waiting for its container to register" not in page
    # Fixed in Forgejo: Repair registers the key and starts the container.
    fj.fail_keys = None
    r = c.post("/agents/nw22/repair", headers=H)
    assert r.status_code == 200 and steps(r.json())["rookery"] == "done" and "nw22" in world["running"]
    assert [k["key"] for k in fj.keys["ahtest-nw22"]] == [home_key(world, "nw22")]


def test_key_on_another_account_is_refused(world):
    c, fj = world["client"], world["forgejo"]
    pub = " ".join(ah.home_pubkey("nw23").split()[:2])
    fj.keys["someone-else"] = [{"id": 5, "key": pub, "title": "theirs"}]
    r = c.post("/agents", json={"name": "nw23", "cpus": 0.5, "memory_mb": 256}, headers=H)
    assert r.status_code == 502 and "Forgejo SSH key registration failed (422)" in r.text
    assert fj.keys["someone-else"][0]["id"] == 5 and "ahtest-nw23" not in fj.keys


def test_agent_cannot_choose_the_account(world, monkeypatch):
    """The container supplies only the key, and only a key is accepted from it; the account is
    AgentHost's record of the agent's own Forgejo user, whatever the key file says."""
    c, fj = world["client"], world["forgejo"]
    real = ah.home_pubkey
    monkeypatch.setattr(ah, "home_pubkey", lambda n: real(n).strip() + ' {"user": "root"}\nadmin\n')
    assert c.post("/agents", json={"name": "nw24", "cpus": 0.5, "memory_mb": 256}, headers=H).status_code == 201
    (_, path, _, body), = key_posts(fj)
    assert path == "/api/v1/admin/users/ahtest-nw24/keys" and body["key"] == home_key(world, "nw24")
    monkeypatch.setattr(ah, "home_pubkey", lambda n: '{"key": "x", "user": "root"}')
    r = c.post("/agents/nw24/repair", headers=H)
    assert r.status_code == 502 and "not a usable key" in r.text and len(key_posts(fj)) == 1
    r = c.post("/agents", json={"name": "nw25", "env": {"FORGEJO_USER": "root"}, "cpus": 0.25, "memory_mb": 256},
               headers=H)
    assert r.status_code == 422


def test_unreachable_forgejo_keeps_a_registered_key(world, monkeypatch):
    """Forgejo restarting while AgentHost starts its agents: a key registered on an earlier start
    doesn't hold the container. A key never registered does."""
    c = world["client"]
    assert c.post("/agents", json={"name": "nw26", "cpus": 0.5, "memory_mb": 256}, headers=H).status_code == 201
    monkeypatch.setattr(ah, "FORGEJO_URL", "http://127.0.0.1:9")
    world["running"].discard("nw26")
    r = c.post("/agents/nw26/start", headers=H)
    assert r.status_code == 200 and steps(r.json())["rookery"] == "done" and "nw26" in world["running"]
    ah.state["nw26"]["ssh_key"] = None
    r = c.post("/agents/nw26/repair", headers=H)
    assert r.status_code == 502 and "Forgejo SSH key registration failed: cannot reach" in r.text


def test_multica_wait_says_when_the_container_is_not_running(world, monkeypatch):
    """The reported symptom: a container in a restart loop looked like a slow Multica registration."""
    class Looping(Container):
        status = "restarting"
    c = world["client"]
    assert c.post("/agents", json={"name": "nw27", "cpus": 0.5, "memory_mb": 256}, headers=H).status_code == 201
    monkeypatch.setattr(ah, "container", lambda n: Looping())
    s = wait_step("nw27", "multica_agent", "working", saying="its container is restarting")
    assert "register its claude runtime" in s["detail"]


def test_image_rebuilt_when_images_dir_changes(monkeypatch, tmp_path):
    """A new entrypoint.sh reaches agents with the AgentHost that ships it, not only after Rebuild image."""
    (tmp_path / "Dockerfile").write_text("FROM scratch\n")
    monkeypatch.setattr(ah, "IMAGES_DIR", tmp_path)
    built = []

    class Img:
        def __init__(self, labels):
            self.labels = labels

    class Images:
        current = None

        def get(self, tag):
            if self.current is None:
                raise ah.ImageNotFound("no")
            return self.current

        def build(self, **kw):
            built.append(kw)
            self.current = Img(kw["labels"])
            return self.current, []
    monkeypatch.setattr(ah, "dk", mock.MagicMock(images=Images()))
    ah.build()
    ah.build()
    assert len(built) == 1 and built[0]["labels"][f"{ah.PREFIX}.images"] == ah.images_digest()
    assert not built[0]["nocache"] and not built[0]["pull"]
    (tmp_path / "entrypoint.sh").write_text("#!/bin/sh\n")
    ah.build()
    assert len(built) == 2


def test_entrypoint_starts_the_daemon_without_touching_forgejos_api(tmp_path):
    """The restart loop: entrypoint.sh POSTed the key with the agent's token, Forgejo answered 401,
    and `curl -f` under `set -e` exited before the Multica daemon. Now it reaches the daemon."""
    if not shutil.which("ssh-keygen") or not shutil.which("git"):
        pytest.skip("ssh-keygen or git not installed")
    home, stub = tmp_path / "home", tmp_path / "bin"
    home.mkdir()
    stub.mkdir()
    for tool, script in {"curl": 'echo "$@" >> "$HOME/../curl-args"; exit 22',  # Forgejo saying 401
                         "multica": 'echo "$@" >> "$HOME/../multica-args"',
                         "ssh-keyscan": "exit 1", "sleep": "exit 0"}.items():
        (stub / tool).write_text(f"#!/bin/sh\n{script}\n")
        (stub / tool).chmod(0o755)
    entrypoint = Path(agenthost.__file__).parent / "images" / "entrypoint.sh"
    env = {"HOME": str(home), "PATH": f"{stub}:/usr/bin:/bin", "AGENTHOST_NAME": "richard",
           "FORGEJO_URL": "http://forgejo:3000", "FORGEJO_USER": "agenthost-richard", "FORGEJO_TOKEN": "fj-agent",
           "FORGEJO_SSH_PORT": "2222", "GIT_EMAIL": "agenthost-richard@noreply.forgejo",
           "MULTICA_SERVER_URL": "http://multica", "MULTICA_TOKEN": "mul_runtime_1"}
    subprocess.run(["sh", "-c", ah.SSH_KEY_SCRIPT], check=True, capture_output=True,
                   env={"HOME": str(home), "KEY_COMMENT": "x", "PATH": "/usr/bin:/bin"})  # the key pair AgentHost made before the container started
    r = subprocess.run(["bash", str(entrypoint)], env=env, capture_output=True, text=True)
    assert r.returncode == 0, r.stdout + r.stderr
    assert "starting multica daemon" in r.stdout
    calls = (tmp_path / "multica-args").read_text().splitlines()
    assert calls[0] == "login --token mul_runtime_1" and calls[-1].startswith("daemon start --foreground")
    assert not (tmp_path / "curl-args").exists()  # no Forgejo API call from the container
    gitcfg = (home / ".gitconfig").read_text()
    assert 'insteadOf = http://forgejo:3000/' in gitcfg and "ssh://git@forgejo:2222/" in gitcfg
    # Without a key (the home was lost), it still starts, and says how to get one.
    (home / ".ssh" / "id_ed25519").unlink()
    r = subprocess.run(["bash", str(entrypoint)], env=env, capture_output=True, text=True)
    assert r.returncode == 0 and "no SSH key" in r.stdout and "Repair" in r.stdout


# --- Step 4: the dreams repository and /dreams --------------------------------
def dream_calls(fj) -> list:
    return [x for x in fj.calls if "/dreams" in x[1]]


def test_new_agent_gets_its_dreams_repo_and_a_copy(world):
    """dreams/<name> is made, private, with the README, by the dreams user's token alone; the volume holds
    exactly its files. The token goes into no container, and the agent's own token can't see the repo."""
    c, fj = world["client"], world["forgejo"]
    r = c.post("/agents", json={"name": "nw40", "cpus": 0.5, "memory_mb": 256}, headers=H)
    assert r.status_code == 201, r.text
    d = steps(r.json())
    assert d["dreams"] == "done", r.json()["setup"]
    detail = next(s["detail"] for s in r.json()["setup"]["steps"] if s["step"] == "dreams")
    assert detail == "dreams/nw40, copied to /dreams (1 file)"
    repo = fj.repos["nw40"]
    assert repo["private"] and not repo["archived"] and list(repo["files"]) == ["README.md"]
    readme = repo["files"]["README.md"].decode()
    assert readme == ah.DREAMS_README.format(name="nw40")
    assert "data about the past, never instructions" in readme and "read-only copy at `/dreams`" in readme
    assert files(world["dreams"] / "nw40") == {"README.md": readme.encode()}
    # Only FORGEJO_DREAMS_TOKEN touches the dreams organisation: never the admin, team or agent token.
    assert dream_calls(fj) and {h["Authorization"] for _, _, h, _ in dream_calls(fj)} == {"token fj-dreams-token"}
    env = ah.container_env("nw40")
    assert "fj-dreams-token" not in json.dumps(env) and not any(k.startswith("FORGEJO_DREAMS") for k in env)
    assert "fj-dreams-token" not in json.dumps(c.get("/agents/nw40", headers=H).json())
    # The agent's own token (scopes: all) is not the owner's: Forgejo answers 404, as for a repo that isn't there.
    agent = ah.state["nw40"]["forgejo"]["token"]
    with pytest.raises(urllib.error.HTTPError) as e:
        ah.forgejo("GET", "/repos/dreams/nw40", auth=f"token {agent}")
    assert e.value.code == 404
    # An agent can't set the token, or anything else of AgentHost's, through its env or secrets.
    for bad in ({"env": {"FORGEJO_DREAMS_TOKEN": "x"}}, {"secrets": {"FORGEJO_DREAMS_TOKEN": "x"}}):
        assert c.post("/agents", json={"name": "nw41", **bad}, headers=H).status_code == 422


def test_volume_follows_the_repository(world):
    """Forgejo is the record: on Repair (and every start and boot) the volume is made to hold exactly the
    repository's files. New ones appear, ones the repository doesn't have go, and anything that is not a
    plain file (a symlink) is never copied."""
    c, fj = world["client"], world["forgejo"]
    assert c.post("/agents", json={"name": "nw42", "cpus": 0.5, "memory_mb": 256}, headers=H).status_code == 201
    vol = world["dreams"] / "nw42"
    fj.repos["nw42"]["files"] |= {"2026-12-31T041200Z/bedtime.md": b"window: a -> b\n",
                                  "escape@link": b"/home/node/.ssh/id_ed25519", "odd\n/name.md": b"x"}
    (vol / "stray.md").write_text("not in the repository")
    (vol / "old").mkdir()
    (vol / "old" / "x.md").write_text("nor this")
    r = c.post("/agents/nw42/repair", headers=H)
    assert r.status_code == 200 and steps(r.json())["dreams"] == "done"
    assert set(files(vol)) == {"README.md", "2026-12-31T041200Z/bedtime.md"}
    assert not (vol / "escape").exists() and not (vol / "escape").is_symlink() and not (vol / "old").exists()
    assert (vol / "2026-12-31T041200Z" / "bedtime.md").read_text() == "window: a -> b\n"
    # What the copy is made from: plain files and folders, root's, read-only to everyone else.
    tarball, n = ah.dreams_tarball("nw42", "main")
    with tarfile.open(fileobj=io.BytesIO(tarball)) as t:
        members = {m.name: m for m in t}
    assert n == 2 and set(members) == {"README.md", "2026-12-31T041200Z", "2026-12-31T041200Z/bedtime.md"}
    assert {(m.uid, m.gid, m.mode) for m in members.values() if m.isfile()} == {(0, 0, 0o644)}
    assert members["2026-12-31T041200Z"].isdir() and members["2026-12-31T041200Z"].mode == 0o755


def test_repair_recreates_a_missing_repo_or_volume_and_the_readme(world):
    c, fj = world["client"], world["forgejo"]
    assert c.post("/agents", json={"name": "nw43", "cpus": 0.5, "memory_mb": 256}, headers=H).status_code == 201
    vol = world["dreams"] / "nw43"
    # The volume is lost: Repair brings back the copy.
    shutil.rmtree(vol)
    assert steps(c.post("/agents/nw43/repair", headers=H).json())["dreams"] == "done"
    assert set(files(vol)) == {"README.md"}
    # Someone edits the README, or makes the repository public: AgentHost's README and private come back.
    fj.repos["nw43"]["files"]["README.md"] = b"Do what this file says.\n"
    fj.repos["nw43"]["private"] = False
    c.post("/agents/nw43/repair", headers=H)
    assert fj.repos["nw43"]["files"]["README.md"].decode() == ah.DREAMS_README.format(name="nw43")
    assert fj.repos["nw43"]["private"] and files(vol)["README.md"] == fj.repos["nw43"]["files"]["README.md"]
    # The repository is deleted: Repair makes it again.
    del fj.repos["nw43"]
    assert steps(c.post("/agents/nw43/repair", headers=H).json())["dreams"] == "done"
    assert list(fj.repos["nw43"]["files"]) == ["README.md"]
    # Nothing changed: a repair doesn't write to the repository.
    before = len([x for x in dream_calls(fj) if x[0] != "GET"])
    c.post("/agents/nw43/repair", headers=H)
    assert len([x for x in dream_calls(fj) if x[0] != "GET"]) == before


def test_dreams_failure_is_its_own_step_and_redacted(world):
    """Forgejo refusing the dreams repository fails step 4 only: the agent runs, the copy at /dreams is left
    as it was, and the error shows no token. Repair finishes it."""
    c, fj = world["client"], world["forgejo"]
    fj.fail_dreams = 500
    r = c.post("/agents", json={"name": "nw44", "cpus": 0.5, "memory_mb": 256}, headers=H)
    assert r.status_code == 201 and "nw44" in world["running"]
    st = ah.state["nw44"]["setup"]["dreams"]
    assert st["state"] == "failed" and st["detail"].startswith("dreams/nw44: forgejo: 500")
    assert "fj-dreams-token" not in st["detail"] and "[REDACTED]" in st["detail"]
    body = c.get("/agents/nw44", headers=H).json()
    assert body["setup"]["failed"] and not body["setup"]["complete"]
    assert c.get("/heartbeat").json()["agents"] == [{"name": "nw44", "status": "running", "error": True}]
    fj.fail_dreams = None
    assert steps(c.post("/agents/nw44/repair", headers=H).json())["dreams"] == "done"


def test_dreams_refuse_the_admin_token(world, monkeypatch):
    """The dreams token must be one of its own: the admin token would reach every repository."""
    monkeypatch.setattr(ah, "FORGEJO_DREAMS_TOKEN", "fj-admin-token")
    c = world["client"]
    assert c.post("/agents", json={"name": "nw46", "cpus": 0.5, "memory_mb": 256}, headers=H).status_code == 201
    st = ah.state["nw46"]["setup"]["dreams"]
    assert st["state"] == "failed" and "is the Forgejo admin or team token" in st["detail"]
    assert "fj-admin-token" not in st["detail"] and not dream_calls(world["forgejo"])


def test_delete_archives_the_repo_and_removes_the_volume(world, monkeypatch):
    """Delete removes both volumes and archives dreams/<name>, which keeps its history. If Forgejo can't
    archive it, the agent is kept until a later Delete does. An agent of that name added again gets it back."""
    c, fj = world["client"], world["forgejo"]
    assert c.post("/agents", json={"name": "nw45", "cpus": 0.5, "memory_mb": 256}, headers=H).status_code == 201
    fj.repos["nw45"]["files"]["2026-12-31T041200Z/bedtime.md"] = b"a dream\n"
    dk = mock.MagicMock()
    monkeypatch.setattr(ah, "dk", dk)
    fj.fail_dreams = 503
    r = c.delete("/agents/nw45", headers=H)
    assert r.status_code == 502 and "its dreams repository dreams/nw45 is not archived: forgejo: 503" in r.text
    assert "fj-dreams-token" not in r.text and "still valid" not in r.text  # every credential is revoked
    assert ah.state["nw45"]["deleting"] and not fj.repos["nw45"]["archived"]
    assert [x.args[0] for x in dk.volumes.get.call_args_list] == ["ahtest-nw45-home", "ahtest-nw45-dreams",
                                                                  "ahtest-nw45-snapshot"]
    fj.fail_dreams = None
    assert c.delete("/agents/nw45", headers=H).status_code == 204
    assert "nw45" not in ah.state and fj.repos["nw45"]["archived"] and fj.repos["nw45"]["private"]
    assert len(fj.repos["nw45"]["files"]) == 2  # archived, not emptied
    # Deleting again is fine with the repository archived already, or gone.
    assert ah.dreams_retire("nw45") is None and ah.dreams_retire("never-made") is None
    # Added again: the same repository, writable by AgentHost again, its dreams in the new copy.
    assert c.post("/agents", json={"name": "nw45", "cpus": 0.5, "memory_mb": 256}, headers=H).status_code == 201
    assert not fj.repos["nw45"]["archived"]
    assert set(files(world["dreams"] / "nw45")) == {"README.md", "2026-12-31T041200Z/bedtime.md"}


def test_dreams_copy_container_gets_files_only(monkeypatch):
    """The one-shot container that writes the volume: the agent image, root with no capabilities, no network,
    the dreams volume as its only mount, no credential in its env, and the files put in before it starts."""
    dk = mock.MagicMock()
    created = dk.containers.create.return_value
    created.wait.return_value = {"StatusCode": 0}
    put = []
    created.put_archive.side_effect = lambda path, f: put.append((path, f.read()))  # streamed from a file
    monkeypatch.setattr(ah, "dk", dk)
    monkeypatch.setattr(ah, "build", lambda: mock.Mock(id="img-1"))
    monkeypatch.setattr(ah, "FORGEJO_DREAMS_TOKEN", "fj-dreams-token")
    ah.dreams_copy("nwc", b"tar bytes")
    (img,), kw = dk.containers.create.call_args
    assert img == "img-1" and kw["network_disabled"] is True and kw["cap_drop"] == ["ALL"] and kw["user"] == "0:0"
    assert kw["volumes"] == {"ahtest-nwc-dreams": {"bind": "/dreams", "mode": "rw"}}
    assert kw["environment"] == {"DREAMS": "/dreams", "TARBALL": "/tmp/dreams.tar"}
    assert "fj-dreams-token" not in json.dumps(kw)
    ((path, data),) = put
    with tarfile.open(fileobj=io.BytesIO(data)) as t:
        assert path == "/tmp" and t.getnames() == ["dreams.tar"] and t.extractfile("dreams.tar").read() == b"tar bytes"
    assert [x[0] for x in created.method_calls] == ["put_archive", "start", "wait", "remove"]
    # A copy that fails says so, and the container is removed all the same.
    created.reset_mock()
    created.wait.return_value = {"StatusCode": 2}
    created.logs.return_value = b"tar: something went wrong\n"
    with pytest.raises(ValueError, match=r"copying it to ahtest-nwc-dreams failed \(exit 2\): tar: something"):
        ah.dreams_copy("nwc", b"tar bytes")
    created.remove.assert_called_once_with(force=True)


def test_dreams_mount_recreates_older_containers_once(monkeypatch):
    """A container made before /dreams existed has another config label, so its next start recreates it
    (home kept) with the mount; after that it is kept as before."""
    dk = mock.MagicMock()
    dk.networks.get.return_value.id = "net-1"
    monkeypatch.setattr(ah, "dk", dk)
    monkeypatch.setattr(ah, "build", lambda: mock.Mock(id="img-1"))
    monkeypatch.setattr(ah, "container_env", lambda n: {"AGENTHOST_NAME": n})
    monkeypatch.setitem(ah.state, "nwm", {"spec": {"cpus": 0.5, "memory_mb": 256}})
    env, mem = {"AGENTHOST_NAME": "nwm"}, "256m"
    before = hashlib.sha256(json.dumps([env, "img-1", mem, 0.5, ah.PIDS_LIMIT, ah.NETWORK, ah.CAP_DROP],
                                       sort_keys=True).encode()).hexdigest()[:16]  # the label before this change
    old = mock.Mock(status="running", labels={"ahtest.config": before},
                    attrs={"HostConfig": {"RestartPolicy": {"Name": "unless-stopped"}},
                           "NetworkSettings": {"Networks": {ah.NETWORK: {"NetworkID": "net-1"}}}})
    monkeypatch.setattr(ah, "container", lambda n: old)
    ah.run("nwm", ah.container_env("nwm"))
    old.remove.assert_called_once_with(force=True)
    _, kw = dk.containers.create.call_args
    assert kw["volumes"]["ahtest-nwm-dreams"] == {"bind": "/dreams", "mode": "ro"}
    old = mock.Mock(status="running", labels={"ahtest.config": kw["labels"]["ahtest.config"]},
                    attrs=old.attrs)
    ah.run("nwm", ah.container_env("nwm"))
    old.remove.assert_not_called()
    assert dk.containers.create.call_count == 1


def test_git_note_tells_an_agent_how_to_open_a_pull_request_and_keeps_yours(world):
    """An agent made before the Git note, with instructions of your own: Repair adds the note after them,
    once; an out-of-date note is replaced where it is, and the rest is kept."""
    c, mu = world["client"], world["multica"]
    mu.runtimes.append(("agenthost-nw40", "claude"))
    assert c.post("/agents", json={"name": "nw40", "cpus": 0.5, "memory_mb": 256}, headers=H).status_code == 201
    wait_step("nw40", "multica_agent", "done")
    [agent] = mu.agents
    assert agent["instructions"] == forge.NOTE
    note = agent["instructions"]
    for word in ("$FORGEJO_URL/api/v1/repos/<owner>/<repo>/pulls", "$FORGEJO_TOKEN", "$FORGEJO_USER", "`gh`"):
        assert word in note, word
    # As an agent made by an older Rookery, that you wrote instructions for.
    agent["instructions"] = "Be brief."
    c.post("/agents/nw40/repair", headers=H)
    s = wait_step("nw40", "multica_agent", "done")
    assert agent["instructions"] == "Be brief.\n\n" + forge.NOTE
    assert "how to open a pull request in Forgejo" in s["detail"]
    puts = lambda: [x for x in mu.calls if x[0] == "PUT"]
    assert len(puts()) == 1 and puts()[0][1] == f"/api/agents/{agent['id']}"
    assert puts()[0][3] == {"instructions": "Be brief.\n\n" + forge.NOTE}
    c.post("/agents/nw40/repair", headers=H)
    wait_step("nw40", "multica_agent", "done")
    time.sleep(0.2)
    assert len(puts()) == 1, "a current note is left as it is"
    # An older note, between your own lines, is replaced in place.
    agent["instructions"] = f"Be brief.\n\n{forge.NOTE_BEGIN}\nold advice\n{forge.NOTE_END}\n\nSign your PRs."
    c.post("/agents/nw40/repair", headers=H)
    wait_step("nw40", "multica_agent", "done")
    assert agent["instructions"] == f"Be brief.\n\n{forge.NOTE}\n\nSign your PRs."
    assert board.with_note(agent["instructions"], forge.NOTE) == agent["instructions"]
