# SPDX-License-Identifier: AGPL-3.0-only
"""Multica: AgentHost's sign-in, each agent's runtime account, its Multica agent, and the tasks its daemon has
claimed."""
import re
import time
import urllib.parse
from functools import partial

from docker.errors import NotFound

from agenthost.client import gone_is_fine, json_call
from agenthost.config import (
    HARNESSES, MULTICA_API_CONTAINER, MULTICA_API_URL, MULTICA_CODE_WAIT, MULTICA_PAT_DAYS,
    MULTICA_SERVER_URL, MULTICA_TOKEN, MULTICA_WORKSPACE, PREFIX,
)
from agenthost.fleet import dk, my_stack
from agenthost.state import audit, state


# --- Multica ------------------------------------------------------------------
def multica(method: str, path: str, body=None, *, token: str | None = None, workspace: bool = False,
            headers: dict | None = None):
    """One call to Multica's API as `token`'s user (signed out without one), and in MULTICA_WORKSPACE with
    `workspace`. Errors become ApiError("multica: ..."). `headers`, if given, gets the answer's headers."""
    return json_call("multica", MULTICA_API_URL, path, method, body, answer=headers, headers={
        "Accept": "application/json", **({"Authorization": f"Bearer {token}"} if token else {}),
        **({"X-Workspace-Slug": MULTICA_WORKSPACE} if workspace else {})})


def multica_workspace() -> str:
    """MULTICA_WORKSPACE's id: its slug (or id) among the workspaces of AgentHost's token's user."""
    found = multica("GET", "/api/workspaces", token=MULTICA_TOKEN)
    for ws in ((found.get("workspaces") if isinstance(found, dict) else found) or []):
        if MULTICA_WORKSPACE in (ws.get("slug"), ws.get("id")):
            return ws["id"]
    raise ValueError(f"multica: {MULTICA_WORKSPACE!r} is not among the workspaces of AgentHost's token's user")


def multica_code_container():
    """The container Multica's API runs in, whose logs hold the sign-in codes. Explicit
    name first, else the `multica-api` service of the compose project this AgentHost
    runs in — the same place `just show` greps them from."""
    if MULTICA_API_CONTAINER:
        try:
            return dk.containers.get(MULTICA_API_CONTAINER)
        except NotFound:
            raise ValueError(f"multica: MULTICA_API_CONTAINER: no container {MULTICA_API_CONTAINER!r}") from None
    if stack := my_stack():
        for c in dk.containers.list(filters={"label": f"com.docker.compose.project={stack}"}):
            if c.labels.get("com.docker.compose.service") == "multica-api" and c.status == "running":
                return c
    raise ValueError("multica: cannot find the container Multica's API runs in (its logs hold the sign-in "
                     "codes): set MULTICA_API_CONTAINER in AgentHost's .env")


def multica_signin_code(email: str) -> str:
    """Ask Multica for a sign-in code for `email` and read it from the API container's
    logs, where a Multica with no email configured prints it (`[DEV] Verification code
    for <email>: <code>`, the line `just show` greps). Only codes asked for now count:
    Multica invalidates the previous ones, and the line must name this email."""
    multica("POST", "/auth/send-code", {"email": email})
    container, since = multica_code_container(), time.time()
    deadline = since + MULTICA_CODE_WAIT
    while time.time() < deadline:
        logs = container.logs(since=int(since) - 1, tail=200).decode(errors="replace")
        if codes := re.findall(rf"Verification code for {re.escape(email)}: (\d{{6}})", logs):
            return codes[-1]
        time.sleep(2)
    raise ValueError(f"multica: no sign-in code for {email} in the API container's logs after "
                     f"{MULTICA_CODE_WAIT:g} s (Multica allows one code per email per minute)")


def multica_signin(email: str) -> str:
    """Sign in as `email` — creating the account on its first sign-in, the only way
    Multica makes users — and return the session token."""
    return multica("POST", "/auth/verify-code",
                   {"email": email, "code": multica_signin_code(email)})["token"]


