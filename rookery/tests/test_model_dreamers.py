# SPDX-License-Identifier: AGPL-3.0-only
"""Dreamers that use a model (`x-dreamer.model: true`): each has a wuji token of its own, issued when it is first
turned on and revoked once it is gone from the folder; only its `dreamer` service gets that token and the agents'
network; its calls are its own, so no snapshot holds them; its output may not hold its token.

No Docker daemon: test_dreamers.py's FakeDreamerDocker and test_bedtime.py's world, plus a small fake of wuji's
token admin API.
"""
import json
import os
import shutil
import threading
from datetime import timedelta

import pytest
from pydantic import ValidationError

from test_bedtime import T0, add, dream_now, dreamy, recorded  # noqa: F401
from test_dreamers import dreamers, folder, parse, refused, turn_on  # noqa: F401
from test_setup import H, Fake, TestClient, ah, serve, world  # noqa: F401

SUMMARY = """\
x-dreamer:
  title: Summary
  about: What the agent worked on, and what went wrong
  timeout: 10m
  model: true
services:
  dreamer:
    build: .
    command: ["python", "/app/x.py"]
    environment: {SUMMARY_MODEL: "gpt-oss:20b"}
"""
WITH_HELPER = SUMMARY + """\
  helper:
    image: example/classifier:1.2
"""


class FakeWuji(Fake):
    """wuji's token admin API: POST /tokens, DELETE /tokens/{id}, with its admin token only."""
    tokens: dict = {}
    issued = 0
    fail = None
    lock = threading.Lock()

    def answer(self):
        method, path, headers, body = self.calls[-1]
        if headers.get("Authorization") != "Bearer wuji-admin":
            return (401, {"error": "admin token required"})
        if self.fail:
            return (self.fail, {"error": "wuji is having a bad day"})
        if method == "POST" and path == "/tokens":
            with self.lock:
                FakeWuji.issued += 1
                tid = f"id{FakeWuji.issued}"
            self.tokens[tid] = body["name"]
            return (201, {"id": tid, "name": body["name"], "created_at": "2026-12-31T04:00:00+00:00",
                          "token": f"wuji_secret{FakeWuji.issued}"})
        if method == "DELETE" and path.startswith("/tokens/"):
            if self.tokens.pop(path.removeprefix("/tokens/"), None) is None:
                return (404, {"error": "no such token"})
            return (200, {"revoked": True})
        return (404, {"error": f"fake wuji: {method} {path}"})


@pytest.fixture
def modelled(dreamers, monkeypatch):
    """`dreamers`, with wuji's admin API faked (agents' own tokens stay stubbed, as in test_setup's world)."""
    FakeWuji.calls, FakeWuji.tokens, FakeWuji.issued, FakeWuji.fail = [], {}, 0, None
    wj = serve(FakeWuji)
    monkeypatch.setattr(ah, "WUJI_URL", f"http://127.0.0.1:{wj.server_port}")
    monkeypatch.setattr(ah, "WUJI_AGENT_URL", "http://wuji.agents:8080")
    yield {**dreamers, "wuji": FakeWuji}
    wj.shutdown()


def token_calls(wj):
    return [(m, p, b) for m, p, _, b in wj.calls]


# --- The registry ------------------------------------------------------------------
def test_model_true_is_accepted_only_with_wuji(tmp_path, monkeypatch):
    monkeypatch.setattr(ah, "WUJI_URL", "")
    assert "x-dreamer.model: true needs wuji" in refused(tmp_path, SUMMARY)
    monkeypatch.setattr(ah, "WUJI_URL", "http://wuji")
    monkeypatch.setattr(ah, "WUJI_ADMIN_TOKEN", "wuji-admin")
    dr = parse(tmp_path, SUMMARY)
    assert dr["model"] is True and dr["error"] is None
    assert dr["services"]["dreamer"]["environment"] == {"SUMMARY_MODEL": "gpt-oss:20b"}
    # WUJI_* are AgentHost's: a compose file can't point its Dreamer at another proxy, nor bring a token.
    for k in ("WUJI_URL", "WUJI_TOKEN"):
        why = refused(tmp_path, SUMMARY.replace("SUMMARY_MODEL", k))
        assert why.startswith(f"services.dreamer.environment.{k}") and "not allowed" in why


