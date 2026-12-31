#!/usr/bin/env python3
# SPDX-License-Identifier: AGPL-3.0-only
"""Add the starting agents listed in NORTHWORLD_AGENTS, through the Rookery.

NORTHWORLD_AGENTS is comma-separated NAME=HARNESS:MODEL, e.g.
richard=claude:claude-sonnet-5-5,gilfoyle=opencode:wuji/glm-5.3 (the wizard
writes it so). The harness is what runs the agent's tasks in Multica, the model
its provider's own name; either may be left out for the Rookery's default.

Adding an agent is one operation in the Rookery, the same as its Add agent
button. It does every step:

  1. the agent's container, its own Forgejo user, its wuji token and its own Multica
     runtime account (whose token its daemon registers with);
  2. that user joins the `agents` team, so it can work in every repository of
     the Northworld organisation (and nowhere else);
  3. its registration in Multica: an agent of the same name, on the runtime its
     container registers, with its harness and model.

For an agent that already exists this asks the Rookery to Repair it, which
redoes any step that is missing (and leaves an agent you stopped in the
Rookery stopped). Then it waits until each agent is set up, saying how each
step went.

The first agent also gets the starter task when this adds it: an issue to fix
the typo in ORG/starter's README (forgejo-init creates that repository).

Safe to re-run. Agents you remove from the list are not deleted: delete them in
the Rookery (and archive them in Multica).

In Compose it runs as the agents-init service. To run it by hand, point it at
the Rookery and Multica, and at a directory holding the same token files
(agents-init/rookery.env, multica-token/multica.env):

  NW_ORG=northworld NW_AGENTS=richard NW_RUN_DIR=./run \\
  NW_ROOKERY_URL=http://127.0.0.1:8000 MULTICA_API=http://127.0.0.1:8080 python3 bootstrap/agents-init.py
"""
import json
import os
import re
import sys
import time
import urllib.error
import urllib.request

ROOKERY = os.environ.get("NW_ROOKERY_URL", "http://rookery:8000").rstrip("/")
MULTICA = os.environ.get("MULTICA_API", "http://multica-api:8080").rstrip("/")
RUN_DIR = os.environ.get("NW_RUN_DIR", "/run/northworld")
ORG = os.environ["NW_ORG"]
SLUG = os.environ.get("NW_WORKSPACE_SLUG", "northworld")
GIT_URL = os.environ.get("NW_GIT_URL", "http://git.northworld.internal/").rstrip("/")
WAIT = int(os.environ.get("NW_AGENTS_WAIT", "1200"))  # seconds, for every agent's setup to finish
STEPS = {"rookery": "container and credentials", "forgejo_team": "Forgejo team",
         "multica_agent": "Multica agent"}
# Northworld's name rules for an agent: copies of providers/rules.py's, which test.sh keeps
# equal. The reserved names are compose.yaml's services', aliases and container names, which
# an agent's hostname (its name) would take over on the agents' network.
AGENT_NAME = re.compile(r"^[a-z0-9][a-z0-9-]{0,30}$")
RESERVED_AGENT_NAMES = frozenset({
    "agent-door", "agents-init", "dreamers", "forgejo", "forgejo-init", "forgejo-volume", "front-door",
    "mlflow", "multica-api", "multica-init", "multica-web", "postgres", "rookery", "setup",
    "wuji", "wuji-admin", "northworld-agent-door-1", "northworld-wuji-1",
})
# The Rookery's default container prefix: each agent's container is <prefix>-<name>, so an agent
# called <prefix>-richard would take agent richard's container name on that network.
CONTAINER_PREFIX = "agenthost"


def entries(text):
    """NAME=HARNESS:MODEL entries as (name, harness or None, model or None). Models may hold ':'."""
    out = []
    for item in (i.strip() for i in text.split(",")):
        if item:
            name, _, rest = item.partition("=")
            harness, _, model = rest.partition(":")
            out.append((name.strip().lower(), harness.strip().lower() or None, model.strip() or None))
    return out


AGENTS = entries(os.environ.get("NW_AGENTS", ""))


def log(msg):
    print(f"agents-init: {msg}", flush=True)


def env_file(path, var):
    with open(path) as f:
        m = re.search(rf"{var}='([^']+)'", f.read())
    if not m:
        raise RuntimeError(f"{var} missing from {path}")
    return m.group(1)


class HTTPStatusError(RuntimeError):
    def __init__(self, status, msg):
        super().__init__(msg)
        self.status = status


def call(method, url, body=None, headers=None, timeout=60):
    req = urllib.request.Request(url, method=method,
                                 data=None if body is None else json.dumps(body).encode())
    req.add_header("Accept", "application/json")
    if body is not None:
        req.add_header("Content-Type", "application/json")
    for k, v in (headers or {}).items():
        req.add_header(k, v)
    try:
        with urllib.request.urlopen(req, timeout=timeout) as r:
            raw = r.read()
    except urllib.error.HTTPError as e:
        detail = e.read()[:300].decode(errors="replace")
        raise HTTPStatusError(e.code, f"{method} {url} -> {e.code}: {detail}") from None
    return json.loads(raw) if raw else None


ROOKERY_AUTH = {}


def rookery(method, path, body=None, timeout=60):
    return call(method, ROOKERY + path, body, ROOKERY_AUTH, timeout)


def rookery_up(seconds):
    """The Rookery answers once it has built the agent image (minutes, on a first start)."""
    deadline = time.time() + seconds
    while True:
        try:
            return rookery("GET", "/agents")
        except (OSError, HTTPStatusError) as e:
            if time.time() > deadline:
                raise RuntimeError(f"the Rookery: {e}") from None
        time.sleep(5)


