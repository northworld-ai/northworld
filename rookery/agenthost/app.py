# SPDX-License-Identifier: AGPL-3.0-only
"""The API: AgentHost's routes and its lifespan (what it does as it starts and as it stops), what they answer (an
agent's view, the heartbeat), and the browser UI at /ui (web.py). The guarantees, each with the module:function that
enforces it, are in the package's docstring (agenthost/__init__.py)."""
import hmac
import json
import socket
import threading
from concurrent.futures import ThreadPoolExecutor
from contextlib import asynccontextmanager

from docker.errors import DockerException, NotFound
from fastapi import Depends, FastAPI, HTTPException, Header
from fastapi.concurrency import run_in_threadpool
from fastapi.responses import PlainTextResponse, RedirectResponse, Response
from pydantic import BaseModel, ConfigDict, Field

from agenthost.board import multica_configured, multica_name
from agenthost.config import (
    DREAMERS_DIR, DREAM_DEADLINE, DREAM_SCHEDULE_POLL, DREAM_TZ_ERROR, DREAM_TZ_NAME, FORGEJO_DREAMS_ORG,
    FORGEJO_TEAM, HARNESSES, HEARTBEAT_STACK, IMAGE, LABEL, MAX_AGENTS, MAX_CPUS, MAX_MEMORY_MB, MLFLOW_URL,
    MULTICA_SERVER_URL, MULTICA_TOKEN, MULTICA_WORKSPACE, NETWORK, PROVIDERS, PROVIDERS_ON, TOKEN, TOTAL_CPUS,
    TOTAL_MEMORY_MB,
)
from agenthost.dreams import dream_configured, is_dreaming, now, utc
from agenthost.dreams.bedtime import dreams_interrupted, start_dream
from agenthost.dreams.dreamers import MAX_DREAMERS, dreamers_of, dreamers_view, load_dreamers
from agenthost.dreams.schedules import Schedule, next_dream_at, schedule_view, scheduler
from agenthost.fleet import build, check_capacity, container, dk, dvname, limits_source, svname, usage, vname
from agenthost.forge import dreams_configured, dreams_repo_name, dreams_retire, team_configured
from agenthost.gateway import dreamer_token, wuji_configured
from agenthost.setup import boot_agents, provision, setup_view
from agenthost.state import (
    Spec, audit, default_harness, dreamer_registry, dreamer_token_trouble, get, load, lock, log, redact,
    resolve_harness, save, state, workers,
)

# What delete_agent retires each credential with, called by name from CREDENTIALS (this module's globals()).
from agenthost.board import multica_revoke  # noqa: E402,F401,I001
from agenthost.forge import forgejo_retire  # noqa: E402,F401,I001
from agenthost.gateway import wuji_revoke  # noqa: E402,F401,I001


scheduler_stop = threading.Event()


def view(n: str) -> dict:
    a = state[n]
    c = container(n)
    status = c.status if c else "missing"
    return {**a["spec"], "secrets": sorted(a["secrets"]), "wuji": bool(a.get("wuji")),
            "deleting": bool(a.get("deleting")), "stopped": bool(a.get("stopped")),
            "forgejo_user": (a.get("forgejo") or {}).get("user"),
            "multica_account": (a.get("multica") or {}).get("email"),
            "multica_agent": multica_name(n) if multica_configured() else None,
            "last_error": a["last_error"], "status": status, "setup": setup_view(n, status),
            "usage": usage(c) if c and c.status == "running" else None,
            "dream": {"on": dream_configured(), "running": is_dreaming(n),
                      "next_from": (a.get("dream") or {}).get("to"), "last": (a.get("dream") or {}).get("last"),
                      "schedule": schedule_view(a)},
            "dreamers": dreamers_of(n)}


# --- Heartbeat ----------------------------------------------------------------
# `GET /heartbeat` answers without the token (the middleware below serves it): the Northworld
# home page shows it. It reports states only — which compose services are up, which agents
# exist and whether they run, the capacity in use, and (with Northworld's provider table) which model
# credentials are switched on and who holds each — never env, secrets, error texts or logs.
def hb_status(n: str) -> str:
    try:
        c = container(n)
    except HTTPException:  # the name collides with a container AgentHost does not manage
        return "unmanaged"
    return c.status if c else "missing"


