"""AgentHost: provision and manage sandboxed Docker agent containers.

Everything an auditor needs is in this file, images/Dockerfile and .env:
  * Callers never pass Docker options. They send a `Spec`. `run()` is the only
    place a container is created, and it builds every option from a fixed template.
  * The service only touches containers named `agenthost-*` that carry the
    `agenthost.managed=true` label.
  * Secrets are stored in the state file (mode 0600) and never returned or logged.
"""
import hmac
import json
import logging
import os
import re
import threading
from concurrent.futures import ThreadPoolExecutor
from contextlib import asynccontextmanager
from pathlib import Path
from typing import Literal

import docker
from docker.errors import DockerException, ImageNotFound, NotFound
from fastapi import Depends, FastAPI, Header, HTTPException
from fastapi.responses import PlainTextResponse
from pydantic import AnyHttpUrl, BaseModel, ConfigDict, Field, field_validator

# --- Configuration (.env) ----------------------------------------------------
E = os.environ
TOKEN = E["AGENTHOST_TOKEN"]
if len(TOKEN) < 32:
    raise SystemExit("AGENTHOST_TOKEN must be at least 32 characters")
STATE = Path(E.get("AGENTHOST_STATE", "/data/agents.json"))
PREFIX = E.get("AGENTHOST_PREFIX", "agenthost")  # container/volume/network/image prefix
NETWORK = E.get("AGENTHOST_NETWORK", PREFIX)
MAX_AGENTS = int(E.get("AGENTHOST_MAX_AGENTS", "10"))
MAX_CPUS = float(E.get("AGENTHOST_MAX_CPUS", "4"))  # per agent
MAX_MEMORY_MB = int(E.get("AGENTHOST_MAX_MEMORY_MB", "8192"))  # per agent
TOTAL_CPUS = float(E.get("AGENTHOST_TOTAL_CPUS", os.cpu_count()))  # all agents combined
TOTAL_MEMORY_MB = int(E.get("AGENTHOST_TOTAL_MEMORY_MB",
                            os.sysconf("SC_PAGE_SIZE") * os.sysconf("SC_PHYS_PAGES") // 2**20 // 2))
PIDS_LIMIT = int(E.get("AGENTHOST_PIDS_LIMIT", "1024"))
# Only disable on hosts where it breaks exec entirely (e.g. snap-packaged Docker).
NO_NEW_PRIVS = E.get("AGENTHOST_NO_NEW_PRIVILEGES", "true") == "true"
IMAGES_DIR = Path(__file__).parent / "images"
LABEL = f"{PREFIX}.managed"

# Approved runtimes. Images are built from images/Dockerfile, which installs
# the upstream npm package. `url_env`/`model_env` are where the runtime reads
# its provider settings (e.g. a remote Ollama URL).
RUNTIMES = {
    "claude-code": {"package": "@anthropic-ai/claude-code", "url_env": "ANTHROPIC_BASE_URL", "model_env": "ANTHROPIC_MODEL"},
    "codex": {"package": "@openai/codex", "url_env": "OPENAI_BASE_URL", "model_env": None},
    "opencode": {"package": "opencode-ai", "url_env": None, "model_env": None},
}
ENV_NAME = re.compile(r"^[A-Z_][A-Z0-9_]{0,63}$")
ENV_DENY = re.compile(r"^(LD_|DOCKER_|AGENTHOST_|PATH$|HOME$|USER$)")

log = logging.getLogger("agenthost")
logging.basicConfig(level=logging.INFO, format="%(asctime)s %(message)s")
dk = docker.from_env()
lock = threading.RLock()  # serialises every mutation of state and containers
state: dict[str, dict] = {}  # name -> {"spec": {...}, "secrets": {...}, "last_error": str|None}


# --- Input -------------------------------------------------------------------
class Spec(BaseModel):
    model_config = ConfigDict(extra="forbid")
    name: str = Field(pattern=r"^[a-z0-9][a-z0-9-]{0,30}$")
    runtime: Literal["claude-code", "codex", "opencode"]
    provider_url: AnyHttpUrl | None = None
    model: str | None = Field(None, max_length=200, pattern=r"^[\w.:/@-]+$")
    env: dict[str, str] = {}
    secrets: dict[str, str] = {}
    cpus: float = Field(1.0, gt=0)
    memory_mb: int = Field(2048, ge=256)

    @field_validator("env", "secrets")
    @classmethod
    def _env(cls, v):
        if len(v) > 64:
            raise ValueError("too many variables")
        for k, val in v.items():
            if not ENV_NAME.match(k) or ENV_DENY.match(k):
                raise ValueError(f"variable not allowed: {k}")
            if len(val) > 8192 or "\0" in val:
                raise ValueError(f"invalid value for {k}")
        return v


# --- State -------------------------------------------------------------------
def load():
    if STATE.exists():
        state.update(json.loads(STATE.read_text()))


def save():
    STATE.parent.mkdir(parents=True, exist_ok=True)
    tmp = STATE.with_suffix(".tmp")
    fd = os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
    with os.fdopen(fd, "w") as f:
        json.dump(state, f, indent=1)
    os.replace(tmp, STATE)


def get(name: str) -> dict:
    if name not in state:
        raise HTTPException(404, "no such agent")
    return state[name]


def redact(text: str, secrets: dict) -> str:
    for v in secrets.values():
        if v:
            text = text.replace(v, "[REDACTED]")
    return text


def audit(action: str, name: str | None, error: str | None = None):
    log.info(json.dumps({"audit": action, "agent": name, "ok": error is None, "error": error}))


# --- Docker ------------------------------------------------------------------
def cname(n): return f"{PREFIX}-{n}"
def vname(n): return f"{PREFIX}-{n}-home"
def image(rt): return f"{PREFIX}/{rt}:latest"


def container(n):
    try:
        c = dk.containers.get(cname(n))
    except NotFound:
        return None
    if c.labels.get(LABEL) != "true":
        raise HTTPException(409, "name collides with a container AgentHost does not manage")
    return c


def build(rt: str, fresh=False):
    if not fresh:
        try:
            return dk.images.get(image(rt))
        except ImageNotFound:
            pass
    log.info("building %s", image(rt))
    dk.images.build(path=str(IMAGES_DIR), tag=image(rt), buildargs={"PACKAGE": RUNTIMES[rt]["package"]},
                    labels={LABEL: "true"}, pull=fresh, nocache=fresh, rm=True)


def run(n: str):
    """(Re)create agent `n` from its stored spec. The only place containers are created."""
    a = state[n]
    spec, rt = a["spec"], RUNTIMES[a["spec"]["runtime"]]
    env = {**spec["env"], **a["secrets"]}
    for value, generic, specific in ((spec["provider_url"], "AGENTHOST_PROVIDER_URL", rt["url_env"]),
                                     (spec["model"], "AGENTHOST_MODEL", rt["model_env"])):
        if value:
            env[generic] = value
            if specific:
                env[specific] = value
    if old := container(n):
        old.remove(force=True)
    build(spec["runtime"])
    dk.volumes.create(vname(n), labels={LABEL: "true"})
    mem = f"{spec['memory_mb']}m"
    dk.containers.run(
        image(spec["runtime"]), name=cname(n), hostname=n, detach=True,
        labels={LABEL: "true", f"{PREFIX}.name": n}, environment=env,
        user="1000:1000", read_only=True, privileged=False,
        cap_drop=["ALL"], security_opt=["no-new-privileges:true"] if NO_NEW_PRIVS else [],
        tmpfs={"/tmp": "rw,nosuid,nodev,size=1g"},
        volumes={vname(n): {"bind": "/home/node", "mode": "rw"}},  # the only mount
        network=NETWORK,
        nano_cpus=int(spec["cpus"] * 1e9), mem_limit=mem, memswap_limit=mem, pids_limit=PIDS_LIMIT,
        restart_policy={"Name": "always"},
    )


def provision(n: str, action: str):
    """Run `run(n)` and record the outcome. Raises 502 with a redacted error on failure."""
    a = state[n]
    try:
        run(n)
        a["last_error"] = None
    except DockerException as e:
        a["last_error"] = redact(str(e), a["secrets"])
    save()
    audit(action, n, a["last_error"])
    if a["last_error"]:
        raise HTTPException(502, a["last_error"])


def usage(c) -> dict | None:
    try:
        s = c.stats(stream=False)
        cpu = s["cpu_stats"]["cpu_usage"]["total_usage"] - s["precpu_stats"]["cpu_usage"]["total_usage"]
        system = s["cpu_stats"]["system_cpu_usage"] - s["precpu_stats"]["system_cpu_usage"]
        ncpu = s["cpu_stats"].get("online_cpus", 1)
        return {"cpu_percent": round(cpu / system * ncpu * 100, 1) if system > 0 else 0.0,
                "memory_mb": round(s["memory_stats"]["usage"] / 2**20, 1)}
    except (KeyError, TypeError, DockerException):
        return None


def view(n: str) -> dict:
    a = state[n]
    c = container(n)
    return {**a["spec"], "secrets": sorted(a["secrets"]), "last_error": a["last_error"],
            "status": c.status if c else "missing",
            "usage": usage(c) if c and c.status == "running" else None}


def check_capacity(spec: Spec):
    if spec.cpus > MAX_CPUS or spec.memory_mb > MAX_MEMORY_MB:
        raise HTTPException(422, f"per-agent limit is {MAX_CPUS} cpus / {MAX_MEMORY_MB} MB")
    if len(state) >= MAX_AGENTS:
        raise HTTPException(409, f"agent limit ({MAX_AGENTS}) reached")
    cpus = sum(a["spec"]["cpus"] for a in state.values()) + spec.cpus
    mem = sum(a["spec"]["memory_mb"] for a in state.values()) + spec.memory_mb
    if cpus > TOTAL_CPUS or mem > TOTAL_MEMORY_MB:
        raise HTTPException(409, f"host capacity ({TOTAL_CPUS} cpus / {TOTAL_MEMORY_MB} MB) would be exceeded")


# --- API ---------------------------------------------------------------------
def auth(authorization: str = Header("")):
    if not hmac.compare_digest(authorization.encode(), f"Bearer {TOKEN}".encode()):
        raise HTTPException(401, "unauthorized")


@asynccontextmanager
async def lifespan(_):
    """On service start: restore state, build missing images, start every agent."""
    load()
    try:
        dk.networks.get(NETWORK)
    except NotFound:
        dk.networks.create(NETWORK, driver="bridge", labels={LABEL: "true"})
    for rt in RUNTIMES:
        try:
            build(rt)
        except DockerException as e:
            log.error("image build failed for %s: %s", rt, e)
    with lock:
        for n in state:
            try:
                provision(n, "boot")
            except HTTPException:
                pass
    yield


app = FastAPI(title="AgentHost", lifespan=lifespan, dependencies=[Depends(auth)],
              docs_url=None, redoc_url=None, openapi_url=None)


@app.get("/agents")
def list_agents():
    with ThreadPoolExecutor(8) as pool:
        return list(pool.map(view, sorted(state)))


@app.post("/agents", status_code=201)
def create_agent(spec: Spec):
    with lock:
        if spec.name in state:
            raise HTTPException(409, "agent already exists")
        check_capacity(spec)
        data = spec.model_dump(mode="json")
        state[spec.name] = {"spec": {k: v for k, v in data.items() if k != "secrets"},
                            "secrets": data["secrets"], "last_error": None}
        save()
        provision(spec.name, "create")
        return view(spec.name)


@app.get("/agents/{name}")
def get_agent(name: str):
    get(name)
    return view(name)


@app.post("/agents/{name}/start")
@app.post("/agents/{name}/restart")
def start_agent(name: str):
    """Start and restart both recreate the container from the stored spec (the home volume is kept)."""
    with lock:
        get(name)
        provision(name, "start")
        return view(name)


@app.post("/agents/{name}/stop")
def stop_agent(name: str):
    with lock:
        get(name)
        if c := container(name):
            c.stop(timeout=10)
        audit("stop", name)
        return view(name)


@app.delete("/agents/{name}", status_code=204)
def delete_agent(name: str, purge: bool = False):
    """Remove the container. Its home volume is kept unless purge=true."""
    with lock:
        get(name)
        if c := container(name):
            c.remove(force=True)
        if purge:
            try:
                dk.volumes.get(vname(name)).remove()
            except NotFound:
                pass
        del state[name]
        save()
        audit("delete" + (" purge" if purge else ""), name)


@app.get("/agents/{name}/logs", response_class=PlainTextResponse)
def agent_logs(name: str, tail: int = 200):
    a = get(name)
    c = container(name)
    if not c:
        raise HTTPException(404, "container missing")
    return redact(c.logs(tail=max(1, min(tail, 5000))).decode(errors="replace"), a["secrets"])


@app.post("/images/rebuild")
def rebuild_images():
    """Rebuild all runtime images from upstream (latest CLIs). Agents pick them up on restart."""
    with lock:
        for rt in RUNTIMES:
            build(rt, fresh=True)
        audit("rebuild-images", None)
    return {"rebuilt": sorted(RUNTIMES)}
