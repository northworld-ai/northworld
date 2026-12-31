# SPDX-License-Identifier: AGPL-3.0-only
"""State: the record of every agent (agents.json) and what AgentHost holds in memory, the Spec a caller sends, and the
audit log."""
import json
import logging
import os
import threading
from pathlib import Path

from fastapi import HTTPException
from pydantic import BaseModel, ConfigDict, Field, field_validator, model_validator

from agenthost.config import (
    AGENT_NAME, ENV_DENY, ENV_NAME, HARNESSES, MODEL_NAME, PREFIX, RESERVED_AGENT_NAMES, SECRET_NAME, STATE,
    WUJI_CLAUDE_OWNED, own_credentials,
)


log = logging.getLogger("agenthost")
logging.basicConfig(level=logging.INFO, format="%(asctime)s %(message)s")
lock = threading.RLock()  # serialises every mutation of state and containers
# name -> {"spec": {...}, "secrets": {...}, "forgejo": {"user", "email", "token"} | None,  (its forge user)
#          "ssh_key": {"user", "key", "id"} | None,  (the public key registered on that user)
#          "wuji": {"id", "token"} | None, "multica": {"email", "token", "token_id"} | None,
#          "last_error": str | None, "deleting": True while delete has credentials left to revoke,
#          "stopped": True while it is stopped here (Stop sets it, Start and Restart clear it),
#          "setup": {"forgejo_team": {"state", "detail"}, "multica_agent": {"state", "detail"},
#                    "dreams": {"state", "detail"}},
#          "dream": {"to": the window end of its last recorded dream (where the next one starts) | None,
#                    "last": {"id", "state", "step", "detail", "started", "finished", "from", "to",
#                             "traces", "dreamers": {dreamer: outcome}} | None},  (see dreams/bedtime.py)
#          "dreamers": [the names of the Dreamers turned on for it],  (see dreams/dreamers.py; not in its config)
#          "schedule": {"every_hours": N, "since"} | {"daily_at": "HH:MM"}, each with "next" (when its next
#                      dream is due) and "tick" (what its last due time did) | absent: Dream now only}
#                      (see dreams/schedules.py; not in its config)
# On disk (save): {"_format": 1, "agents": <this map>}; a file without "_format"
# (an agent name can never contain "_") is the map itself.
state: dict[str, dict] = {}
workers: dict[str, threading.Thread] = {}  # name -> the thread finishing its setup step 3 (setup.py)
dreaming: dict[str, threading.Thread] = {}  # name -> the thread running its dream
# The Dreamers in DREAMERS_DIR, as last read (load_dreamers): folder name -> what parse_dreamer made of it,
# or {"name", "dir", "error"} for one that can't be used. `dreamers_read` says when, and any trouble.
dreamer_registry: dict[str, dict] = {}
dreamers_read: dict = {"at": None, "error": None}
# Each model Dreamer's own wuji token (see dreams/dreamers.py): Dreamer name -> {"id", "name", "token"},
# kept in dreamer_tokens_file() (no agent's: it isn't in STATE), and what last went wrong issuing or revoking one.
dreamer_tokens: dict[str, dict] = {}
dreamer_token_trouble: dict[str, str] = {}