def hb_services() -> list[dict]:
    """The daemon services of the compose stack this AgentHost runs in, as name/state/health.
    One-shot containers (restart policy "no": setup, the *-init jobs) are skipped, and so is
    anything outside the stack. Empty when not running under compose."""
    try:
        stack = HEARTBEAT_STACK or None
        if not stack:
            me = socket.gethostname()  # Docker's default: the short container ID
            stack = next((c.labels.get("com.docker.compose.project") for c in dk.containers.list()
                          if c.id.startswith(me) or c.name == me), None)
        if not stack:
            return []
        out = []
        for c in dk.containers.list(all=True, filters={"label": f"com.docker.compose.project={stack}"}):
            if c.attrs["HostConfig"]["RestartPolicy"]["Name"] == "no":
                continue
            s = c.attrs["State"]
            out.append({"name": c.labels.get("com.docker.compose.service", c.name), "state": s["Status"],
                        "health": (s.get("Health") or {}).get("Status")})
        return sorted(out, key=lambda s: s["name"])
    except (DockerException, OSError, KeyError, TypeError):  # a heartbeat never fails the page
        return []


def heartbeat() -> Response:
    """The home page's live status: agents, capacity and compose services. States only."""
    body = {"agents": [{"name": n, "status": hb_status(n),  # error: its page shows one (a failed setup step)
                        "error": bool(a["last_error"]) or any(s.get("state") == "failed" for s in a["setup"].values())}
                       for n, a in sorted(state.items())],
            "capacity": {"agents": len(state), "max_agents": MAX_AGENTS,
                         "cpus": sum(a["spec"]["cpus"] for a in state.values()), "max_cpus": TOTAL_CPUS,
                         "memory_mb": sum(a["spec"]["memory_mb"] for a in state.values()),
                         "max_memory_mb": TOTAL_MEMORY_MB},
            "services": hb_services()}
    if PROVIDERS_ON is not None and PROVIDERS:  # names and who holds them; never a value
        on = [n.strip() for n in PROVIDERS_ON.split(",")]
        body["providers"] = [{**p, "on": p["name"] in on} for p in PROVIDERS]
    return Response(json.dumps(body), media_type="application/json", headers={"Cache-Control": "no-store"})


# --- API ---------------------------------------------------------------------
def auth(authorization: str = Header("")):
    if not hmac.compare_digest(authorization.encode(), f"Bearer {TOKEN}".encode()):
        raise HTTPException(401, "unauthorized")


@asynccontextmanager
async def lifespan(_):
    """On service start: restore state, build the image if missing, start every agent but those
    stopped here (boot_agents), then the scheduler; on stop, stop the scheduler."""
    log.info("limits: %d agents; per agent %g cpus / %d MB; all agents %g cpus / %d MB (%s)",
             MAX_AGENTS, MAX_CPUS, MAX_MEMORY_MB, TOTAL_CPUS, TOTAL_MEMORY_MB, limits_source())
    log.info("harnesses: %s; default %s", ", ".join(f"{h} ({v['model']}{'' if v['ready']() else ', not ready'})"
                                                    for h, v in HARNESSES.items()), default_harness())
    log.info("setup: Forgejo team %s; Multica agents %s; dreams repositories %s",
             FORGEJO_TEAM if team_configured() else "off (FORGEJO_TEAM not set)",
             f"in workspace {MULTICA_WORKSPACE}, each on its own runtime account"
             if multica_configured() else "off (MULTICA_WORKSPACE not set)",
             f"in {FORGEJO_DREAMS_ORG}" if dreams_configured() else "off (FORGEJO_DREAMS_TOKEN not set)")
    log.info("dreams: %s", f"traces from {MLFLOW_URL}, deadline {DREAM_DEADLINE / 60:g} min" if dream_configured()
             else "off (needs MLFLOW_URL and FORGEJO_DREAMS_TOKEN)")
    if (MULTICA_TOKEN or MULTICA_SERVER_URL) and not multica_configured():
        log.warning("multica: MULTICA_WORKSPACE is not set: no agent gets a Multica daemon. AgentHost's "
                    "own MULTICA_TOKEN is never passed into an agent container.")
    load()
    load_dreamers()
    dreams_interrupted()
    try:
        dk.networks.get(NETWORK)
    except NotFound:
        dk.networks.create(NETWORK, driver="bridge", labels={LABEL: "true"})
    try:
        build()
    except DockerException as e:
        log.error("image build failed: %s", e)
    boot_agents()
    if DREAM_TZ_ERROR:
        log.warning("dreams: %s", DREAM_TZ_ERROR)
    global scheduler_stop
    scheduler_stop = threading.Event()  # after boot_agents: a due dream finds its agent as boot left it
    threading.Thread(target=scheduler, args=(scheduler_stop,), name="scheduler", daemon=True).start()
    log.info("dreams: schedules in %s, looked at every %g s", DREAM_TZ_NAME, DREAM_SCHEDULE_POLL)
    yield
    scheduler_stop.set()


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
            raise HTTPException(409, "agent is still being deleted: delete it again to finish"
                                if state[spec.name].get("deleting") else "agent already exists")
        check_capacity(spec)
        if not wuji_configured():
            raise HTTPException(422, "wuji is not configured on this AgentHost: set WUJI_URL and WUJI_ADMIN_TOKEN")
        harness, model = resolve_harness(spec)
        data = spec.model_dump(mode="json") | {"harness": harness, "model": model}
        state[spec.name] = {"spec": {k: v for k, v in data.items() if k != "secrets"},
                            "secrets": data["secrets"], "forgejo": None, "ssh_key": None, "wuji": None,
                                     "multica": None,
                            "last_error": None, "setup": {}}
        save()
        provision(spec.name, "create")
        return view(spec.name)


