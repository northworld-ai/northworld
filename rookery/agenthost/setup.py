# SPDX-License-Identifier: AGPL-3.0-only
"""Setup: the steps that make an agent available for work, provision() that runs them, and repair."""
import io
import tarfile
import threading
import time
import urllib.error

from docker.errors import DockerException
from fastapi import HTTPException

from agenthost.board import NotYet, multica_account, multica_agent, multica_configured
from agenthost.config import (
    FORGEJO_ADMIN_TOKEN, FORGEJO_DREAMS_ORG, FORGEJO_DREAMS_TOKEN, FORGEJO_TEAM_TOKEN, FORGEJO_URL, MULTICA_POLL,
    MULTICA_RUNTIME_WAIT,
)
from agenthost.dreams import is_dreaming
from agenthost.fleet import cname, container, dvname, run, volume_job
from agenthost.forge import (
    dreams_configured, dreams_repo, dreams_repo_name, dreams_tarball, fingerprint, forgejo_account, forgejo_error,
    join_team, ssh_key, team_configured,
)
from agenthost.gateway import wuji_token
from agenthost.state import audit, lock, redact, save, state, workers


def provision(n: str, action: str):
    """Every setup step (see "Setup" below): ensure the agent's Forgejo account and SSH key, wuji
    token and Multica runtime account, `run(n)`, then its team membership, its dreams repository and
    its copy, and its Multica agent (that one finishes in the background). Raises 502 with a redacted
    error when step 1 fails.

    An agent stopped here stays stopped: its container is only made sure of, and its Multica agent
    waits for it to start (that step needs the container's daemon), unless it is done already."""
    a = state[n]
    if a.get("deleting"):  # its credentials are being revoked: nothing may start it again
        raise HTTPException(409, f"{n} is being deleted: delete it again to finish")
    if is_dreaming(n):  # bedtime has it, and starts it again itself when the dream is over
        raise HTTPException(409, f"{n} is dreaming: wait for the dream to finish (its page shows it)")
    stopped = bool(a.get("stopped"))
    try:
        if FORGEJO_URL and FORGEJO_ADMIN_TOKEN and not a.get("forgejo"):
            a["forgejo"] = forgejo_account(n)
        if FORGEJO_URL and FORGEJO_ADMIN_TOKEN and a.get("forgejo"):
            ssh_key(n)  # before the container starts, so git over SSH works from its first task
        if not a.get("wuji"):  # wuji is the only way agents reach a model; wuji_token says if it isn't set up
            a["wuji"] = wuji_token(n)
            save()  # wuji shows the token once: keep it even if starting the container fails
        if multica_configured() and not (a.get("multica") or {}).get("token"):
            a["multica"] = multica_account(n)
            save()  # Multica shows the token once, like wuji
        run(n, start=not stopped)
        a["last_error"] = None
    except urllib.error.HTTPError as e:
        a["last_error"] = redact(forgejo_error(e), a)
    except (DockerException, OSError, ValueError) as e:
        a["last_error"] = redact(str(e), a)
    join_team(n)
    dreams_step(n)
    if a["last_error"]:
        if multica_configured():
            a["setup"]["multica_agent"] = {"state": "waiting",
                                           "detail": "waits for step 1 (container and credentials), which failed"}
    elif stopped:
        if not multica_configured():
            a["setup"].pop("multica_agent", None)
        elif a["setup"].get("multica_agent", {}).get("state") != "done" \
                and not ((t := workers.get(n)) and t.is_alive()):
            a["setup"]["multica_agent"] = {"state": "waiting",
                                           "detail": "waits for the agent to start: it is stopped (Start it)"}
    else:
        start_multica(n)
    save()
    audit(action, n, a["last_error"])
    if a["last_error"]:
        raise HTTPException(502, a["last_error"])


# --- Setup: what makes an agent available for work ---------------------------
# Adding an agent is one operation, with three steps:
#   1. "rookery": its container, its Forgejo user and SSH key, its wuji token and its
#      Multica runtime account (provision, above);
#   2. "forgejo_team": that Forgejo user is a member of FORGEJO_TEAM;
#   3. "multica_agent": a Multica agent in MULTICA_WORKSPACE, on the runtime its container registers;
#   4. "dreams": its dreams repository <FORGEJO_DREAMS_ORG>/<name>, and the copy of it at /dreams.
# Steps 2 to 4 are optional (off when not configured) and recorded in state[n]["setup"] as
# {"state": "done" | "working" | "waiting" | "failed", "detail": str}. Every step is checked again,
# and redone if missing, on each start, restart and repair, and when AgentHost starts. Step 3 waits
# for the container's daemon to register its runtime, so it runs in a thread of its own.


def live(n: str) -> bool:
    """The agent exists and is not being deleted: a step-3 thread for it carries on."""
    return n in state and not state[n].get("deleting")


def set_step(n: str, step: str, st: str, detail: str):
    with lock:
        if live(n) and state[n]["setup"].get(step) != (new := {"state": st, "detail": detail}):
            state[n]["setup"][step] = new
            save()


