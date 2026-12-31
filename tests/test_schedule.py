# SPDX-License-Identifier: AGPL-3.0-only
"""Scheduled dreams: an agent's own schedule (every N hours, or daily at a time) starts the same dream Dream
now does, from AgentHost's own scheduler; a due time that finds a dream running is skipped, and AgentHost
down across several due times makes one dream when it is back, not one for each.

No Docker daemon: test_bedtime.py's `dreamy` world, with its clock. The scheduler's looks are called
directly (schedule_tick), at the clock's time; one test runs the scheduler thread itself.
"""
import json
import threading
import time
from datetime import datetime, timedelta

import pytest

from test_bedtime import T0, add, dreamy, recorded, wait_dream  # noqa: F401
from test_setup import H, TestClient, ah, world  # noqa: F401


def at(s: str) -> datetime:
    return ah.parse_utc(s)


def put(c, n, body, code=200):
    r = c.put(f"/agents/{n}/schedule", json=body, headers=H)
    assert r.status_code == code, r.text
    return r.json()


def last_of(n: str) -> dict | None:
    return (ah.state[n].get("dream") or {}).get("last")


def tick(clock, t):
    clock[0] = t
    ah.schedule_tick()


@pytest.fixture
def new_york(monkeypatch):
    monkeypatch.setattr(ah, "DREAM_TZ", ah.ZoneInfo("America/New_York"))
    monkeypatch.setattr(ah, "DREAM_TZ_NAME", "America/New_York")


# --- The next time ---------------------------------------------------------------
def test_next_run_every_n_hours():
    """Every N hours counts from when the schedule was saved, on a fixed grid: the first time strictly after."""
    sch = {"every_hours": 6, "since": "2026-12-31T04:12:00Z"}
    assert ah.next_dream_at(sch, at("2026-12-31T04:12:00Z")) == at("2026-12-31T10:12:00Z")
    assert ah.next_dream_at(sch, at("2026-12-31T10:11:59Z")) == at("2026-12-31T10:12:00Z")
    assert ah.next_dream_at(sch, at("2026-12-31T10:12:00Z")) == at("2026-12-31T16:12:00Z")  # strictly after
    assert ah.next_dream_at(sch, at("2027-01-02T03:00:00Z")) == at("2027-01-02T04:12:00Z")  # 8 times later
    assert ah.next_dream_at(sch, at("2026-12-30T00:00:00Z")) == at("2026-12-31T10:12:00Z")  # never before since
    assert ah.next_dream_at({"every_hours": 1, "since": "2026-12-31T04:12:00Z"},
                            at("2026-12-31T04:30:00Z")) == at("2026-12-31T05:12:00Z")


def test_next_run_daily_utc():
    sch = {"daily_at": "03:00"}
    assert ah.next_dream_at(sch, at("2026-12-31T02:59:00Z")) == at("2026-12-31T03:00:00Z")
    assert ah.next_dream_at(sch, at("2026-12-31T03:00:00Z")) == at("2027-01-01T03:00:00Z")
    assert ah.next_dream_at(sch, at("2026-12-31T23:59:00Z")) == at("2027-01-01T03:00:00Z")  # across midnight


def test_next_run_daily_in_the_time_zone(new_york):
    """A daily time is in AGENTHOST_DREAM_TZ, clock changes included."""
    assert ah.next_dream_at({"daily_at": "03:00"}, at("2026-12-31T04:12:00Z")) == at("2026-12-31T08:00:00Z")
    # 23:30 in New York is already the next day in UTC: today's 23:30 local, not tomorrow's.
    assert ah.next_dream_at({"daily_at": "23:30"}, at("2027-01-01T02:00:00Z")) == at("2027-01-01T04:30:00Z")
    # 8 March 2026: 02:00 to 03:00 doesn't happen. 02:30 is taken with the offset from before (03:30 EDT).
    gap = {"daily_at": "02:30"}
    assert ah.next_dream_at(gap, at("2026-03-08T05:00:00Z")) == at("2026-03-08T07:30:00Z")
    assert ah.next_dream_at(gap, at("2026-03-08T07:30:00Z")) == at("2026-03-09T06:30:00Z")  # EDT from now on
    # 1 November 2026: 01:00 to 02:00 happens twice. 01:30 is its first, once.
    twice = {"daily_at": "01:30"}
    assert ah.next_dream_at(twice, at("2026-11-01T04:00:00Z")) == at("2026-11-01T05:30:00Z")
    assert ah.next_dream_at(twice, at("2026-11-01T05:30:00Z")) == at("2026-11-02T06:30:00Z")