@app.get("/agents/{name}")
def get_agent(name: str):
    get(name)
    return view(name)


@app.post("/agents/{name}/start")
def start_agent(name: str):
    """Start the agent, and keep it running from now on (if it was stopped here). Its container is
    recreated only if its config or the image changed."""
    with lock:
        get(name).pop("stopped", None)  # provision saves it
        provision(name, "start")
        return view(name)


@app.post("/agents/{name}/restart")
def restart_agent(name: str):
    with lock:
        get(name).pop("stopped", None)
        provision(name, "restart")
        container(name).restart(timeout=10)
        return view(name)


@app.post("/agents/{name}/repair")
def repair_agent(name: str):
    """Check every setup step again and redo what is missing: the container and its credentials,
    the Forgejo team, the Multica agent. Safe to repeat; `setup` in the response shows progress."""
    with lock:
        get(name)
        provision(name, "repair")
        return view(name)


@app.post("/agents/{name}/stop")
def stop_agent(name: str):
    """Stop the agent, and keep it stopped: when AgentHost or Docker starts again, and on Repair, until
    Start or Restart. Recorded first, so a stop that fails half-way still keeps it from starting."""
    with lock:
        get(name)["stopped"] = True
        save()
        if c := container(name):
            c.stop(timeout=10)
        audit("stop", name)
        return view(name)


@app.post("/agents/{name}/dream", status_code=202)
def dream_agent(name: str):
    """Dream now: run bedtime for the agent, in the background ("Bedtime" above). `dream.last` in the
    agent's view shows its progress and then its outcome. 409 while one is running (one per agent)."""
    with lock:
        a = get(name)
        if a.get("deleting"):
            raise HTTPException(409, f"{name} is being deleted")
        if not dream_configured():
            raise HTTPException(422, "dreams are off on this AgentHost: they need MLFLOW_URL and the dreams "
                                     "repository (FORGEJO_DREAMS_TOKEN)")
        start_dream(name, "dream now")
        return view(name)


@app.put("/agents/{name}/schedule")
def set_schedule(name: str, body: Schedule):
    """The agent's schedule: `{"every_hours": 6}`, `{"daily_at": "03:00"}` (in AGENTHOST_DREAM_TZ), or `{}`
    for none ("Schedules" above). Kept in its record and out of its container's config, so it never
    recreates the container. Its next dream is due at the schedule's first time from now."""
    with lock:
        a = get(name)
        if a.get("deleting"):
            raise HTTPException(409, f"{name} is being deleted")
        if body.every_hours is None and body.daily_at is None:
            a.pop("schedule", None)
        else:
            if not dream_configured():
                raise HTTPException(422, "dreams are off on this AgentHost: they need MLFLOW_URL and the dreams "
                                         "repository (FORGEJO_DREAMS_TOKEN)")
            sch = ({"every_hours": body.every_hours, "since": utc(now())} if body.every_hours is not None
                   else {"daily_at": body.daily_at})
            sch["next"] = utc(next_dream_at(sch, now()))
            if tick := (a.get("schedule") or {}).get("tick"):
                sch["tick"] = tick  # what its last due time did stays shown
            a["schedule"] = sch
        save()
        audit("schedule", name)
        return view(name)


class DreamersOn(BaseModel):
    model_config = ConfigDict(extra="forbid")
    on: list[str] = Field(default_factory=list, max_length=MAX_DREAMERS)


@app.put("/agents/{name}/dreamers")
def set_dreamers(name: str, body: DreamersOn):
    """Which Dreamers run in the agent's dreams. Only a valid Dreamer can be turned on (422 otherwise); one
    that is on already may stay on even if it has gone missing or invalid (its dreams skip it). Kept in the
    agent's record and out of its container's config, so it never recreates the container."""
    with lock:
        a = get(name)
        if a.get("deleting"):
            raise HTTPException(409, f"{name} is being deleted")
        have = set(a.get("dreamers") or [])
        for k in body.on:
            dr = dreamer_registry.get(k)
            if k not in have and (dr is None or dr.get("error")):
                raise HTTPException(422, f"Dreamer {k!r} can't be turned on: "
                                         + (dr["error"] if dr else f"there is no such folder in {DREAMERS_DIR}"))
        for k in sorted(set(body.on) - have):  # a model Dreamer gets its wuji token when first turned on
            if (dreamer_registry.get(k) or {}).get("model"):
                try:
                    dreamer_token(k)
                except (ValueError, KeyError, TypeError) as e:
                    dreamer_token_trouble[k] = f"its wuji token could not be issued: {e}"
                    raise HTTPException(502, f"Dreamer {k!r} uses a model, and its wuji token could not be "
                                             f"issued: {e}") from None
        a["dreamers"] = sorted(set(body.on))
        save()
        audit("dreamers", name)
        return view(name)