def test_a_dreamers_token_name_can_never_be_an_agents():
    assert ah.dreamer_token_name("summary") == "dreamer:summary"
    with pytest.raises(ValidationError):
        ah.Spec(name="dreamer:summary")
    assert ah.DREAMER_NAME.match("summary") and not ah.DREAMER_NAME.match("dreamer:summary")


# --- Its own token ------------------------------------------------------------------
def test_summary_dreams_under_its_own_token_and_the_next_snapshot_has_none_of_its_calls(modelled):
    """Turn `summary` on: its token is issued then (not before), once. Dream now: its `dreamer` gets that token and
    WUJI_URL, nothing of the agent's, and joins the agents' network; `<id>/summary.md` is committed. Its calls are
    tagged with its token's name, so the next dream's snapshot (the agent's calls only) holds none of them."""
    c, fj, ml, fake, wj = (modelled[k] for k in ("client", "forgejo", "mlflow", "fake", "wuji"))
    add(c, "nw80")
    agent = ah.state["nw80"]
    ml.add("nw80", T0 - timedelta(hours=2), tool="Bash")
    ml.add("nw80", T0 - timedelta(hours=1), tool="Edit")
    folder(modelled["root"], "summary", SUMMARY)
    seen = []

    def summary(env):
        seen.append(env)
        # What wuji does with its calls: tags them with the name of the token it verified, here the Dreamer's.
        # (A Dreamer could also send X-Multica-Agent naming the agent; the snapshot never goes by that.)
        assert wj.tokens == {"id1": "dreamer:summary"}
        ml.add("dreamer:summary", ah.now() + timedelta(seconds=30), agent=env["DREAM_AGENT"], text="summarise this")
        return 0, {"dream.md": b"# Summary\n\nIt worked on PRAX-7 and ran ls.\n"}
    modelled["parts"]["summary"] = summary
    r = c.post("/dreamers/reload", headers=H).json()
    (x,) = r["dreamers"]
    assert x["model"] is True and x["token"] == {"name": "dreamer:summary", "issued": False}
    assert wj.calls == []  # not before it is turned on for an agent
    assert "uses a model, with a wuji token of its own" in ui(c).get("/ui/agents/nw80").text
    turn_on(c, "nw80", ["summary"])
    assert token_calls(wj) == [("POST", "/tokens", {"name": "dreamer:summary"})]
    assert ah.dreamer_tokens == {"summary": {"id": "id1", "name": "dreamer:summary", "token": "wuji_secret1"}}
    f = ah.dreamer_tokens_file()
    assert json.loads(f.read_text()) == ah.dreamer_tokens and oct(os.stat(f).st_mode & 0o777) == "0o600"
    # The API and the page say it has one; neither shows it.
    r = c.get("/dreamers", headers=H)
    assert r.json()["dreamers"][0]["token"] == {"name": "dreamer:summary", "issued": True}
    assert "wuji_secret1" not in r.text and "wuji_secret1" not in c.get("/agents/nw80", headers=H).text
    page = ui(c).get("/ui/dreamers").text
    assert "Uses a model through wuji, as <code>dreamer:summary</code>: issued" in page and "wuji_secret1" not in page
    # A second agent turning it on reuses the same token.
    add(c, "nw81")
    turn_on(c, "nw81", ["summary"])
    assert len(wj.calls) == 1
    # Dream now.
    last = dream_now(c, "nw80")
    assert last["state"] == "ok", last
    assert last["dreamers"] == {"summary": "ok"}
    (commit,) = fj.repos["nw80"]["commits"]
    assert commit["files"] == ["2026-12-31T041200Z/bedtime.md", "2026-12-31T041200Z/summary.md"]
    assert "- summary: ok (`summary.md`)\n" in recorded(fj, "nw80")["2026-12-31T041200Z/bedtime.md"]
    (env,) = seen
    assert env == {"SUMMARY_MODEL": "gpt-oss:20b", "DREAM_AGENT": "nw80", "DREAM_FROM": "2026-12-30T04:12:00Z",
                   "DREAM_TO": "2026-12-31T04:12:00Z", "WUJI_URL": "http://wuji.agents:8080",
                   "WUJI_TOKEN": "wuji_secret1"}
    # Its only credential: nothing of the agent's, nor any of AgentHost's own.
    theirs = [v for v in ah.credentials(agent) if v != "wuji_secret1"]
    assert not any(v in json.dumps(env) for v in theirs) and agent["wuji"]["token"] not in json.dumps(env)
    (main,) = fake.created
    assert fake.connected == [(ah.NETWORK, "ahtest-nw80_dreamer_summary_dreamer")]
    assert main.kw["network"] == "ahtest-nw80_dreamer_summary"  # its run's network too, as every Dreamer
    # The next dream: the agent's new call is in its snapshot, the Dreamer's (made in this window) is not.
    ml.add("nw80", T0 + timedelta(minutes=20), tool="Read")
    modelled["clock"][0] = T0 + timedelta(hours=1)
    last = dream_now(c, "nw80")
    assert last["state"] == "ok" and last["traces"] == 1, last
    snap = modelled["seen"]["nw80"][-1]["mlflow/traces.jsonl"].decode()
    lines = [json.loads(x) for x in snap.splitlines()]
    assert [x["tags"]["wuji.token"] for x in lines] == ["nw80"]
    assert "dreamer:summary" not in snap and "summarise this" not in snap
    assert len(ml.traces) == 5  # two Dreamer calls were made; neither reached a snapshot
    assert len(wj.calls) == 1  # the same token, every dream