def test_an_unknown_time_zone_is_utc_and_says_so():
    tz, error = ah.dream_tz("Mars/Olympus_Mons")
    assert tz == ah.ZoneInfo("UTC") and "AGENTHOST_DREAM_TZ='Mars/Olympus_Mons' is not a time zone" in error
    assert ah.dream_tz("Europe/Berlin") == (ah.ZoneInfo("Europe/Berlin"), None)


# --- Setting it ------------------------------------------------------------------
def test_set_schedule_is_kept_out_of_the_container(dreamy):
    """Setting, changing or clearing it never touches the container; it is kept in agents.json."""
    c, dk = dreamy["client"], dreamy["docker"]
    add(c, "nw70")
    assert c.get("/agents/nw70", headers=H).json()["dream"]["schedule"] is None
    dk.events.clear()
    env = ah.container_env("nw70")
    v = put(c, "nw70", {"every_hours": 6})["dream"]["schedule"]
    assert v == {"every_hours": 6, "since": "2026-12-31T04:12:00Z", "next": "2026-12-31T10:12:00Z",
                 "tz": "UTC", "text": "every 6 h (from 2026-12-31T04:12:00Z)"}
    assert json.loads(ah.STATE.read_text())["nw70"]["schedule"]["next"] == "2026-12-31T10:12:00Z"
    v = put(c, "nw70", {"daily_at": "03:00"})["dream"]["schedule"]
    assert v["next"] == "2027-01-01T03:00:00Z" and v["text"] == "daily at 03:00 UTC" and "since" not in v
    assert put(c, "nw70", {})["dream"]["schedule"] is None
    # The config hash is made from env, image, limits and mounts: the schedule is in none of them.
    assert dk.events == [] and "nw70" in dk.running and ah.container_env("nw70") == env


def test_set_schedule_refuses_what_it_cant_do(dreamy, monkeypatch):
    c = dreamy["client"]
    add(c, "nw71")
    for body in ({"every_hours": 0}, {"every_hours": 169}, {"daily_at": "24:00"}, {"daily_at": "3:00"},
                 {"every_hours": 6, "daily_at": "03:00"}, {"cron": "* * * * *"}):
        put(c, "nw71", body, 422)
    assert c.put("/agents/nope/schedule", json={}, headers=H).status_code == 404
    assert c.put("/agents/nw71/schedule", json={}).status_code == 401
    monkeypatch.setattr(ah, "MLFLOW_URL", "")
    assert "MLFLOW_URL" in put(c, "nw71", {"every_hours": 6}, 422)["detail"]
    put(c, "nw71", {})  # turning it off always works


# --- Dreaming on it --------------------------------------------------------------
def test_every_n_hours_dreams_on_its_own(dreamy):
    """Each due time starts a dream, by the schedule; each window starts where the last ended."""
    c, fj, ml, clock = dreamy["client"], dreamy["forgejo"], dreamy["mlflow"], dreamy["clock"]
    add(c, "nw72")
    put(c, "nw72", {"every_hours": 6})
    ml.add("nw72", T0 + timedelta(hours=1))
    tick(clock, T0 + timedelta(hours=5, minutes=59))
    assert not ah.is_dreaming("nw72") and last_of("nw72") is None
    tick(clock, T0 + timedelta(hours=6, seconds=20))
    first = wait_dream("nw72")
    assert first["state"] == "ok" and first["by"] == "schedule" and first["traces"] == 1
    assert first["from"] == "2026-12-30T10:12:20Z" and first["to"] == "2026-12-31T10:12:20Z"
    sch = ah.state["nw72"]["schedule"]
    assert sch["next"] == "2026-12-31T16:12:00Z"  # on the grid, not 6 h after it looked
    assert sch["tick"] == {"at": "2026-12-31T10:12:00Z", "looked": "2026-12-31T10:12:20Z", "state": "ok",
                           "started": "2026-12-31T10:12:20Z"}
    ml.add("nw72", T0 + timedelta(hours=8))
    tick(clock, T0 + timedelta(hours=12))
    second = wait_dream("nw72")
    assert second["state"] == "ok" and second["from"] == first["to"] and second["traces"] == 1
    assert sorted(recorded(fj, "nw72")) == ["2026-12-31T101220Z/bedtime.md", "2026-12-31T161200Z/bedtime.md"]
    assert ah.state["nw72"]["schedule"]["next"] == "2026-12-31T22:12:00Z"


