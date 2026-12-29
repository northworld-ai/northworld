#!/usr/bin/env python3
# SPDX-License-Identifier: AGPL-3.0-only
"""Multica first-run setup: sign in as the Northworld admin, create the
workspace, and mint the token every agent's daemon registers with, plus
a second one for your browser that only your front door reads (it signs
you in to Multica; see doors/front-door.Caddyfile).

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


def workspace(jwt):
    found = call("GET", f"{API}/api/workspaces", token=jwt)
    if isinstance(found, dict):
        found = found.get("workspaces") or []
    for ws in found:
        if ws.get("slug") == WS_SLUG:
            return ws
    log(f"creating workspace {WS_NAME} ({WS_SLUG})")
    return call("POST", f"{API}/api/workspaces", {"name": WS_NAME, "slug": WS_SLUG}, token=jwt)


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
    return 0


if __name__ == "__main__":
    try:
        sys.exit(main())
    except Exception as e:  # noqa: BLE001
        log(f"failed: {e}")
        sys.exit(1)