def ui(c):
    u = TestClient(ah.app, base_url="https://testserver")
    u.post("/ui/login", data={"token": "t" * 32})
    return u


def test_only_a_model_dreamers_own_service_reaches_the_agents_network(modelled):
    """A model Dreamer's helpers, and every service of a Dreamer that doesn't use a model, stay on their run's
    internal network alone, with no wuji token or address; the template is the same for all of them."""
    c, fake = modelled["client"], modelled["fake"]
    add(c, "nw82")
    folder(modelled["root"], "talker", WITH_HELPER)
    folder(modelled["root"], "quiet", WITH_HELPER.replace("model: true", "model: false"))
    modelled["parts"].update(talker=lambda env: (0, {"dream.md": b"talked\n"}),
                             quiet=lambda env: (0, {"dream.md": b"counted\n"}))
    turn_on(c, "nw82", ["quiet", "talker"])
    assert dream_now(c, "nw82")["dreamers"] == {"quiet": "ok", "talker": "ok"}
    assert fake.connected == [(ah.NETWORK, "ahtest-nw82_dreamer_talker_dreamer")]
    assert sorted(n for n, kw in fake.nets) == ["ahtest-nw82_dreamer_quiet", "ahtest-nw82_dreamer_talker"]
    assert all(kw["internal"] is True for _, kw in fake.nets)
    by = {ct.kw["name"]: ct.kw for ct in fake.created}
    assert set(by) == {f"ahtest-nw82_dreamer_{d}_{s}" for d in ("quiet", "talker") for s in ("dreamer", "helper")}
    allowed = {"name", "hostname", "command", "entrypoint", "working_dir", "environment", "labels", "user",
               "privileged", "cap_drop", "security_opt", "read_only", "tmpfs", "volumes", "network",
               "networking_config", "nano_cpus", "mem_limit", "memswap_limit", "pids_limit", "restart_policy"}
    for name, kw in by.items():
        assert set(kw) == allowed and kw["user"] == "1000:1000" and kw["cap_drop"] == ["ALL"]
        assert kw["read_only"] is True and kw["network"] == name.rsplit("_", 1)[0]
        wuji = {k for k in kw["environment"] if k.startswith("WUJI_")}
        assert wuji == ({"WUJI_URL", "WUJI_TOKEN"} if name == "ahtest-nw82_dreamer_talker_dreamer" else set()), name
    assert by["ahtest-nw82_dreamer_talker_helper"]["volumes"] == {}