@app.get("/dreamers")
def list_dreamers():
    return dreamers_view()


@app.post("/dreamers/reload")
def reload_dreamers():
    """Read AGENTHOST_DREAMERS_DIR again: a folder added, changed or removed there takes effect now."""
    load_dreamers()
    audit("dreamers-reload", None)
    return dreamers_view()


# What an agent holds that a copy could still use after its container is gone, and the function (by name, so
# it is looked up when called) that delete retires it with.
CREDENTIALS = (("forgejo", "Forgejo tokens and SSH keys", "forgejo_retire"),
               ("wuji", "wuji token", "wuji_revoke"),
               ("multica", "Multica token", "multica_revoke"))


@app.delete("/agents/{name}", status_code=204)
def delete_agent(name: str):
    """Remove the container, its home volume and its dreams volume, then retire every credential the
    agent held: its Forgejo user's tokens and SSH keys (and that user may no longer sign in), its wuji
    token and its Multica token. The Forgejo user and the Multica account are kept, for their history,
    and so is its dreams repository, archived.

    The agent is forgotten only once every credential is revoked and the repository archived. Until
    then it is kept, marked as being deleted (nothing can start it), with what is left in last_error
    (502); deleting it again retries what is left."""
    with lock:
        a = get(name)
        if is_dreaming(name):
            raise HTTPException(409, f"{name} is dreaming: wait for the dream to finish, then delete it")
        if c := container(name):
            c.remove(force=True)
        for v in (vname(name), dvname(name), svname(name)):
            try:
                dk.volumes.get(v).remove()
            except NotFound:
                pass
        a["deleting"] = True  # a step-3 thread for it stops at its next look
        workers.pop(name, None)
        save()
        held, left = dict(a), []  # `held`: redact with every token, also the ones revoked below
        for key, what, revoke in CREDENTIALS:
            if not a.get(key):
                continue
            try:
                globals()[revoke](name, a)  # signing in to Multica can wait for a sign-in code, as creating does
            except (DockerException, OSError, ValueError, KeyError) as e:
                left.append(f"{what}: {e}")
                continue
            a[key] = None
            if key == "forgejo":
                a["ssh_key"] = None  # forgejo_retire deleted it with every other key of that user
            save()
        undone = []
        if dreams_configured():
            try:
                dreams_retire(name)
            except ValueError as e:
                undone.append(f"its dreams repository {dreams_repo_name(name)} is not archived: {e}")
        if left or undone:
            a["last_error"] = redact("deleting: its container and volumes are gone, but "
                                     + "; and ".join((["these are still valid: " + "; ".join(left)] if left else [])
                                                     + undone)
                                     + ". Fix that, then delete it again.", held)
            save()
            audit("delete", name, a["last_error"])
            raise HTTPException(502, a["last_error"])
        del state[name]
        save()
        audit("delete", name)


@app.get("/agents/{name}/logs", response_class=PlainTextResponse)
def agent_logs(name: str, tail: int = 200):
    a = get(name)
    c = container(name)
    if not c:
        raise HTTPException(404, "container missing")
    return redact(c.logs(tail=max(1, min(tail, 5000))).decode(errors="replace"), a)


@app.post("/images/rebuild")
def rebuild_image():
    """Rebuild the agent image from upstream (latest CLIs). Each agent is recreated on its next start/restart."""
    with lock:
        build(fresh=True)
        audit("rebuild-image", None)
    return {"rebuilt": IMAGE}


# Browser UI at /ui (own cookie session; see web.py). Mounted apps don't inherit the bearer-token dependency.
from agenthost.web import ui  # noqa: E402

app.mount("/ui", ui)


@app.middleware("http")
async def home(req, call_next):
    """`/` and `/ui` go to the UI; `/heartbeat` answers without the token, for the home page
    (states only, nothing sensitive — see the heartbeat section above). A middleware, because
    every app route requires the bearer token."""
    if req.method in ("GET", "HEAD"):
        if req.url.path in ("/", "/ui"):
            return RedirectResponse("/ui/", 307)
        if req.url.path == "/heartbeat":
            return await run_in_threadpool(heartbeat)
    return await call_next(req)
