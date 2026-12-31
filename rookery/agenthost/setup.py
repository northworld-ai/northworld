# SPDX-License-Identifier: AGPL-3.0-only
"""Setup: the steps that make an agent available for work, provision() that runs them, and repair. The steps are the
roles' (forge, gateway, board, and the fleet's container): this module only puts them in order, and names no
service."""
import threading
import time

from docker.errors import DockerException
from fastapi import HTTPException

from agenthost import board, forge, gateway
from agenthost.board import NotYet
from agenthost.dreams import is_dreaming
from agenthost.fleet import cname, container, run
from agenthost.state import audit, lock, redact, save, state, workers


# --- Setup: what makes an agent available for work ---------------------------
# Adding an agent is one operation, with four steps:
#   1. "rookery": the agent's credentials, one from each role (enroll: its forge user and SSH key, its gateway
#      token, its board account), then its container (provision, below);
#   2. the forge's team step: that forge user is a member of the agents' team;
#   3. the board's agent step: an agent on the board, on the runtime its container registers;
#   4. the forge's dreams step: its dreams repository, and the copy of it at /dreams.
# Steps 2 to 4 are recorded in state[n]["setup"] as {"state": "done" | "working" | "waiting" | "failed",
# "detail": str}. Every step is checked again, and redone if missing, on each start, restart and repair, and when
# AgentHost starts. Step 3 waits for the container's daemon to register its runtime, so it runs in a thread of its
# own (start_waiting): its function is one look, which raises NotYet until then.
ROLES = (forge, gateway, board)  # the order step 1 enrolls the agent in them, names them, and delete retires them
CREDENTIALS = tuple(role.CREDENTIAL[0] for role in ROLES)  # where the agent's record keeps each role's credential
WAITING, look = board.AGENT
STEPS = (forge.TEAM, board.AGENT, forge.DREAMS)  # steps 2 to 4, (name, function), in the order the agent page lists


def provision(n: str, action: str):
    """Every setup step: step 1 (each role's credentials, then `run`), then the other steps, the waiting one
    last (it finishes in the background). Raises 502 with a redacted error when step 1 fails.

    An agent stopped here stays stopped: its container is only made sure of, and the waiting step waits
    for it to start (that step needs the container's daemon), unless it is done already."""
    a = state[n]
    if a.get("deleting"):  # its credentials are being revoked: nothing may start it again
        raise HTTPException(409, f"{n} is being deleted: delete it again to finish")
    if is_dreaming(n):  # bedtime has it, and starts it again itself when the dream is over
        raise HTTPException(409, f"{n} is dreaming: wait for the dream to finish (its page shows it)")
    stopped = bool(a.get("stopped"))
    try:
        for role in ROLES:
            role.enroll(n, a)
        run(n, container_env(n), start=not stopped)
        a["last_error"] = None
    except (DockerException, OSError, ValueError) as e:
        a["last_error"] = redact(str(e), a)
    for step, do in STEPS:
        if step != WAITING:
            do(n)
    if a["last_error"]:
        a["setup"][WAITING] = {"state": "waiting",
                               "detail": "waits for step 1 (container and credentials), which failed"}
    elif stopped:
        if a["setup"].get(WAITING, {}).get("state") != "done" and not ((t := workers.get(n)) and t.is_alive()):
            a["setup"][WAITING] = {"state": "waiting",
                                   "detail": "waits for the agent to start: it is stopped (Start it)"}
    else:
        start_waiting(n)
    save()
    audit(action, n, a["last_error"])
    if a["last_error"]:
        raise HTTPException(502, a["last_error"])


def container_env(n: str) -> dict:
    """Everything an agent's container gets: its own env and secrets, then what each role puts there (the
    board's, the forge's and the gateway's, in that order). AgentHost's own variables come last and win."""
    a = state[n]
    env = {**a["spec"]["env"], **a["secrets"], "AGENTHOST_NAME": n}
    for role in (board, forge, gateway):
        env |= role.agent_env(n, a)
    return env


def live(n: str) -> bool:
    """The agent exists and is not being deleted: a step-3 thread for it carries on."""
    return n in state and not state[n].get("deleting")


def set_step(n: str, step: str, st: str, detail: str):
    with lock:
        if live(n) and state[n]["setup"].get(step) != (new := {"state": st, "detail": detail}):
            state[n]["setup"][step] = new
            save()


def finish_waiting(n: str):
    """Step 3, in its own thread: one look every board.patience()'s first seconds, for at most its second."""
    every, most = board.patience()
    deadline = time.monotonic() + most
    while live(n):
        try:
            set_step(n, WAITING, "done", look(n))
            return
        except NotYet as e:
            if time.monotonic() >= deadline:
                set_step(n, WAITING, "failed",
                         f"{e}, still not there after {most:g} s{container_trouble(n)}. "
                         "Its logs say why; fix that, then Repair.")
                return
            set_step(n, WAITING, "working", f"{e}{container_trouble(n)}")
        except Exception as e:  # noqa: BLE001 - recorded on the agent, never left at "working"
            with lock:
                if live(n):
                    set_step(n, WAITING, "failed", detail := redact(str(e), state[n]))
                    audit(WAITING.replace("_", "-"), n, detail)  # audited by its name, as the others are
            return
        time.sleep(every)


def container_trouble(n: str) -> str:
    """While step 3 waits: say so if the container isn't running, since then its daemon never registers."""
    try:
        c = container(n)
        status = c.status if c else "missing"
    except (HTTPException, DockerException):
        return ""
    return "" if status == "running" else f" (but its container is {status}: see its logs)"


def start_waiting(n: str):
    """Start step 3 for agent `n`, unless it is already under way."""
    if (t := workers.get(n)) and t.is_alive():
        return
    state[n]["setup"][WAITING] = {"state": "working", "detail": board.LOOKING}
    workers[n] = t = threading.Thread(target=finish_waiting, args=(n,), name=f"{WAITING}-{n}", daemon=True)
    t.start()


def setup_view(n: str, status: str) -> dict:
    """Each step's state, and whether the agent is set up: all of them done."""
    a = state[n]
    if a.get("deleting"):
        first = {"state": "failed", "detail": a["last_error"] or "being deleted: delete it again to finish"}
    elif a["last_error"]:
        first = {"state": "failed", "detail": a["last_error"]}
    elif status == "missing":
        first = {"state": "failed", "detail": "its container is missing: Start or Repair recreates it"}
    else:
        first = {"state": "done", "detail": f"container {cname(n)}" + "".join(role.summary(a) for role in ROLES)}
    steps = [{"step": "rookery", **first}]
    for step, _ in STEPS:
        steps.append({"step": step, **a["setup"].get(step, {"state": "waiting", "detail": "not checked yet"})})
    return {"complete": all(s["state"] == "done" for s in steps),
            "failed": any(s["state"] == "failed" for s in steps), "steps": steps}


def boot_agents():
    """What AgentHost does for its agents when it starts: every setup step of each, so every agent
    runs again (also after its stack stopped them all), except those stopped here."""
    with lock:
        for n in state:
            try:
                provision(n, "boot")
            except HTTPException:
                pass
