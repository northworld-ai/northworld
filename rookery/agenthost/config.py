# SPDX-License-Identifier: AGPL-3.0-only
"""Configuration: everything AgentHost reads from its environment (.env), and the values derived from it."""
import os
import urllib.parse
from pathlib import Path
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

from agenthost import harnesses as harness_table
from agenthost.shared import rules


# --- Configuration (.env) ----------------------------------------------------
E = os.environ
TOKEN = E["AGENTHOST_TOKEN"]
if len(TOKEN) < 32:
    raise SystemExit("AGENTHOST_TOKEN must be at least 32 characters")
STATE = Path(E.get("AGENTHOST_STATE", "/data/agents.json"))
PREFIX = E.get("AGENTHOST_PREFIX", rules.CONTAINER_PREFIX)  # container/volume/network/image/Forgejo-user prefix
NETWORK = E.get("AGENTHOST_NETWORK", PREFIX)
MAX_AGENTS = int(E.get("AGENTHOST_MAX_AGENTS", "10"))
MAX_CPUS = float(E.get("AGENTHOST_MAX_CPUS", "4"))  # per agent
MAX_MEMORY_MB = int(E.get("AGENTHOST_MAX_MEMORY_MB", "8192"))  # per agent
TOTAL_CPUS = float(E.get("AGENTHOST_TOTAL_CPUS", os.cpu_count()))  # all agents combined
TOTAL_MEMORY_MB = int(E.get("AGENTHOST_TOTAL_MEMORY_MB",
                            os.sysconf("SC_PAGE_SIZE") * os.sysconf("SC_PHYS_PAGES") // 2**20 // 2))
PIDS_LIMIT = int(E.get("AGENTHOST_PIDS_LIMIT", "1024"))
# The compose project whose services `GET /heartbeat` reports (the Northworld home page shows
# them). When empty, the heartbeat falls back to detecting the stack this AgentHost runs in.
HEARTBEAT_STACK = E.get("AGENTHOST_HEARTBEAT_STACK", "")
# The home page of the stack this AgentHost serves (Northworld's), linked from the UI's top bar.
# Only an http(s) address is used; anything else leaves the link out.
def home_url(value: str) -> str:
    value = value.strip()
    return value if urllib.parse.urlsplit(value).scheme in ("http", "https") and "//" in value else ""


HOME_URL = home_url(E.get("AGENTHOST_HOME_URL", ""))
# Multica: each agent's container runs the stock Multica daemon, which registers a
# runtime and claims the agent's tasks. Its credential is a token of the agent's own
# Multica account (runtime-<name>, a plain member of MULTICA_WORKSPACE and nothing
# else), created here: workspace-bound and expiring, so a leaked copy is only that
# account's member access, in that workspace alone, and cannot mint tokens. The
# daemon renews it itself. MULTICA_TOKEN is AgentHost's own token (it must be able
# to invite members to MULTICA_WORKSPACE); it is used only by AgentHost and never
# enters an agent container.
MULTICA_SERVER_URL = E.get("MULTICA_SERVER_URL", "")
MULTICA_TOKEN = E.get("MULTICA_TOKEN", "")
# The container Multica's API runs in, when it is not the compose service
# `multica-api` of the project this AgentHost runs in: with no email configured,
# Multica prints each sign-in code to that container's logs, and AgentHost reads
# them there (it holds the Docker socket).
MULTICA_API_CONTAINER = E.get("MULTICA_API_CONTAINER", "")
# Forgejo: an admin token, used only here to create one user per agent.
FORGEJO_URL = E.get("FORGEJO_URL", "").rstrip("/")
FORGEJO_ADMIN_TOKEN = E.get("FORGEJO_ADMIN_TOKEN", "")
FORGEJO_SSH_PORT = E.get("FORGEJO_SSH_PORT", "22")
# "<org>/<team>". Every agent's Forgejo user joins this team, so it can work where the team
# can. The team token needs write:organization; it defaults to the admin token, if that has it.
FORGEJO_TEAM = E.get("FORGEJO_TEAM", "").strip("/")
FORGEJO_TEAM_TOKEN = E.get("FORGEJO_TEAM_TOKEN", "") or FORGEJO_ADMIN_TOKEN
# Each agent's dreams repository, <FORGEJO_DREAMS_ORG>/<name>, which only AgentHost writes to.
# FORGEJO_DREAMS_TOKEN belongs to a Forgejo user of its own that owns that private organisation and
# nothing else (no teams in it, no agent a member), with write:organization (to create the
# repositories) and write:repository. Never the admin token: that one would reach every repository.
FORGEJO_DREAMS_ORG = E.get("FORGEJO_DREAMS_ORG", "dreams").strip("/")
FORGEJO_DREAMS_TOKEN = E.get("FORGEJO_DREAMS_TOKEN", "")
# The most a dreams repository may hold for its copy at /dreams (compressed, as Forgejo sends it).
DREAMS_MAX_MB = int(E.get("AGENTHOST_DREAMS_MAX_MB", "256"))
# Dreams (see "Bedtime" in dreams/bedtime.py): MLflow, where wuji's traces of every model call are.
# AgentHost only reads it, for the snapshot of an agent's own calls. Without it, dreams are off.
MLFLOW_URL = E.get("MLFLOW_URL", "").rstrip("/")
# How long bedtime waits for a busy agent to finish its task before it skips the dream (minutes).
DREAM_DEADLINE = float(E.get("AGENTHOST_DREAM_DEADLINE_MIN", "30")) * 60
# How long bedtime waits after the stop for wuji to tag the last traces (it retries for about 30 s).
DREAM_SETTLE = float(E.get("AGENTHOST_DREAM_SETTLE", "60"))
# Where an agent's first dream's window starts: this many hours before it.
DREAM_FIRST_HOURS = float(E.get("AGENTHOST_DREAM_FIRST_HOURS", "24"))
# The most mlflow/traces.jsonl may hold; past it the snapshot keeps the window's first calls, and says so.
DREAM_TRACES_MAX_MB = int(E.get("AGENTHOST_DREAM_TRACES_MAX_MB", "128"))
# The snapshot's other sources (each role's SOURCES, in board.py and forge.py; the home listing in
# dreams/snapshot.py), and the most each may hold: past it a source keeps what came first, and says so.
DREAM_MULTICA_MAX_MB = int(E.get("AGENTHOST_DREAM_MULTICA_MAX_MB", "16"))  # multica/: issues and comments
DREAM_FORGEJO_MAX_MB = int(E.get("AGENTHOST_DREAM_FORGEJO_MAX_MB", "16"))  # forgejo/: PRs, commits, reviews
DREAM_LISTING_MAX_LINES = int(E.get("AGENTHOST_DREAM_LISTING_MAX_LINES", "20000"))  # home/listing.txt
DREAM_LISTING_MAX_MB = 4  # home/listing.txt, whatever its lines
DREAM_MULTICA_SCAN = 500  # the most issues active in the window looked through for the agent's part in them
DREAM_MULTICA_ISSUES = 200  # the most issues taken
DREAM_FORGEJO_PULLS = 200  # the most PRs looked at
DREAM_POLL = 5.0  # how often bedtime looks whether the agent is still busy
DREAM_FREEZE = 5.0  # how long the agent is kept paused before the last look (see bedtime_stop)
# Scheduled dreams (see "Schedules" in dreams/schedules.py): the time zone a daily schedule's time is in, an IANA name
# (e.g. Europe/Berlin; default UTC), and how often the scheduler looks whether an agent's dream is due.
DREAM_TZ_NAME = E.get("AGENTHOST_DREAM_TZ", "").strip() or "UTC"
DREAM_SCHEDULE_POLL = 30.0  # seconds
DREAM_EVERY_MAX_HOURS = 168  # "every N hours": N is 1 to a week
# Dreamers (see "Dreamers" in dreams/dreamers.py): one folder each, with a compose.yaml, in this directory, which
# AgentHost only reads (Northworld mounts it read-only). Read when AgentHost starts and on Reload dreamers.
DREAMERS_DIR = Path(E.get("AGENTHOST_DREAMERS_DIR", "/dreamers"))
# How many of an agent's Dreamers run at once, and the limits of each Dreamer's every container.
DREAMERS_PARALLEL = max(1, int(E.get("AGENTHOST_DREAMERS_PARALLEL", "4")))
DREAMER_CPUS = float(E.get("AGENTHOST_DREAMER_CPUS", "1"))
DREAMER_MEMORY_MB = int(E.get("AGENTHOST_DREAMER_MEMORY_MB", "1024"))
DREAMER_PIDS_LIMIT = int(E.get("AGENTHOST_DREAMER_PIDS_LIMIT", "256"))
DREAMER_TIMEOUT = 600  # a Dreamer's time limit when its x-dreamer.timeout gives none (10m)
DREAMER_MAX_TIMEOUT = 3600  # the longest x-dreamer.timeout may be: the agent sleeps while its Dreamers run
# The most a Dreamer's one output file, /out/dream.md, may hold.
DREAMER_OUTPUT_MAX_KB = int(E.get("AGENTHOST_DREAMER_OUTPUT_MAX_KB", "256"))
# The slug of the Multica workspace. Adding an agent also registers it in Multica there: it
# creates the assignable Multica agent (named like the agent, capitalised) on the runtime its container
# registers, with the agent's harness and model. It uses the agent's own runtime account's token (the
# runtime is that account's, and private), never MULTICA_TOKEN, at MULTICA_API_URL (default:
# MULTICA_SERVER_URL).
MULTICA_WORKSPACE = E.get("MULTICA_WORKSPACE", "")
MULTICA_API_URL = (E.get("MULTICA_API_URL", "") or MULTICA_SERVER_URL).rstrip("/")
# How long a new container may take to register its runtime in Multica, and how often to look.
MULTICA_RUNTIME_WAIT = float(E.get("MULTICA_RUNTIME_WAIT", "900"))
MULTICA_POLL = 5.0
# The runtime account's token: how long it is good for (the daemon renews it to the
# same window inside the last 7 days) and how long to wait for a sign-in code in the
# API container's logs (Multica allows one code per email per minute).
MULTICA_PAT_DAYS = int(E.get("MULTICA_PAT_DAYS", "90"))
MULTICA_CODE_WAIT = float(E.get("MULTICA_CODE_WAIT", "120"))
# wuji: the model proxy in front of MLflow's AI Gateway. Its admin token is used only here, to issue
# and revoke one token per agent. WUJI_URL is how AgentHost reaches wuji; WUJI_AGENT_URL is how agents do.
# WUJI_ADMIN_URL is wuji's token admin API, which is not on its gateway: a listener of its own that only
# AgentHost can reach (in Northworld, on the control network). AgentHost calls it for /tokens, and only it.
WUJI_URL = E.get("WUJI_URL", "").rstrip("/")
WUJI_AGENT_URL = E.get("WUJI_AGENT_URL", WUJI_URL).rstrip("/")
WUJI_ADMIN_URL = E.get("WUJI_ADMIN_URL", WUJI_URL).rstrip("/")
WUJI_ADMIN_TOKEN = E.get("WUJI_ADMIN_TOKEN", "")
# The harnesses an agent can be registered with in Multica. Each is a CLI in the agent image whose
# runtime the container's daemon registers, under `provider`. They come from Northworld's provider
# table (AGENTHOST_PROVIDERS_FILE, see harnesses.py), which is required: without a usable one,
# AgentHost refuses to start and says why. `model` is what an agent gets when none is given
# (AGENTHOST_<HARNESS>_MODEL overrides it): the provider's own model name, which wuji serves.
# `ready` says whether this AgentHost can run it. AGENTHOST_HARNESSES, when set (Northworld sets it,
# from which model credentials exist), lists the ready ones; when unset, a harness only agent-held secrets
# enable is ready when this AgentHost holds one of them, and every other harness is. A new harness also
# needs its CLI in the image and its wiring by name, in gateway.py (wuji_env) and the image's entrypoint.sh.
PROVIDERS_FILE = E.get("AGENTHOST_PROVIDERS_FILE", "")
ENABLED_HARNESSES = E.get("AGENTHOST_HARNESSES")  # None: unset
# Which providers have their secret set, by name (Northworld sets it; no values, only names), and the
# table's entries for them: the heartbeat shows which credentials are switched on and who holds each.
PROVIDERS_ON = E.get("AGENTHOST_PROVIDERS_ON")  # None: unset
try:
    HARNESS_TABLE = harness_table.load(PROVIDERS_FILE)
    PROVIDERS = harness_table.load_providers(PROVIDERS_FILE)
    SECRETS = harness_table.load_secrets(PROVIDERS_FILE)
except harness_table.TableError as e:
    raise SystemExit(f"AgentHost needs a usable provider table: {e}")
# The secrets every agent whose harness they enable holds: the table's agent-held ones (held_by = "agent"),
# such as the Claude subscription login (`claude setup-token`), which MLflow cannot hold, so each Claude Code
# container sends it itself. Northworld puts them in this service's environment (its share of the secrets),
# by the names the table gives; empty when unset. AgentHost gives each one that is set to every agent whose
# harness it enables (agent_secrets), and to no other, and redacts them all as its own (own_credentials).
AGENT_SECRETS = {p["secret"]: E.get(p["secret"], "") for p in SECRETS if p["held_by"] == "agent"}


def agent_secrets(harness: str) -> dict:
    """The agent-held secrets that are set and that `harness` uses, by name: what an agent with it is given."""
    return {p["secret"]: v for p in SECRETS
            if p["held_by"] == "agent" and p["harness"] == harness and (v := AGENT_SECRETS.get(p["secret"]))}


def _ready(name: str):
    mine = [p for p in SECRETS if p["harness"] == name]

    def ready() -> bool:
        if ENABLED_HARNESSES is not None:
            return name in [h.strip() for h in ENABLED_HARNESSES.split(",")]
        # Unset: it can't know of a gateway-held secret (wuji holds those), so only a harness whose every
        # provider is agent-held waits for one of them here.
        return not mine or any(p["held_by"] == "gateway" or AGENT_SECRETS.get(p["secret"]) for p in mine)
    return ready


HARNESSES = {
    name: {**h, "model": E.get(f"AGENTHOST_{name.upper().replace('-', '_')}_MODEL", h["model"]), "ready": _ready(name)}
    for name, h in HARNESS_TABLE.items()}
MODEL_NAME = rules.MODEL_NAME.pattern
# Set by AgentHost, so an agent's own env/secrets may not set them: Claude Code's way to wuji, and every
# agent-held secret's name (whether or not the agent's harness uses it).
AGENTHOST_OWNED = ("ANTHROPIC_BASE_URL", "ANTHROPIC_CUSTOM_HEADERS", "ANTHROPIC_API_KEY",
                   "ANTHROPIC_AUTH_TOKEN", *AGENT_SECRETS)
IMAGES_DIR = Path(__file__).parent / "images"
IMAGE = f"{PREFIX}/agent:latest"  # one image for every agent: claude, codex, opencode, multica
LABEL = f"{PREFIX}.managed"
# Docker's default capabilities minus a few no agent needs. Not ALL: agents
# have sudo inside their container and must be able to apt-install.
CAP_DROP = ["NET_RAW", "MKNOD", "AUDIT_WRITE"]
# The names an agent's env and secrets may use, and those they may not (the Rookery sets some itself:
# see run()). Northworld's name rules, providers/rules.py.
ENV_NAME = rules.ENV_NAME
ENV_DENY = rules.ENV_DENY
# `env` is shown on the agent page and returned by the API, so names that look like credentials
# must go in `secrets` instead.
SECRET_NAME = rules.LOOKS_SECRET
# An agent's name, and the names it may not take: a Northworld service's on the agents' network.
AGENT_NAME = rules.AGENT_NAME.pattern
RESERVED_AGENT_NAMES = rules.RESERVED_AGENT_NAMES
def dream_tz(name: str) -> tuple[ZoneInfo, str | None]:
    """The time zone named, or UTC with why when it isn't one."""
    try:
        return ZoneInfo(name), None
    except (ZoneInfoNotFoundError, ValueError):
        return ZoneInfo("UTC"), f"AGENTHOST_DREAM_TZ={name!r} is not a time zone, so UTC is used"


DREAM_TZ, DREAM_TZ_ERROR = dream_tz(DREAM_TZ_NAME)
if DREAM_TZ_ERROR:
    DREAM_TZ_NAME = "UTC"


# --- What AgentHost needs to start -----------------------------------------------
# Every role is required (docs/architecture.md): the forge (Forgejo), the board (Multica) and the gateway (wuji)
# each need these, and AgentHost refuses to start without any of them, naming every one that is missing.
# Northworld sets them all. MLflow is not among them: without MLFLOW_URL, dreams are off.
REQUIRED = {
    "FORGEJO_URL": FORGEJO_URL, "FORGEJO_ADMIN_TOKEN": FORGEJO_ADMIN_TOKEN, "FORGEJO_TEAM": FORGEJO_TEAM,
    "FORGEJO_DREAMS_ORG": FORGEJO_DREAMS_ORG, "FORGEJO_DREAMS_TOKEN": FORGEJO_DREAMS_TOKEN,
    "MULTICA_SERVER_URL": MULTICA_SERVER_URL, "MULTICA_TOKEN": MULTICA_TOKEN, "MULTICA_WORKSPACE": MULTICA_WORKSPACE,
    "WUJI_URL": WUJI_URL, "WUJI_ADMIN_TOKEN": WUJI_ADMIN_TOKEN,
}
if missing := [k for k, v in REQUIRED.items() if not v]:
    raise SystemExit(f"AgentHost needs every one of its services set up, and these are not set: {', '.join(missing)}")


def own_credentials() -> list[str]:
    """AgentHost's own credentials (never an agent's), in the order redaction looks for them."""
    return [MULTICA_TOKEN, FORGEJO_ADMIN_TOKEN, FORGEJO_TEAM_TOKEN, FORGEJO_DREAMS_TOKEN, WUJI_ADMIN_TOKEN,
            *AGENT_SECRETS.values()]