def test_a_due_time_during_a_dream_is_skipped(dreamy):
    """A dream is running (Dream now, its agent busy) when the time comes: that time is skipped and says so,
    and `next` moves on; the running dream is left alone."""
    c, mu, clock = dreamy["client"], dreamy["multica"], dreamy["clock"]
    add(c, "nw73")
    put(c, "nw73", {"every_hours": 6})
    mu.runtimes.append(("agenthost-nw73", "claude"))
    task = {"id": "t1", "runtime_id": "rt-agenthost-nw73-claude", "status": "running", "issue_identifier": "PRAX-9"}
    mu.tasks = [task]
    assert c.post("/agents/nw73/dream", headers=H).status_code == 202
    tick(clock, T0 + timedelta(hours=6))
    sch = ah.state["nw73"]["schedule"]
    assert sch["tick"] == {"at": "2026-12-31T10:12:00Z", "looked": "2026-12-31T10:12:00Z", "state": "skipped",
                           "detail": "a dream was already running (one at a time)"}
    assert sch["next"] == "2026-12-31T16:12:00Z"
    assert last_of("nw73")["by"] == "dream now"  # the one running is Dream now's
    task["status"] = "completed"
    assert wait_dream("nw73")["state"] == "ok"
    assert ah.state["nw73"]["schedule"]["tick"]["state"] == "skipped"  # that dream wasn't the schedule's
    page = ui(c).get("/ui/agents/nw73").text
    assert '<span class="s s-waiting">skipped</span> 2026-12-31T10:12:00Z · a dream was already running' in page


def test_a_busy_agent_on_schedule_is_skipped_at_the_deadline(dreamy, monkeypatch):
    """The safe stop holds for a scheduled dream: a busy agent's task is left alone, the dream is skipped at
    the deadline, and its due time shows that."""
    c, dk, mu, clock = dreamy["client"], dreamy["docker"], dreamy["multica"], dreamy["clock"]
    monkeypatch.setattr(ah, "DREAM_DEADLINE", 0.2)
    add(c, "nw74")
    put(c, "nw74", {"daily_at": "05:00"})
    mu.runtimes.append(("agenthost-nw74", "claude"))
    mu.tasks = [{"id": "t1", "runtime_id": "rt-agenthost-nw74-claude", "status": "running",
                 "issue_identifier": "PRAX-12"}]
    dk.events.clear()
    tick(clock, at("2026-12-31T05:00:00Z"))
    last = wait_dream("nw74")
    assert last["state"] == "skipped" and last["by"] == "schedule" and dk.events == []
    tick_ = ah.state["nw74"]["schedule"]["tick"]
    assert tick_["state"] == "skipped" and tick_["detail"].startswith("still busy (PRAX-12) at the deadline")
    assert ah.state["nw74"]["dream"]["to"] is None  # the window didn't move
    assert ah.state["nw74"]["schedule"]["next"] == "2027-01-01T05:00:00Z"
    page = ui(c).get("/ui/agents/nw74").text
    assert '<span class="s s-waiting">skipped</span> 2026-12-31T05:00:00Z · still busy (PRAX-12)' in page


def test_one_catch_up_after_being_down_and_none_after_a_restart(dreamy):
    """AgentHost was down across five due times: one dream when it is back, and `next` the first time after
    now. A restart (state read again from agents.json) keeps the schedule and fires nothing more."""
    c, fj, clock = dreamy["client"], dreamy["forgejo"], dreamy["clock"]
    add(c, "nw75")
    put(c, "nw75", {"every_hours": 6})
    tick(clock, T0 + timedelta(hours=31))  # 10:12, 16:12, 22:12, 04:12 and 10:12 went by
    wait_dream("nw75")
    assert len(recorded(fj, "nw75")) == 1
    sch = ah.state["nw75"]["schedule"]
    assert sch["tick"]["at"] == "2026-12-31T10:12:00Z" and sch["tick"]["missed"] == 4
    assert sch["next"] == "2027-01-01T16:12:00Z"
    page = ui(c).get("/ui/agents/nw75").text
    assert ('<span class="s s-done">ok</span> 2026-12-31T10:12:00Z · (AgentHost wasn&#x27;t running at this time '
            "and 4 more: one dream for all 5)") in page
    tick(clock, T0 + timedelta(hours=31, minutes=1))
    assert not ah.is_dreaming("nw75")
    # Restart: the state is read again, and the scheduler looks straight away. Nothing is due.
    saved = json.loads(ah.STATE.read_text())
    ah.state.clear()
    ah.load()
    assert ah.state["nw75"]["schedule"] == saved["nw75"]["schedule"]
    tick(clock, T0 + timedelta(hours=31, minutes=2))
    assert not ah.is_dreaming("nw75") and len(recorded(fj, "nw75")) == 1
    # Down again, across the next time: one dream when it is back.
    tick(clock, T0 + timedelta(hours=40))
    wait_dream("nw75")
    assert len(recorded(fj, "nw75")) == 2 and "missed" not in ah.state["nw75"]["schedule"]["tick"]
    page = ui(c).get("/ui/agents/nw75").text
    assert "Next planned dream</th><td>2027-01-01T22:12:00Z" in page


