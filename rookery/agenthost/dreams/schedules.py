# SPDX-License-Identifier: AGPL-3.0-only
"""Schedules: dreams on their own, and the scheduler thread that starts them."""
import threading
from datetime import datetime, timedelta, timezone

from fastapi import HTTPException
from pydantic import BaseModel, ConfigDict, Field, model_validator

from agenthost.config import DREAM_EVERY_MAX_HOURS, DREAM_SCHEDULE_POLL, DREAM_TZ, DREAM_TZ_NAME
from agenthost.dreams import dream_configured, is_dreaming, now, parse_utc, utc
from agenthost.dreams.bedtime import start_dream
from agenthost.state import audit, lock, log, save, state


# --- Schedules: dreams on their own -------------------------------------------
# An agent may have a schedule (PUT /agents/{name}/schedule, or its page): every N hours, counted from when
# the schedule was saved, or daily at a time of day in DREAM_TZ. It is in the agent's record, never in its
# container's config. AgentHost's own scheduler thread (no cron, no other service) looks every
# DREAM_SCHEDULE_POLL seconds whether an agent's `next` time has come, and if it has starts the same dream
# Dream now does (start_dream), so bedtime's rules hold as they are: a busy agent's dream is skipped at
# the deadline, never forced, and one you stopped dreams and stays stopped. A due time that finds a dream
# running is skipped, and says so. Then `next` is the schedule's first time after now, never the one after
# `next`: AgentHost down across several due times makes one dream when it is back, not one for each.
# `next` is kept in agents.json, so a restart neither loses it nor fires it again.
DAILY_AT = r"^([01][0-9]|2[0-3]):[0-5][0-9]$"


class Schedule(BaseModel):
    """At most one of the two; neither turns the schedule off."""
    model_config = ConfigDict(extra="forbid")
    every_hours: int | None = Field(None, ge=1, le=DREAM_EVERY_MAX_HOURS)
    daily_at: str | None = Field(None, pattern=DAILY_AT)  # HH:MM, in DREAM_TZ

    @model_validator(mode="after")
    def _one(self):
        if self.every_hours is not None and self.daily_at is not None:
            raise ValueError("a schedule is every_hours or daily_at, not both")
        return self


def next_dream_at(sch: dict, after: datetime) -> datetime:
    """The schedule's first time strictly after `after` (UTC). Every N hours: since + k*N h. Daily: the
    time of day in DREAM_TZ; a time a clock change skips is taken with the offset from before it (02:30
    on the night the clocks go forward is 03:30), one it repeats is its first."""
    if sch.get("every_hours"):
        since, step = parse_utc(sch["since"]), timedelta(hours=sch["every_hours"])
        return since + step * (max(0, (after - since) // step) + 1)
    hh, mm = map(int, sch["daily_at"].split(":"))
    day = after.astimezone(DREAM_TZ).date()
    while True:
        t = datetime(day.year, day.month, day.day, hh, mm, tzinfo=DREAM_TZ).astimezone(timezone.utc)
        if t > after:
            return t
        day += timedelta(days=1)


def schedule_text(sch: dict | None) -> str:
    if not sch:
        return "off"
    if sch.get("every_hours"):
        return f"every {sch['every_hours']} h (from {sch['since']})"
    return f"daily at {sch['daily_at']} {DREAM_TZ_NAME}"


def schedule_due(n: str, at: datetime):
    """One look at agent `n` (the lock held): if its next time has come, start its dream (or skip this
    time, and say why), then move `next` past `at`."""
    a = state[n]
    sch = a.get("schedule")
    if not sch or a.get("deleting"):
        return
    if not sch.get("next"):
        sch["next"] = utc(next_dream_at(sch, at))
        save()
        return
    due = parse_utc(sch["next"])
    if at < due:
        return
    times, t = 0, due  # how many of its times went by: more than one when AgentHost was down
    while t <= at and times < 10_000:
        times, t = times + 1, next_dream_at(sch, t)
    sch["next"] = utc(t if t > at else next_dream_at(sch, at))
    tick = {"at": utc(due), "looked": utc(at)}
    if times > 1:
        tick["missed"] = times - 1
    if is_dreaming(n):
        tick |= {"state": "skipped", "detail": "a dream was already running (one at a time)"}
    elif not dream_configured():
        tick |= {"state": "skipped", "detail": "dreams are off on this AgentHost (MLFLOW_URL and "
                                               "FORGEJO_DREAMS_TOKEN)"}
    else:
        try:
            tick |= {"state": "started", "started": start_dream(n, "schedule")}
        except HTTPException as e:
            tick |= {"state": "skipped", "detail": str(e.detail)}
    sch["tick"] = tick
    save()
    audit("dream-scheduled", n, None if tick["state"] == "started" else f"skipped: {tick['detail']}")


def schedule_tick(at: datetime | None = None):
    """One look of the scheduler at every agent with a schedule."""
    at = at or now()
    with lock:
        for n in list(state):
            try:
                schedule_due(n, at)
            except Exception:  # noqa: BLE001 - one agent's trouble never stops the others' schedules
                log.exception("schedule of %s", n)


def scheduler(stop: threading.Event):
    """AgentHost's scheduler thread: a look every DREAM_SCHEDULE_POLL seconds, until AgentHost stops."""
    while not stop.wait(DREAM_SCHEDULE_POLL):
        schedule_tick()


def schedule_view(a: dict) -> dict | None:
    """Its schedule, when its next dream is due, and what its last due time did; None when it has none."""
    if not (sch := a.get("schedule")):
        return None
    return {k: sch.get(k) for k in ("every_hours", "since", "daily_at", "next", "tick") if sch.get(k) is not None} \
        | {"tz": DREAM_TZ_NAME, "text": schedule_text(sch)}