def finish_multica(n: str):
    """Step 3, in its own thread: look every MULTICA_POLL seconds, for up to MULTICA_RUNTIME_WAIT."""
    deadline = time.monotonic() + MULTICA_RUNTIME_WAIT
    while live(n):
        try:
            set_step(n, "multica_agent", "done", multica_agent(n))
            return
        except NotYet as e:
            if time.monotonic() >= deadline:
                set_step(n, "multica_agent", "failed",
                         f"{e}, still not there after {MULTICA_RUNTIME_WAIT:g} s{container_trouble(n)}. "
                         "Its logs say why; fix that, then Repair.")
                return
            set_step(n, "multica_agent", "working", f"{e}{container_trouble(n)}")
        except Exception as e:  # noqa: BLE001 - recorded on the agent, never left at "working"
            with lock:
                if live(n):
                    set_step(n, "multica_agent", "failed", detail := redact(str(e), state[n]))
                    audit("multica-agent", n, detail)
            return
        time.sleep(MULTICA_POLL)


def container_trouble(n: str) -> str:
    """While step 3 waits: say so if the container isn't running, since then its daemon never registers."""
    try:
        c = container(n)
        status = c.status if c else "missing"
    except (HTTPException, DockerException):
        return ""
    return "" if status == "running" else f" (but its container is {status}: see its logs)"


def start_multica(n: str):
    """Start step 3 for agent `n`, unless it is already under way."""
    if not multica_configured():
        state[n]["setup"].pop("multica_agent", None)
        return
    if (t := workers.get(n)) and t.is_alive():
        return
    state[n]["setup"]["multica_agent"] = {"state": "working", "detail": "looking for it in Multica"}
    workers[n] = t = threading.Thread(target=finish_multica, args=(n,), name=f"multica-{n}", daemon=True)
    t.start()

# Runs in the one-shot container, as root with no capabilities, no network and only the dreams
# volume (at $DREAMS): unpack $TARBALL there, then remove whatever the tar doesn't have, so the
# volume ends up holding exactly the repository's files. Existing files are only ever overwritten
# or removed, never emptied first, so an agent reading /dreams meanwhile sees no gap.
DREAMS_SYNC_SCRIPT = ('set -eu; cd "$DREAMS"; tar -x --no-same-owner -f "$TARBALL"; '
                      'tar -t -f "$TARBALL" | sed "s#/*\\$##" | sort -u > "$TARBALL.keep"; '
                      'find . -mindepth 1 | sed "s#^\\./##" | sort > "$TARBALL.have"; '
                      'comm -23 "$TARBALL.have" "$TARBALL.keep" | while IFS= read -r p; do rm -rf -- "$p"; done; '
                      'rm -f "$TARBALL.keep" "$TARBALL.have"')


def dreams_copy(n: str, tarball: bytes):
    """Make the dreams volume hold exactly the files in `tarball` (DREAMS_SYNC_SCRIPT), in a one-shot
    container (volume_job)."""
    volume_job(n, "dreams", dvname(n), "/dreams", DREAMS_SYNC_SCRIPT,
               {"DREAMS": "/dreams", "TARBALL": "/tmp/dreams.tar"}, io.BytesIO(tarball), len(tarball))


def dreams_sync(n: str) -> int:
    """Bring the copy at /dreams up to date with the repository. Returns how many files it holds."""
    branch = dreams_repo(n).get("default_branch") or "main"
    tarball, files = dreams_tarball(n, branch)
    dreams_copy(n, tarball)
    return files


def dreams_step(n: str):
    """Step 4: the agent's dreams repository exists, with its README, and its volume holds a copy."""
    a = state[n]
    if not dreams_configured():
        a["setup"].pop("dreams", None)
        return
    repo = dreams_repo_name(n)
    try:
        if FORGEJO_DREAMS_TOKEN in (FORGEJO_ADMIN_TOKEN, FORGEJO_TEAM_TOKEN):
            raise ValueError("FORGEJO_DREAMS_TOKEN is the Forgejo admin or team token, which reaches more than "
                             f"{FORGEJO_DREAMS_ORG}: give the user that owns {FORGEJO_DREAMS_ORG} a token of its own")
        files = dreams_sync(n)
        a["setup"]["dreams"] = {"state": "done", "detail": f"{repo}, copied to /dreams "
                                                           f"({files} file{'' if files == 1 else 's'})"}
    except urllib.error.HTTPError as e:
        a["setup"]["dreams"] = {"state": "failed", "detail": redact(f"{repo}: {forgejo_error(e)}", a)}
    except (DockerException, OSError, ValueError, KeyError, TypeError, AttributeError, tarfile.TarError) as e:
        a["setup"]["dreams"] = {"state": "failed", "detail": redact(f"{repo}: {getattr(e, 'reason', e)}", a)}
    audit("dreams", n, None if a["setup"]["dreams"]["state"] == "done" else a["setup"]["dreams"]["detail"])


def setup_view(n: str, status: str) -> dict:
    """Each step's state, and whether the agent is set up: all of them done (or off)."""
    a = state[n]
    if a.get("deleting"):
        first = {"state": "failed", "detail": a["last_error"] or "being deleted: delete it again to finish"}
    elif a["last_error"]:
        first = {"state": "failed", "detail": a["last_error"]}
    elif status == "missing":
        first = {"state": "failed", "detail": "its container is missing: Start or Repair recreates it"}
    else:
        fj = (a.get("forgejo") or {}).get("user")
        key = (a.get("ssh_key") or {}).get("key")
        first = {"state": "done", "detail": f"container {cname(n)}" + (f", Forgejo user {fj}" if fj else "")
                 + (f", SSH key {fingerprint(key)}" if key else "")
                 + (", wuji token" if a.get("wuji") else "") + (", Multica token" if a.get("multica") else "")}
    steps = [{"step": "rookery", **first}]
    for step, on in (("forgejo_team", team_configured()), ("multica_agent", multica_configured()),
                     ("dreams", dreams_configured())):
        if on:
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