# --- Input -------------------------------------------------------------------
class Spec(BaseModel):
    model_config = ConfigDict(extra="forbid")
    name: str = Field(pattern=AGENT_NAME)
    env: dict[str, str] = {}
    secrets: dict[str, str] = {}
    cpus: float = Field(1.0, gt=0)
    memory_mb: int = Field(2048, ge=256)
    # How it works on the board. Empty: Claude Code when there is a Claude login, else OpenCode; and
    # that harness's default model. Both are fixed when the agent is added.
    harness: str | None = None
    model: str | None = Field(None, pattern=MODEL_NAME)

    @field_validator("name")
    @classmethod
    def _not_a_service(cls, v):
        # An agent's container has its name as hostname, which Docker answers on the agents' network.
        if v in RESERVED_AGENT_NAMES:
            raise ValueError(f"{v!r} is the name of one of Northworld's services, and an agent with it would "
                             "take that name on the agents' network: pick another")
        # Its container is PREFIX-<name> (fleet.cname), on that network too.
        if v.startswith(PREFIX + "-"):
            raise ValueError(f"{v!r} starts with {PREFIX}-, as agents' containers are named, and an agent with it "
                             "could take another agent's container name on the agents' network: pick another")
        return v

    @field_validator("harness")
    @classmethod
    def _harness(cls, v):
        if v is not None and v not in HARNESSES:
            raise ValueError(f"unknown harness {v!r}: one of {', '.join(HARNESSES)}")
        return v

    @field_validator("env", "secrets")
    @classmethod
    def _env(cls, v):
        if len(v) > 64:
            raise ValueError("too many variables")
        for k, val in v.items():
            if not ENV_NAME.fullmatch(k) or ENV_DENY.match(k):
                raise ValueError(f"variable not allowed: {k}")
            if len(val) > 8192 or "\0" in val:
                raise ValueError(f"invalid value for {k}")
        return v

    @field_validator("env")
    @classmethod
    def _no_secrets_in_env(cls, v):
        for k in v:
            if SECRET_NAME.search(k):
                raise ValueError(f"{k} looks like a credential: put it under secrets (Credentials in the UI), "
                                 "not env, which is shown on the agent page")
        return v

    @model_validator(mode="after")
    def _wuji_owns_claude_vars(self):
        for k in [*self.env, *self.secrets]:
            if k in WUJI_CLAUDE_OWNED:
                raise ValueError(f"variable not allowed: {k} is set by AgentHost")
        return self


# --- State -------------------------------------------------------------------
def load():
    if STATE.exists():
        raw = json.loads(STATE.read_text())
        state.update(raw["agents"] if isinstance(raw, dict) and "_format" in raw else raw)
    if dreamer_tokens_file().exists():
        dreamer_tokens.update(json.loads(dreamer_tokens_file().read_text()))


def dreamer_tokens_file() -> Path:
    """The model Dreamers' wuji tokens: next to the state file, as private as it."""
    return STATE.with_name("dreamer-tokens.json")


def default_harness() -> str:
    """The first harness that is ready (the table's order), else the first."""
    return next((h for h, v in HARNESSES.items() if v["ready"]()), next(iter(HARNESSES)))


def resolve_harness(spec: Spec) -> tuple[str, str]:
    """The agent's harness and model, defaults filled in. 422 if this AgentHost can't run the harness."""
    h = spec.harness or default_harness()
    if not HARNESSES[h]["ready"]():
        raise HTTPException(422, f"{HARNESSES[h]['title']} needs {HARNESSES[h]['needs']}")
    return h, spec.model or HARNESSES[h]["model"]


def save(what: dict | None = None, path: Path | None = None):
    """Write the state file, versioned (or `what` as it is to `path`): mode 0600, replaced whole, never half-written."""
    what, path = ({"_format": 1, "agents": state}, STATE) if what is None else (what, path)
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_suffix(".tmp")
    fd = os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
    with os.fdopen(fd, "w") as f:
        json.dump(what, f, indent=1)
    os.replace(tmp, path)


def save_dreamer_tokens():
    save(dreamer_tokens, dreamer_tokens_file())


def get(name: str) -> dict:
    if name not in state:
        raise HTTPException(404, "no such agent")
    return state[name]


def credentials(a: dict) -> list[str]:
    """Every credential AgentHost holds that agent `a` has, or that is AgentHost's own (the model Dreamers'
    wuji tokens included)."""
    from agenthost.setup import CREDENTIALS  # here, not at the top: setup imports the roles, and they import state
    held = ((a.get(k) or {}).get("token") for k in CREDENTIALS)  # each role's, of the agent's own
    return [v for v in [*a["secrets"].values(), *held, *own_credentials(),
                        *(t.get("token") for t in list(dreamer_tokens.values()))] if v]


def scrub(text: str, secrets: list[str]) -> tuple[str, int]:
    """`text` with each of `secrets` replaced by [REDACTED] wherever it appears, and how many were."""
    count = 0
    for v in secrets:
        if v in text:
            count += text.count(v)
            text = text.replace(v, "[REDACTED]")
    return text, count


def redact(text: str, a: dict) -> str:
    """`text` with every credential AgentHost holds for agent `a` replaced by [REDACTED]."""
    return scrub(text, credentials(a))[0]


def audit(action: str, name: str | None, error: str | None = None):
    log.info(json.dumps({"audit": action, "agent": name, "ok": error is None, "error": error}))
