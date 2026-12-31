# SPDX-License-Identifier: AGPL-3.0-only
"""Dreams: what every part of a dream shares (its clock, its record, whether one runs). Bedtime, the snapshot, the
Dreamers and the schedules are the modules of this package."""
from datetime import datetime, timezone

from agenthost.config import MLFLOW_URL
from agenthost.state import dreaming


class Skip(Exception):
    """This dream is skipped, for the reason given; nothing is recorded and the window stays."""


def utc(t: datetime) -> str:
    return t.strftime("%Y-%m-%dT%H:%M:%SZ")


def dream_id(t: datetime) -> str:
    """A dream's name: its window's end in UTC, path-safe and sortable (2026-12-31T041200Z)."""
    return t.strftime("%Y-%m-%dT%H%M%SZ")


def parse_utc(s: str) -> datetime:
    return datetime.strptime(s, "%Y-%m-%dT%H:%M:%SZ").replace(tzinfo=timezone.utc)


def now() -> datetime:
    return datetime.now(timezone.utc).replace(microsecond=0)


def dream_record(a: dict) -> dict:
    return a.setdefault("dream", {"to": None, "last": None})


def dream_configured() -> bool:
    """Dreams need MLflow, where the agent's model calls are (the dreams repository is always there)."""
    return bool(MLFLOW_URL)


def is_dreaming(n: str) -> bool:
    return bool((t := dreaming.get(n)) and t.is_alive())