def multica_account(n: str) -> dict:
    """Agent `n`'s own Multica account, and the token its container's daemon registers
    with: `runtime-<n>`, a plain member of MULTICA_WORKSPACE, holding one
    workspace-bound, expiring token (Multica refuses to mint tokens for a
    workspace-scoped one). The account is kept when the agent is deleted, like its
    Forgejo user; an agent of the same name later signs in to it again."""
    email = f"runtime-{n}@noreply.{urllib.parse.urlsplit(MULTICA_SERVER_URL).hostname}"
    ws = multica_workspace()
    invitation = None
    try:
        invitation = multica("POST", f"/api/workspaces/{ws}/members", {"email": email, "role": "member"},
                             token=MULTICA_TOKEN)["id"]
    except ValueError as e:
        if "409" not in str(e):  # already a member, or an earlier attempt's invitation is still open
            raise
        invitation = next((i["id"] for i in multica("GET", f"/api/workspaces/{ws}/invitations",
                                                    token=MULTICA_TOKEN) or []
                            if i.get("invitee_email") == email and i.get("status") == "pending"), None)
    jwt = multica_signin(email)
    if invitation:
        multica("POST", f"/api/invitations/{invitation}/accept", token=jwt)
    pat = multica("POST", "/api/tokens",
                  {"name": f"{PREFIX}-{n}", "workspace_id": ws, "expires_in_days": MULTICA_PAT_DAYS}, token=jwt)
    audit("multica-account", n)
    return {"email": email, "token": pat["token"], "token_id": pat["id"]}


def multica_revoke(n: str, a: dict):
    """Revoke the agent's Multica token on delete. Only its own account can, so sign in
    as it first. Raises when it can't (the agent is then kept)."""
    m = a["multica"]
    with gone_is_fine():
        multica("DELETE", f"/api/tokens/{urllib.parse.quote(m['token_id'])}", token=multica_signin(m["email"]))


class NotYet(Exception):
    """The container's runtime is not in Multica yet."""


def multica_configured() -> bool:
    return bool(MULTICA_SERVER_URL and MULTICA_WORKSPACE and MULTICA_TOKEN and MULTICA_API_URL)


def listed(found, key: str) -> list:
    return (found.get(key) or []) if isinstance(found, dict) else (found or [])


def daemon_runtimes(n: str, call) -> list[dict]:
    """The runtimes agent `n`'s container's daemon registered, read with `call` as its runtime account: owner=me,
    only the runtimes that account owns, and of those the ones with its daemon's ID (entrypoint.sh's)."""
    return [r for r in listed(call("GET", "/api/runtimes?owner=me"), "runtimes")
            if r.get("daemon_id") == f"agenthost-{n}"]


def multica_name(n: str) -> str:
    return n[:1].upper() + n[1:]