def add(name, harness, model):
    """Add the agent with its harness and model, or Repair it if the Rookery has it already. True if
    this added it. A 502 means it was kept with its error, which its setup shows."""
    try:
        agent = rookery("GET", f"/agents/{name}")
    except HTTPStatusError as e:
        if e.status != 404:
            raise
        spec = {"name": name, **({"harness": harness} if harness else {}), **({"model": model} if model else {})}
        log(f"{name}: adding it (Rookery), {harness or 'default harness'} with {model or 'its default model'}")
        action, added = ("POST", "/agents", spec), True
    else:
        log(f"{name}: in the Rookery already; checking every step (Repair)")
        had = (agent.get("harness"), agent.get("model"))
        if (harness or had[0], model or had[1]) != had:
            log(f"{name}: keeps the harness and model it was added with ({had[0]}, {had[1]}), not"
                f" {harness}:{model}. Change its model on the agent in Multica")
        action, added = ("POST", f"/agents/{name}/repair", None), False
    try:
        rookery(*action, timeout=600)
    except HTTPStatusError as e:
        if e.status != 502:
            raise
    return added


def settle(names):
    """Wait until every agent is set up, logging each step as it changes. Returns the agents set up,
    by name, and whether all of them are."""
    seen, pending, ready, ok = {}, list(names), {}, True
    deadline = time.time() + WAIT
    while pending:
        for name in list(pending):
            agent = rookery("GET", f"/agents/{name}")
            setup = agent["setup"]
            for s in setup["steps"]:
                line = f"{s['state']}, {s['detail']}"
                if seen.get((name, s["step"])) != line:
                    seen[(name, s["step"])] = line
                    log(f"{name}: {STEPS.get(s['step'], s['step'])}: {line}")
            if agent.get("stopped"):  # Repair checked it and left it stopped: nothing more happens until a Start
                log(f"{name}: stopped in the Rookery, so left stopped. Start it there to put it back to work")
                pending.remove(name)
            elif setup["complete"]:
                ready[name] = agent
                log(f"{name}: ready. Assign {agent.get('multica_agent') or name} an issue in Multica")
                pending.remove(name)
            elif setup["failed"]:
                log(f"{name}: not set up. Fix the cause above, then press Repair on its page in the Rookery"
                    " (or run: just up)")
                pending.remove(name)
                ok = False
        if pending and time.time() > deadline:
            log(f"still not set up after {WAIT}s: {', '.join(pending)}. Their pages in the Rookery show"
                " each step")
            return ready, False
        if pending:
            time.sleep(5)
    return ready, ok


def starter_task(name, display):
    """Give the agent the starter task: an issue, assigned to its Multica agent."""
    multica = {"Authorization": "Bearer " + env_file(f"{RUN_DIR}/multica-token/multica.env", "MULTICA_TOKEN"),
               "X-Workspace-Slug": SLUG}
    found = call("GET", f"{MULTICA}/api/agents", headers=multica)
    agents = (found.get("agents") or []) if isinstance(found, dict) else (found or [])
    agent = next((a for a in agents if (a.get("name") or "").lower() == name), None)
    if agent is None:
        raise RuntimeError(f"no Multica agent {display} to give the starter task to")
    starter = f"{GIT_URL}/{ORG}/starter"
    call("POST", f"{MULTICA}/api/issues", headers=multica, body={
        "title": "Fix the typo in the README", "status": "todo",
        "description": f"Fix the typo in the README of {starter}, and open a pull request.",
        "assignee_type": "agent", "assignee_id": agent["id"]})
    log(f"{name}: starter task assigned; its pull request appears at {starter}/pulls")


def main():
    if not AGENTS:
        log("NORTHWORLD_AGENTS is empty; nothing to add")
        return 0
    bad = [n for n, _, _ in AGENTS if not AGENT_NAME.fullmatch(n)]
    if bad:
        raise RuntimeError(f"agent names must be lowercase letters, digits and '-': {bad}")
    ROOKERY_AUTH["Authorization"] = "Bearer " + env_file(f"{RUN_DIR}/agents-init/rookery.env", "AGENTHOST_TOKEN")
    have = {a.get("name") for a in rookery_up(1800) or []}
    # Only a new agent may not take a service's name, or one an agent's container has: one the Rookery has
    # already is repaired as any other.
    taken = [n for n, _, _ in AGENTS if n in RESERVED_AGENT_NAMES and n not in have]
    prefixed = [n for n, _, _ in AGENTS if n.startswith(CONTAINER_PREFIX + "-") and n not in have]
    if taken or prefixed:
        raise RuntimeError("; ".join(
            ([f"these are Northworld's services' names, which an agent can't take: {taken}"] if taken else [])
            + ([f"these start with {CONTAINER_PREFIX}-, as agents' containers are named, which an agent can't "
                f"take: {prefixed}"] if prefixed else [])))
    tried, added, ok = [], set(), True
    for name, harness, model in AGENTS:
        try:
            if add(name, harness, model):
                added.add(name)
            tried.append(name)
        except (OSError, HTTPStatusError) as e:
            log(f"{name}: failed: {e}")
            ok = False
    ready, all_ready = settle(tried)
    first = AGENTS[0][0]
    if first in added and first in ready and ready[first].get("multica_agent"):
        try:
            starter_task(first, ready[first]["multica_agent"])
        except (OSError, HTTPStatusError, RuntimeError) as e:
            log(f"{first}: no starter task: {e}")
            ok = False
    return 0 if all_ready and ok else 1


if __name__ == "__main__":
    try:
        sys.exit(main())
    except Exception as e:  # noqa: BLE001
        log(f"failed: {e}")
        sys.exit(1)
