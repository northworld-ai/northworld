#!/usr/bin/env python3
# SPDX-License-Identifier: AGPL-3.0-only
"""Multica first-run setup: sign in as the Northworld admin, create the
workspace, and mint the token every agent's daemon registers with, plus
a second one for your browser that only your front door reads (it signs
you in to Multica; see doors/front-door.Caddyfile).

On every start it also keeps the workspace in step with .env: its issue
prefix (NORTHWORLD_ISSUE_PREFIX: issues are NW-1, NW-2, ...), and its
repository list, which gets ORG/starter (forgejo-init creates it, and the
first agent's starter task is in it) and the Forgejo copy of each git URL in
NORTHWORLD_REPOS (forgejo-init makes the copies: files, no history). Each
copy's description names its original, a read-only remote agents can fetch
when they need its history or changes. Each is listed once, and repositories
you add in Multica are kept. Its agents' Git identity is kept the runtime
host's (see configure).

No email is configured, so the backend logs each one-time code. This asks
for one and then waits for it to be handed back through the secrets volume
(`just bootstrap` does that, reading the newest code from the logs; the
code file is /run/northworld/multica-token/signin-code). Safe to re-run:
a token that still works is kept.
"""
import json
import os
import re
import sys
import time
import urllib.error
import urllib.request

API = os.environ.get("MULTICA_API", "http://multica-api:8080").rstrip("/")
EMAIL = os.environ["NW_ADMIN_EMAIL"].strip().lower()
WS_NAME = os.environ.get("NW_WORKSPACE_NAME", "Northworld")
WS_SLUG = os.environ.get("NW_WORKSPACE_SLUG", "northworld")
OUT = os.environ.get("NW_MULTICA_TOKEN_FILE", "/run/northworld/multica-token/multica.env")
CODE_FILE = os.environ.get(
    "NW_SIGNIN_CODE_FILE", os.path.join(os.path.dirname(OUT), "signin-code"))
BROWSER_OUT = os.environ.get("NW_MULTICA_BROWSER_TOKEN_FILE", "/run/northworld/multica-browser/token")
PREFIX = os.environ.get("NW_ISSUE_PREFIX", "NW").strip().upper()
REPOS = os.environ.get("NW_REPOS", "")
ORG = os.environ.get("NW_ORG", "northworld")
GIT_URL = os.environ.get("NW_GIT_URL", "http://git.northworld.internal/").rstrip("/")
STARTER_DESCRIPTION = "The starter repository: a README with a typo, for the first agent's first task"


class HTTPStatusError(RuntimeError):
    def __init__(self, status, msg):
        super().__init__(msg)
        self.status = status


def log(msg):
    print(f"multica-init: {msg}", flush=True)


def call(method, url, body=None, token=None):
    req = urllib.request.Request(url, method=method,
                                 data=None if body is None else json.dumps(body).encode())
    req.add_header("Accept", "application/json")
    if body is not None:
        req.add_header("Content-Type", "application/json")
    if token:
        req.add_header("Authorization", f"Bearer {token}")
    try:
        with urllib.request.urlopen(req, timeout=30) as r:
            raw = r.read()
    except urllib.error.HTTPError as e:
        detail = e.read()[:300].decode(errors="replace")
        raise HTTPStatusError(e.code, f"{method} {url} -> {e.code}: {detail}") from None
    return json.loads(raw) if raw else None


def wait_for(url, seconds=600):
    deadline = time.time() + seconds
    while True:
        try:
            with urllib.request.urlopen(url, timeout=5):
                return
        except Exception as e:  # noqa: BLE001
            if time.time() > deadline:
                raise RuntimeError(f"{url} not ready after {seconds}s: {e}") from None
            time.sleep(3)


def saved_token():
    try:
        with open(OUT) as f:
            m = re.search(r"MULTICA_TOKEN='([^']+)'", f.read())
    except FileNotFoundError:
        return None
    return m.group(1) if m else None


def works(token):
    try:
        call("GET", f"{API}/api/me", token=token)
        return True
    except HTTPStatusError as e:
        if e.status not in (401, 403):
            raise
        return False


def repo_urls(text):
    """NORTHWORLD_REPOS as (url, name): the same rule as forgejo-init.sh, which names
    each copy after the URL's last part, without .git. Anything else is skipped."""
    out = []
    for url in (u.strip() for u in text.split(",")):
        if not url:
            continue
        name = url.rstrip("/").rsplit("/", 1)[-1].removesuffix(".git")
        if not (re.fullmatch(r"(https?|git)://[A-Za-z0-9.:@_~%+-]+/[A-Za-z0-9._~%+/:@-]+", url)
                and re.fullmatch(r"[A-Za-z0-9._-]+", name)):
            log(f"skipped '{url}' in NORTHWORLD_REPOS: not a git URL (https://host/path/name.git)")
            continue
        out.append((url, name))
    return out