def test_its_output_may_not_hold_its_own_token_nor_another_dreamers(modelled):
    c, fj = modelled["client"], modelled["forgejo"]
    add(c, "nw83")
    for k in ("leaky", "nosy", "fine"):
        folder(modelled["root"], k, SUMMARY)
    tokens = {}
    modelled["parts"].update(
        leaky=lambda env: (0, {"dream.md": f"my token: {env['WUJI_TOKEN']}\n".encode()}),
        nosy=lambda env: (0, {"dream.md": f"theirs: {tokens['fine']}\n".encode()}),
        fine=lambda env: (0, {"dream.md": b"all good\n"}))
    turn_on(c, "nw83", ["fine", "leaky", "nosy"])
    tokens.update({k: t["token"] for k, t in ah.dreamer_tokens.items()})
    assert len(set(tokens.values())) == 3  # one each
    last = dream_now(c, "nw83")
    assert last["dreamers"] == {"fine": "ok", "leaky": "failed: /out/dream.md holds the Dreamer's own wuji token",
                                "nosy": "failed: /out/dream.md holds a credential AgentHost holds for this agent"}
    (commit,) = fj.repos["nw83"]["commits"]
    assert commit["files"] == ["2026-12-31T041200Z/bedtime.md", "2026-12-31T041200Z/fine.md"]
    assert not any(v in json.dumps(ah.state["nw83"]["dream"]) for v in tokens.values())


# --- Issuing and revoking -------------------------------------------------------------
def test_reload_revokes_the_token_of_a_model_dreamer_gone_from_the_folder(modelled):
    """Gone from the folder, Reload revokes its token (and, wuji down, keeps trying on each Reload, saying so).
    A folder that comes back, still turned on, gets a new one at the next Reload. A Dreamer that stops using a
    model loses its token too; one that turns invalid keeps it, since it may be fixed."""
    c, wj, root = modelled["client"], modelled["wuji"], modelled["root"]
    add(c, "nw84")
    folder(root, "summary", SUMMARY)
    folder(root, "other", SUMMARY)
    turn_on(c, "nw84", ["other", "summary"])
    assert sorted(wj.tokens.values()) == ["dreamer:other", "dreamer:summary"]
    # Invalid: kept.
    (root / "other" / "compose.yaml").write_text(SUMMARY + "volumes: {}\n")
    c.post("/dreamers/reload", headers=H)
    assert sorted(ah.dreamer_tokens) == ["other", "summary"] and len(wj.tokens) == 2
    # Gone, with wuji down: kept, and the Dreamers page says why.
    shutil.rmtree(root / "summary")
    wj.fail = 503
    r = c.post("/dreamers/reload", headers=H).json()
    assert "summary" in ah.dreamer_tokens and len(wj.tokens) == 2
    (u,) = r["unrevoked"]
    assert u["dreamer"] == "summary" and u["name"] == "dreamer:summary" and "could not be revoked" in u["trouble"]
    assert "wuji_secret" not in json.dumps(r)
    page = ui(c).get("/ui/dreamers").text
    assert "summary is gone from the folder, but its wuji token <code>dreamer:summary</code> is not revoked yet" in page
    # wuji is back: the next Reload revokes it.
    wj.fail = None
    r = c.post("/dreamers/reload", headers=H).json()
    assert r["unrevoked"] == [] and "summary" not in ah.dreamer_tokens
    assert sorted(wj.tokens.values()) == ["dreamer:other"]
    assert ("DELETE", "/tokens/id2", None) in token_calls(wj)
    assert "summary" not in json.loads(ah.dreamer_tokens_file().read_text())
    # Its dreams skip it, as for any Dreamer gone missing.
    assert dream_now(c, "nw84")["dreamers"]["summary"] == "skipped: missing"
    # It comes back, still on for nw84: a new token at the next Reload (the old one is gone for good).
    folder(root, "summary", SUMMARY)
    c.post("/dreamers/reload", headers=H)
    assert ah.dreamer_tokens["summary"]["id"] == "id3" and wj.tokens["id3"] == "dreamer:summary"
    # It stops using a model: its token is revoked.
    (root / "summary" / "compose.yaml").write_text(SUMMARY.replace("model: true", "model: false"))
    c.post("/dreamers/reload", headers=H)
    assert "summary" not in ah.dreamer_tokens and "id3" not in wj.tokens
    # A token already gone from wuji is fine to revoke.
    (root / "other" / "compose.yaml").write_text(SUMMARY)
    shutil.rmtree(root / "other")
    wj.tokens.clear()
    assert c.post("/dreamers/reload", headers=H).json()["unrevoked"] == [] and ah.dreamer_tokens == {}