def multica_agent(n: str) -> str:
    """Step 3, one look: find the agent's Multica agent, or create it on its container's runtime, with the
    agent's harness and model. Raises NotYet while that runtime hasn't registered, ValueError when
    Multica refuses. One that exists already is kept as it is (you may have changed it in Multica), as
    long as it runs on one of its container's runtimes.

    Every call is made as the agent's own runtime account, with the token its container's daemon
    registered with: that account owns the runtimes, which stay private, so only it may put an agent on
    them (Multica refuses MULTICA_TOKEN's user, 403). There is no fallback to MULTICA_TOKEN. The agent
    it creates is owned by the runtime account and public to the workspace, so the operator sees it and
    can assign it issues, and Multica runs them as that agent on that runtime. Then it shares those
    runtimes with the operator (share_runtimes)."""
    account = f"runtime-{n}"
    token = (state[n].get("multica") or {}).get("token")
    if not token:
        raise ValueError(f"AgentHost has no token of {account}, the Multica account its Multica agent is "
                         "created with: Repair makes one")
    spec = state[n]["spec"]
    provider, model = HARNESSES[spec["harness"]]["provider"], spec["model"]

    def call(method, path, body=None):
        try:
            return multica(method, path, body, token=token, workspace=True)
        except ValueError as e:
            if str(e).startswith("multica: 401"):
                raise ValueError(f"Multica rejected {account}'s token ({e}): its container's daemon can't use "
                                 "it either. Delete the agent and add it again for a new one") from None
            raise

    daemon, mine = f"agenthost-{n}", daemon_runtimes(n, call)  # entrypoint.sh starts the daemon with this ID
    for x in listed(call("GET", "/api/agents"), "agents"):
        if (x.get("name") or "").lower() == n:
            if x.get("archived_at"):
                raise ValueError(f"the Multica agent {x['name']} is archived: restore it in Multica, then Repair")
            if not mine:
                raise NotYet(f"{x['name']} is in Multica: waiting for its container to register its runtimes, "
                             "to check it runs on one of them")
            if x.get("runtime_id") not in {r.get("id") for r in mine}:
                raise ValueError(f"the Multica agent {x['name']} is on runtime {x.get('runtime_id')}, not on one "
                                 f"its container ({daemon}) registered: move it to one of those in Multica, or "
                                 "archive it, then Repair")
            other = x.get("model") not in (None, model)
            share_runtimes(n, call, mine)
            return f"{x['name']} in Multica" + (f" (kept, with its own model {x['model']})" if other else "")
    rt = next((r for r in mine if r.get("provider") == provider), None)
    if rt is None:
        raise NotYet(f"waiting for its container to register its {provider} runtime in Multica")
    try:
        # public_to with no targets is public to the workspace (Multica's default for that mode).
        call("POST", "/api/agents", {"name": multica_name(n), "runtime_id": rt["id"], "model": model,
                                     "permission_mode": "public_to"})
    except ValueError as e:
        if str(e).startswith("multica: 409"):  # a private agent of someone else's has the name
            raise ValueError(f"Multica already has an agent named {multica_name(n)} that {account} can't see "
                             f"({e}): archive or rename it in Multica, then Repair") from None
        raise
    audit("multica-agent", n)
    share_runtimes(n, call, mine)
    return f"{multica_name(n)} in Multica (created: {provider}, {model})"


def share_runtimes(n: str, call, mine: list):
    """Step 3, last: share the runtimes its container registered with the operator, MULTICA_TOKEN's user.

    Multica's agent page lists a runtime's models, and lets you change the agent's runtime, only for a
    user who may use that runtime. These are private to runtime-<n>, so without this the operator
    sees "No models available" in the model picker of every agent AgentHost made. They stay private:
    shared with that one user, never public, which would let every member, the other agents' runtime
    accounts included, use them. Only the runtime's owner may share it, so this is done as runtime-<n>,
    with `call`; MULTICA_TOKEN is used only to ask Multica who the operator is. Anyone it is already
    shared with is kept."""
    operator = multica("GET", "/api/me", token=MULTICA_TOKEN)["id"]
    for rt in mine:
        shared = rt.get("shared_with") or []
        if rt.get("visibility") == "public" or operator in shared:
            continue
        try:
            call("PATCH", f"/api/runtimes/{urllib.parse.quote(rt['id'])}", {"shared_with": [*shared, operator]})
        except ValueError as e:
            raise ValueError(f"could not share its {rt.get('provider')} runtime with you, so Multica shows you "
                             f"no models for it ({e}): Repair tries again") from None
        audit("multica-share", n)


CLAIMED = ("dispatched", "running", "waiting_local_directory")  # a task its daemon holds and hasn't finished


def claimed_tasks(n: str) -> list[str]:
    """The tasks the agent's container's daemon holds now (claimed and not finished), from Multica: every
    task on a runtime that daemon registered, read as the agent's own runtime account, from Multica's
    workspace snapshot of active tasks (read from its primary database, so it is current). Without
    Multica the container runs no daemon and has no tasks. Raises ValueError when Multica can't say."""
    if not multica_configured():
        return []
    token = (state[n].get("multica") or {}).get("token")
    if not token:
        raise ValueError(f"multica: AgentHost has no token of runtime-{n}, so it can't see the agent's tasks")
    call = partial(multica, token=token, workspace=True)
    mine = {r.get("id") for r in daemon_runtimes(n, call)}
    tasks = listed(call("GET", "/api/agent-task-snapshot"), "tasks")
    return [t.get("issue_identifier") or t.get("id") or "a task" for t in tasks
            if t.get("runtime_id") in mine and t.get("status") in CLAIMED]