def configure(token):
    """Bring the workspace's issue prefix and repository list in step with .env,
    and keep its agents' Git identity the runtime host's.

    Multica makes a new workspace with "Managed Bot identity" (multica[bot], for
    repositories connected through its GitHub App). There, a repository that isn't
    connected may only be checked out for a task its agent's own account started,
    and each Northworld agent has an account of its own, so every task you give one
    was refused ("not connected to the workspace GitHub App"). Northworld's
    repositories are in Forgejo, which an agent reaches with its own Forgejo user's
    credentials, in its container: that is "Runtime host Git identity" (host)."""
    ws = find_workspace(token)
    if ws is None:
        log(f"couldn't find workspace {WS_SLUG} to set its prefix and repositories")
        return
    change = {}
    if ws.get("issue_prefix") != PREFIX:
        change["issue_prefix"] = PREFIX
    settings = ws.get("settings") if isinstance(ws.get("settings"), dict) else {}
    if settings.get("agent_git_identity_mode") != "host":
        # Multica replaces the settings whole: send the rest back as they are.
        change["settings"] = {**settings, "agent_git_identity_mode": "host"}
    repos = list(ws.get("repos") or [])
    known = {r.get("url") for r in repos if isinstance(r, dict)}
    # starter first: forgejo-init always creates it, and the first agent's task is in it.
    wanted = [(f"{GIT_URL}/{ORG}/starter.git", STARTER_DESCRIPTION)]
    wanted += [(f"{GIT_URL}/{ORG}/{name}.git", f"A copy of {url}: its default branch's files, without "
                                               f"history. Upstream (read-only): fetch it as another remote "
                                               f"when you need its history or changes")
               for url, name in repo_urls(REPOS)]
    added = []
    for copy, description in wanted:
        if copy not in known:
            known.add(copy)
            added.append((copy, description))
            repos.append({"url": copy, "description": description})
    if added:
        change["repos"] = repos
    if not change:
        return
    try:
        call("PATCH", f"{API}/api/workspaces/{ws['id']}", change, token=token)
    except HTTPStatusError as e:
        log(f"couldn't update workspace {WS_SLUG}: {e}")
        return
    if "issue_prefix" in change:
        log(f"issue prefix is now {PREFIX}: issues are {PREFIX}-1, {PREFIX}-2, ...")
    if "settings" in change:
        log("agents use the runtime host's Git identity: each pushes to Forgejo as its own user")
    for copy, _ in added:
        log(f"added {copy} to the workspace's repositories")


def write_file(path, content):
    tmp = path + ".tmp"
    if os.path.exists(tmp):
        os.remove(tmp)
    with open(tmp, "w") as f:
        f.write(content)
    os.chmod(tmp, 0o444)
    os.replace(tmp, path)


def mint(token, name):
    pat = call("POST", f"{API}/api/tokens", {"name": name}, token=token)["token"]
    if not re.fullmatch(r"[A-Za-z0-9_\-.]+", pat):
        raise RuntimeError("unexpected token format")
    return pat


def browser_token(token):
    """Your browser's own token: the front door sends it for you (only for a
    browser holding the northworld_you cookie). Kept while it works."""
    try:
        with open(BROWSER_OUT) as f:
            saved = f.read().strip()
    except FileNotFoundError:
        saved = ""
    if saved and works(saved):
        return
    write_file(BROWSER_OUT, mint(token, "northworld-browser") + "\n")
    log("issued your browser's Multica token (the front door signs you in with it)")


def delivered_code():
    """A code handed back via the secrets volume, or None. Consumes the file."""
    try:
        with open(CODE_FILE) as f:
            code = f.read().strip()
    except FileNotFoundError:
        return None
    try:
        os.remove(CODE_FILE)
    except OSError:
        pass
    return code if re.fullmatch(r"[0-9]{6}", code) else None


def wait_for_code(minutes):
    deadline = time.time() + minutes * 60
    while True:
        code = delivered_code()
        if code:
            return code
        if time.time() > deadline:
            return None
        time.sleep(5)


def sign_in():
    while True:
        call("POST", f"{API}/auth/send-code", {"email": EMAIL})
        log(f"sign-in code for {EMAIL} requested; it's in the backend's logs:"
            " `just show` prints it, `just bootstrap` hands it back")
        code = wait_for_code(25)
        if code is None:
            log("no code was handed back in 25 minutes; requesting a fresh one"
                " (the old code has expired)")
            continue
        try:
            return call("POST", f"{API}/auth/verify-code",
                        {"email": EMAIL, "code": code})["token"]
        except HTTPStatusError as e:
            log(f"code {code} did not work ({e.status}: expired or already used);"
                " requesting a fresh one — run `just bootstrap` again")


def find_workspace(token):
    found = call("GET", f"{API}/api/workspaces", token=token)
    if isinstance(found, dict):
        found = found.get("workspaces") or []
    return next((ws for ws in found if ws.get("slug") == WS_SLUG), None)


def workspace(jwt):
    ws = find_workspace(jwt)
    if ws is not None:
        return ws
    log(f"creating workspace {WS_NAME} ({WS_SLUG})")
    body = {"name": WS_NAME, "slug": WS_SLUG, "issue_prefix": PREFIX}
    return call("POST", f"{API}/api/workspaces", body, token=jwt)


def main():
    wait_for(f"{API}/readyz")
    token = saved_token()
    if token and works(token):
        log("the agents' Multica token still works")
        delivered_code()  # a leftover handed-over code, if any
    else:
        if token:
            log("saved token no longer works; minting a new one")
        jwt = sign_in()
        log(f"signed in as {EMAIL}")
        ws = workspace(jwt)
        token = mint(jwt, "northworld-rookery")
        write_file(OUT, f"MULTICA_TOKEN='{token}'\n")
        log(f"issued the agents' Multica token (workspace {ws.get('slug', WS_SLUG)})")
    browser_token(token)
    try:
        configure(token)
    except (OSError, HTTPStatusError) as e:
        # Not worth stopping the Rookery for: the next start tries again.
        log(f"couldn't set the workspace's prefix and repositories: {e}")
    return 0


if __name__ == "__main__":
    try:
        sys.exit(main())
    except Exception as e:  # noqa: BLE001
        log(f"failed: {e}")
        sys.exit(1)