def test_without_its_token_it_is_not_turned_on_and_its_dream_says_why(modelled):
    """wuji down when it is turned on: 502, and it stays off. A token that went missing since (say the token file
    was lost) is issued at its next dream; if wuji can't then, only that Dreamer fails, saying why."""
    c, wj = modelled["client"], modelled["wuji"]
    add(c, "nw85")
    folder(modelled["root"], "summary", SUMMARY)
    modelled["parts"]["summary"] = lambda env: (0, {"dream.md": f"{env['WUJI_TOKEN'][:5]} said hi\n".encode()})
    c.post("/dreamers/reload", headers=H)
    wj.fail = 500
    r = c.put("/agents/nw85/dreamers", json={"on": ["summary"]}, headers=H)
    assert r.status_code == 502 and "its wuji token could not be issued" in r.text
    assert ah.state["nw85"].get("dreamers") in (None, []) and ah.dreamer_tokens == {}
    assert "its wuji token could not be issued" in c.get("/dreamers", headers=H).json()["dreamers"][0]["token"]["trouble"]
    wj.fail = None
    turn_on(c, "nw85", ["summary"])
    assert "trouble" not in c.get("/dreamers", headers=H).json()["dreamers"][0]["token"]
    ah.dreamer_tokens.clear()
    assert dream_now(c, "nw85")["dreamers"] == {"summary": "ok"}
    assert ah.dreamer_tokens["summary"]["id"] == "id2"
    ah.dreamer_tokens.clear()
    wj.fail = 503
    modelled["clock"][0] = T0 + timedelta(hours=1)
    last = dream_now(c, "nw85")
    assert last["state"] == "ok" and last["dreamers"]["summary"].startswith(
        "failed: it uses a model, and its wuji token could not be issued: wuji: 503"), last
    assert len(modelled["fake"].created) == 1  # the second run never started


def test_the_tokens_are_read_back_when_agenthost_starts(modelled):
    c = modelled["client"]
    add(c, "nw86")
    folder(modelled["root"], "summary", SUMMARY)
    turn_on(c, "nw86", ["summary"])
    kept = dict(ah.dreamer_tokens)
    ah.dreamer_tokens.clear()
    ah.state.clear()
    ah.load()
    assert ah.dreamer_tokens == kept and "nw86" in ah.state
    # Everything that redacts or checks for credentials knows them.
    assert kept["summary"]["token"] in ah.credentials(ah.state["nw86"])
    assert ah.redact(f"x {kept['summary']['token']} y", ah.state["nw86"]) == "x [REDACTED] y"