def test_an_agent_you_stopped_dreams_on_schedule_and_stays_stopped(dreamy):
    c, fj, dk, clock = dreamy["client"], dreamy["forgejo"], dreamy["docker"], dreamy["clock"]
    add(c, "nw76")
    put(c, "nw76", {"every_hours": 1})
    assert c.post("/agents/nw76/stop", headers=H).status_code == 200
    dk.events.clear()
    tick(clock, T0 + timedelta(hours=1))
    assert wait_dream("nw76")["state"] == "ok" and len(recorded(fj, "nw76")) == 1
    assert dk.events == [] and "nw76" not in dk.running and ah.state["nw76"]["stopped"]


def test_dreams_turned_off_later_skip_the_time(dreamy, monkeypatch):
    c, clock = dreamy["client"], dreamy["clock"]
    add(c, "nw77")
    put(c, "nw77", {"every_hours": 2})
    monkeypatch.setattr(ah, "MLFLOW_URL", "")
    tick(clock, T0 + timedelta(hours=2))
    tick_ = ah.state["nw77"]["schedule"]["tick"]
    assert tick_["state"] == "skipped" and "dreams are off" in tick_["detail"] and not ah.is_dreaming("nw77")


def test_one_agents_trouble_doesnt_stop_the_others(dreamy, monkeypatch):
    c, clock = dreamy["client"], dreamy["clock"]
    add(c, "nw78")
    add(c, "nw79")
    put(c, "nw78", {"every_hours": 1})
    put(c, "nw79", {"every_hours": 1})
    ah.state["nw78"]["schedule"]["next"] = "not a time"
    tick(clock, T0 + timedelta(hours=1))
    assert wait_dream("nw79")["state"] == "ok" and last_of("nw78") is None


def test_the_scheduler_thread(dreamy, monkeypatch):
    """The thread AgentHost starts: it looks every DREAM_SCHEDULE_POLL seconds, and stops when told."""
    c, clock = dreamy["client"], dreamy["clock"]
    monkeypatch.setattr(ah, "DREAM_SCHEDULE_POLL", 0.01)
    add(c, "nw80")
    put(c, "nw80", {"every_hours": 1})
    stop = threading.Event()
    t = threading.Thread(target=ah.scheduler, args=(stop,), daemon=True)
    t.start()
    try:
        time.sleep(0.1)
        assert last_of("nw80") is None
        clock[0] = T0 + timedelta(hours=1)
        deadline = time.monotonic() + 5
        while not (last_of("nw80") or {}).get("by") and time.monotonic() < deadline:
            time.sleep(0.01)
        assert wait_dream("nw80")["by"] == "schedule"
    finally:
        stop.set()
        t.join(2)
    assert not t.is_alive()


# --- The page --------------------------------------------------------------------
def ui(c):
    u = TestClient(ah.app, base_url="https://testserver")
    u.post("/ui/login", data={"token": "t" * 32})
    return u


def test_ui_schedule(dreamy, new_york):
    c = dreamy["client"]
    add(c, "nw81")
    u = ui(c)
    page = u.get("/ui/agents/nw81").text
    assert "Schedule</th><td>off: it dreams only on Dream now" in page
    assert 'action="/ui/agents/nw81/schedule"' in page and 'value="off" checked' in page
    assert "Daily at <input" in page and "America/New_York" in page
    r = u.post("/ui/agents/nw81/schedule", data={"kind": "every", "hours": "6", "at": "03:00"})
    assert "Schedule saved." in r.text and "every 6 h (from 2026-12-31T04:12:00Z)" in r.text
    assert "Next planned dream</th><td>2026-12-31T10:12:00Z (2026-12-31 05:12 America/New_York)" in r.text
    assert 'value="every" checked' in r.text and 'name="hours" min="1" max="168" value="6"' in r.text
    r = u.post("/ui/agents/nw81/schedule", data={"kind": "daily", "hours": "6", "at": "03:00"})
    assert "daily at 03:00 America/New_York" in r.text and "2026-12-31T08:00:00Z" in r.text
    r = u.post("/ui/agents/nw81/schedule", data={"kind": "every", "hours": "0", "at": "03:00"})
    assert r.status_code == 422 and "every_hours" in r.text
    assert ah.state["nw81"]["schedule"]["daily_at"] == "03:00"  # unchanged
    r = u.post("/ui/agents/nw81/schedule", data={"kind": "off"})
    assert "off: it dreams only on Dream now" in r.text and "schedule" not in ah.state["nw81"]
