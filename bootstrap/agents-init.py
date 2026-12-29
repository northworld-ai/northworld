#!/usr/bin/env python3
"""Create the starting agents listed in NORTHWORLD_AGENTS, on every side:

  1. the Rookery: the agent's container, its own Forgejo user, its wuji token and
     its Multica runtime account (whose token its daemon registers with);
  2. Forgejo: that user joins the `agents` team, so it can work in every
     repository of the Northworld organisation (and nowhere else);
  3. Multica: an agent of the same name on the runtime the container registers
     (the Rookery creates one too, so either may win; the result is shared).

The first agent also gets the starter task when it is created: an issue to fix
the typo in ORG/starter's README (forgejo-init creates that repository).

Safe to re-run: anything that already exists is left as it is. Agents you
remove from the list are not deleted; delete them in the Rookery and Multica.

In Compose it runs as the agents-init service. To run it by hand, point it at
the three services and at a directory holding the same token files
(agents-init/rookery.env, forgejo-team/forgejo.env, multica-token/multica.env):

  NW_ORG=northworld NW_AGENTS=richard NW_RUN_DIR=./run \
  NW_ROOKERY_URL=http://127.0.0.1:8000 NW_FORGEJO_API=http://127.0.0.1:3000/api/v1 \
  MULTICA_API=http://127.0.0.1:8080 python3 bootstrap/agents-init.py
"""
import json
import os
import re
import sys
import time
import urllib.error
import urllib.request

ROOKERY = os.environ.get("NW_ROOKERY_URL", "http://rookery:8000").rstrip("/")
FORGEJO = os.environ.get("NW_FORGEJO_API", "http://forgejo:3000/api/v1").rstrip("/")
MULTICA = os.environ.get("MULTICA_API", "http://multica-api:8080").rstrip("/")
RUN_DIR = os.environ.get("NW_RUN_DIR", "/run/northworld")
ORG = os.environ["NW_ORG"]
SLUG = os.environ.get("NW_WORKSPACE_SLUG", "northworld")
CLAUDE = bool(os.environ.get("NW_HAS_CLAUDE_LOGIN"))
NAMES = [n.strip().lower() for n in os.environ.get("NW_AGENTS", "").split(",") if n.strip()]
GIT_URL = os.environ.get("NW_GIT_URL", "http://git.northworld.internal/").rstrip("/")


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


def items(found, key):
    if isinstance(found, dict):
        return found.get(key) or []
    return found or []


def until(what, fn, seconds):
    deadline = time.time() + seconds
    while True:
        try:
            result = fn()
            if result:
                return result
        except (OSError, HTTPStatusError) as e:
            if time.time() > deadline:
                raise RuntimeError(f"{what}: {e}") from None
        if time.time() > deadline:
            raise RuntimeError(f"{what}: not ready after {seconds}s")
        time.sleep(5)


def main():
    if not NAMES:
        log("NORTHWORLD_AGENTS is empty; nothing to create")
        return 0
    bad = [n for n in NAMES if not re.fullmatch(r"[a-z0-9][a-z0-9-]{0,30}", n)]
    if bad:
        raise RuntimeError(f"agent names must be lowercase letters, digits and '-': {bad}")

    rookery = {"Authorization": "Bearer " + env_file(f"{RUN_DIR}/agents-init/rookery.env", "AGENTHOST_TOKEN")}
    forgejo = {"Authorization": "token " + env_file(f"{RUN_DIR}/forgejo-team/forgejo.env", "FORGEJO_TEAM_TOKEN")}
    multica = {"Authorization": "Bearer " + env_file(f"{RUN_DIR}/multica-token/multica.env", "MULTICA_TOKEN"),
               "X-Workspace-Slug": SLUG}

    # The Rookery answers once it has built the agent image (minutes, on a first start).
    until("the Rookery", lambda: call("GET", f"{ROOKERY}/agents", headers=rookery) is not None, 1800)
    team = next(t for t in call("GET", f"{FORGEJO}/orgs/{ORG}/teams", headers=forgejo) if t["name"] == "agents")
    runtime, model = ("claude", "praxis-claude-sonnet") if CLAUDE else ("opencode", "wuji/praxis-xl")

    for name in NAMES:
        try:
            agent = call("GET", f"{ROOKERY}/agents/{name}", headers=rookery)
        except HTTPStatusError as e:
            if e.status != 404:
                raise
            log(f"{name}: creating its container (Rookery)")
            agent = call("POST", f"{ROOKERY}/agents", {"name": name}, headers=rookery, timeout=600)
        user = agent.get("forgejo_user")
        if user:
            call("PUT", f"{FORGEJO}/teams/{team['id']}/members/{user}", headers=forgejo)
            log(f"{name}: {user} can work in every repository of {ORG}")

        display = name[:1].upper() + name[1:]
        existing = items(call("GET", f"{MULTICA}/api/agents", headers=multica), "agents")
        if any(a.get("name", "").lower() == name for a in existing):
            continue

        def registered():
            for rt in items(call("GET", f"{MULTICA}/api/runtimes", headers=multica), "runtimes"):
                if rt.get("daemon_id") == f"agenthost-{name}" and rt.get("provider") == runtime:
                    return rt
            return None

        rt = until(f"{name}: its {runtime} runtime in Multica", registered, 900)
        try:
            created = call("POST", f"{MULTICA}/api/agents", {"name": display, "runtime_id": rt["id"], "model": model},
                           headers=multica)
        except HTTPStatusError as e:
            # The Rookery creates the same agent in its own setup, so it may have
            # won the race; use its result instead.
            if e.status not in (400, 409):
                raise
            created = next((a for a in items(call("GET", f"{MULTICA}/api/agents", headers=multica), "agents")
                            if a.get("name") == display), None)
            if created is None:
                raise
        log(f"{name}: Multica agent {display} is in place ({runtime}, {model})")
        if name == NAMES[0]:
            starter = f"{GIT_URL}/{ORG}/starter"
            call("POST", f"{MULTICA}/api/issues", headers=multica, body={
                "title": "Fix the typo in the README", "status": "todo",
                "description": f"Fix the typo in the README of {starter}, and open a pull request.",
                "assignee_type": "agent", "assignee_id": created["id"]})
            log(f"{name}: starter task assigned; its pull request appears at {starter}/pulls")
    return 0


if __name__ == "__main__":
    try:
        sys.exit(main())
    except Exception as e:  # noqa: BLE001
        log(f"failed: {e}")
        sys.exit(1)
