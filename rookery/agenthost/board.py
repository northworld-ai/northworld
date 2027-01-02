# SPDX-License-Identifier: AGPL-3.0-only
"""The board, Multica: AgentHost's sign-in, each agent's runtime account, its Multica agent (setup step 3), the tasks
its daemon has claimed, and the snapshot's multica/ source."""
import re
import time
import urllib.parse
from functools import partial
from pathlib import Path

from docker.errors import NotFound

from agenthost.client import gone_is_fine, json_call
from agenthost.config import (
    DREAM_MULTICA_ISSUES, DREAM_MULTICA_MAX_MB, DREAM_MULTICA_SCAN, HARNESSES, MULTICA_API_CONTAINER,
    MULTICA_API_URL, MULTICA_CODE_WAIT, MULTICA_PAT_DAYS, MULTICA_POLL, MULTICA_RUNTIME_WAIT, MULTICA_SERVER_URL,
    MULTICA_TOKEN, MULTICA_WORKSPACE, PREFIX,
)
from agenthost.dreams import utc
from agenthost.dreams.snapshot import Source, SourceFiles, file_part, plural, size_text, when
from agenthost.fleet import dk, my_stack
from agenthost.forge import NOTE_BEGIN, NOTE_END, agent_note
from agenthost.state import audit, save, state


# --- The board's part in an agent's life (what every role offers: docs/architecture.md) -----------
CREDENTIAL = ("multica", "Multica token")  # where the agent's record keeps it, and what it is called


def enroll(n: str, a: dict):
    """Its part of setup step 1: the agent's own runtime account, and the token its daemon registers with."""
    if not (a.get("multica") or {}).get("token"):
        a["multica"] = multica_account(n)
        save()  # Multica shows the token once, like wuji


def agent_env(n: str, a: dict) -> dict:
    """The agent's own runtime account's token, with Multica's address (without it the multica CLI would log in to
    its built-in default server). AgentHost's own MULTICA_TOKEN never enters a container."""
    mc = a.get("multica")
    return {"MULTICA_SERVER_URL": MULTICA_SERVER_URL, "MULTICA_TOKEN": mc["token"]} if mc else {}


def summary(a: dict) -> str:
    """Its words in step 1's detail."""
    return ", Multica token" if a.get("multica") else ""


def retire(n: str, a: dict):
    multica_revoke(n, a)


def archive(n: str):
    """On delete: the agent's runtime account is kept as it is, for its history; there is nothing to archive."""


def workspace() -> str:
    return MULTICA_WORKSPACE


def patience() -> tuple[float, float]:
    """Setup step 3 (AGENT, below): how often it looks for the container's runtime, and for how long at most."""
    return MULTICA_POLL, MULTICA_RUNTIME_WAIT


LOOKING = "looking for it in Multica"  # step 3's detail as it starts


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
    forge user; an agent of the same name later signs in to it again."""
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


def listed(found, key: str) -> list:
    return (found.get(key) or []) if isinstance(found, dict) else (found or [])


def daemon_runtimes(n: str, call) -> list[dict]:
    """The runtimes agent `n`'s container's daemon registered, read with `call` as its runtime account: owner=me,
    only the runtimes that account owns, and of those the ones with its daemon's ID (entrypoint.sh's)."""
    return [r for r in listed(call("GET", "/api/runtimes?owner=me"), "runtimes")
            if r.get("daemon_id") == f"agenthost-{n}"]


def agent_name(n: str) -> str:
    """The agent's Multica agent's name: its own, capitalised."""
    return n[:1].upper() + n[1:]

def with_note(text: str | None, note: str) -> str:
    """An agent's instructions with NOTE (the forge's part, between NOTE_BEGIN and NOTE_END) in them, once, as it
    is now: in place of the one they have, else after what is there. The rest is yours, and kept."""
    text = text or ""
    i = text.find(NOTE_BEGIN)
    j = text.find(NOTE_END, i + 1) if i != -1 else -1
    if j != -1:
        return text[:i] + note + text[j + len(NOTE_END):]
    return text.rstrip() + "\n\n" + note if text.strip() else note


def multica_agent(n: str) -> str:
    """Step 3, one look: find the agent's Multica agent, or create it on its container's runtime, with the
    agent's harness and model. Raises NotYet while that runtime hasn't registered, ValueError when
    Multica refuses. One that exists already is kept as it is (you may have changed it in Multica), as
    long as it runs on one of its container's runtimes, but for the Git note in its instructions
    (agent_note(), the forge's part), which is put back where it is missing or out of date.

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
            note, told = "", agent_note()
            if told and with_note(x.get("instructions"), told) != (x.get("instructions") or ""):
                try:
                    call("PUT", f"/api/agents/{urllib.parse.quote(x['id'])}",
                         {"instructions": with_note(x.get("instructions"), told)})
                    note = ": its instructions now say how to open a pull request in Forgejo"
                except ValueError as e:  # one someone else made: only they (or an admin) may change it
                    if not str(e).startswith("multica: 403"):
                        raise
                    note = (": its instructions don't say how to open a pull request in Forgejo, and only its "
                            "owner can add that (the Rookery's part is in docs/using.md)")
            share_runtimes(n, call, mine)
            return (f"{x['name']} in Multica" + (f" (kept, with its own model {x['model']})" if other else "")
                    + note)
    rt = next((r for r in mine if r.get("provider") == provider), None)
    if rt is None:
        raise NotYet(f"waiting for its container to register its {provider} runtime in Multica")
    try:
        # public_to with no targets is public to the workspace (Multica's default for that mode).
        call("POST", "/api/agents", {"name": agent_name(n), "runtime_id": rt["id"], "model": model,
                                     "permission_mode": "public_to",
                                     **({"instructions": agent_note()} if agent_note() else {})})
    except ValueError as e:
        if str(e).startswith("multica: 409"):  # a private agent of someone else's has the name
            raise ValueError(f"Multica already has an agent named {agent_name(n)} that {account} can't see "
                             f"({e}): archive or rename it in Multica, then Repair") from None
        raise
    audit("multica-agent", n)
    share_runtimes(n, call, mine)
    return f"{agent_name(n)} in Multica (created: {provider}, {model})"


# Setup step 3: (its name, one look, looked up when called), waiting for the container's runtime.
AGENT = ("multica_agent", lambda n: multica_agent(n))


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
    workspace snapshot of active tasks (read from its primary database, so it is current). Raises ValueError
    when Multica can't say."""
    token = (state[n].get("multica") or {}).get("token")
    if not token:
        raise ValueError(f"multica: AgentHost has no token of runtime-{n}, so it can't see the agent's tasks")
    call = partial(multica, token=token, workspace=True)
    mine = {r.get("id") for r in daemon_runtimes(n, call)}
    tasks = listed(call("GET", "/api/agent-task-snapshot"), "tasks")
    return [t.get("issue_identifier") or t.get("id") or "a task" for t in tasks
            if t.get("runtime_id") in mine and t.get("status") in CLAIMED]


# --- The snapshot's multica/ source ------------------------------------------------
def snapshot_multica(n: str, d: dict, root: Path) -> dict:
    """multica/: the issues the agent took part in during the window, one file each with its comments
    (multica/<identifier>.json), and multica/index.json saying which and why. Taking part is: the issue is
    assigned to the agent's Multica agent, or that agent commented on it in the window (both looked for
    among the DREAM_MULTICA_SCAN issues most recently active in the window), or the agent's calls in the
    window name it (their `multica.issue` tag, from snapshot_mlflow). All read as its runtime-<name>
    account, with the token its daemon has: it sees what the agent sees."""
    token = (state[n].get("multica") or {}).get("token")
    if not token:
        raise ValueError(f"multica: AgentHost has no token of runtime-{n}, the agent's own Multica account")

    def get(path: str, headers: dict | None = None):
        return multica("GET", path, token=token, workspace=True, headers=headers)

    frm, to, q = d["from"], d["to"], urllib.parse.quote
    agents = listed(get("/api/agents"), "agents")
    names = {x["id"]: x.get("name") for x in agents if x.get("id")}
    me = next((x["id"] for x in agents if (x.get("name") or "").lower() == n and x.get("id")), None)

    def mine(c: dict) -> bool:
        return c.get("author_type") == "agent" and c.get("author_id") == me and bool(
            (t := when(c.get("created_at"))) and frm < t <= to)

    why: dict[str, set] = {}  # an issue's id, or its identifier from a tag -> why it is in
    scanned, scan_full, offset = 0, False, 0
    while me and not scan_full:  # newest activity first, until activity before the window
        page = listed(get(f"/api/issues?sort=last_activity&direction=desc&limit=100&offset={offset}"), "issues")
        for i in page:
            at = when(i.get("last_activity_at") or i.get("updated_at"))
            if not i.get("id") or not at or at <= frm:
                page = []
                break
            scanned += 1
            if i.get("assignee_type") == "agent" and i.get("assignee_id") == me:
                why.setdefault(i["id"], set()).add("assigned")
            elif any(mine(c) for c in listed(get(f"/api/issues/{q(i['id'])}/comments?since={q(utc(frm))}"
                                                 "&summary=true"), "comments")):  # summary: bodies clipped
                why.setdefault(i["id"], set()).add("commented")
            if scanned >= DREAM_MULTICA_SCAN:
                scan_full = True
                break
        if len(page) < 100:
            break
        offset += 100
    for tag in sorted(d.get("trace_issues") or ()):
        why.setdefault(tag, set()).add("in its calls")

    out, index, issues = SourceFiles(n, root, "multica", DREAM_MULTICA_MAX_MB * 2**20), [], {}
    keys = sorted(why, key=lambda k: (k not in d.get("trace_issues", ()), k))  # those its calls name first
    for key in keys[:DREAM_MULTICA_ISSUES]:
        try:
            issue = get(f"/api/issues/{q(key)}")
            issues.setdefault(issue["id"], [issue, set()])[1].update(why[key])  # by its id, and by a tag
        except (ValueError, KeyError, TypeError) as e:
            index.append({"issue": key, "why": sorted(why[key]), "error": str(e)[:300]})
    for issue, reasons in issues.values():
        ident = issue.get("identifier") or issue["id"]
        headers: dict = {}
        try:
            comments = listed(get(f"/api/issues/{q(issue['id'])}/comments?limit=500", headers), "comments")
        except ValueError as e:
            index.append({"issue": ident, "why": sorted(reasons), "error": str(e)[:300]})
            continue
        reasons |= {"commented"} if any(mine(c) for c in comments) else set()
        doc = {
            "identifier": ident, "title": issue.get("title"), "status": issue.get("status"),
            "priority": issue.get("priority"), "why": sorted(reasons),
            "assignee": {"type": issue.get("assignee_type"), "id": issue.get("assignee_id"),
                         "name": names.get(issue.get("assignee_id"))} if issue.get("assignee_id") else None,
            "creator": {"type": issue.get("creator_type"), "id": issue.get("creator_id"),
                        "name": names.get(issue.get("creator_id"))},
            "parent_issue_id": issue.get("parent_issue_id"), "created_at": issue.get("created_at"),
            "updated_at": issue.get("updated_at"), "last_activity_at": issue.get("last_activity_at"),
            "description": issue.get("description"),
            "comments": [{"id": c.get("id"), "parent_id": c.get("parent_id"), "type": c.get("type"),
                          "author": {"type": c.get("author_type"), "id": c.get("author_id"),
                                     "name": names.get(c.get("author_id"))},
                          "by_this_agent": c.get("author_type") == "agent" and c.get("author_id") == me,
                          "created_at": c.get("created_at"), "content": c.get("content")} for c in comments],
            "comments_truncated": headers.get("x-comments-truncated", "").lower() == "true"}
        entry = {"issue": ident, "title": issue.get("title"), "status": issue.get("status"),
                 "why": doc["why"], "comments": len(comments), "file": f"{file_part(ident)}.json"}
        if not out.write(entry["file"], doc):
            entry["file"] = None  # past the cap
        index.append(entry)
    out.write("index.json", {"agent": n, "multica_agent": me, "from": utc(frm), "to": utc(to),
                             "looked_through": scanned, "looked_through_all": not scan_full,
                             "more_than": DREAM_MULTICA_ISSUES if len(keys) > DREAM_MULTICA_ISSUES else None,
                             "issues": index}, index=True)
    found = [x for x in index if "error" not in x]
    return out.result("multica/index.json", issues=len(found), kept=sum(1 for x in found if x["file"]),
                      comments=sum(x["comments"] for x in found if x["file"]),
                      unreadable=len(index) - len(found), scanned=scanned, scan_full=scan_full,
                      assigned=sum(1 for x in found if "assigned" in x["why"]),
                      commented=sum(1 for x in found if "commented" in x["why"]),
                      no_agent=None if me else agent_name(n), most=len(keys) > DREAM_MULTICA_ISSUES)


def multica_text(s: dict) -> str:
    text = (f"{plural(s['issues'], 'issue')} it took part in ({s['assigned']} assigned, {s['commented']} "
            f"commented on, the rest named by its calls), {plural(s['comments'], 'comment')}, "
            f"{size_text(s['bytes'])}")
    if s["truncated"]:
        text += (f"; truncated: {s['kept']} of the {s['issues']} issues kept "
                 f"(AGENTHOST_DREAM_MULTICA_MAX_MB is {DREAM_MULTICA_MAX_MB})")
    if s["scan_full"]:
        text += f"; only the {s['scanned']} issues most recently active were looked through"
    if s["most"]:
        text += f"; only the first {DREAM_MULTICA_ISSUES} issues were taken"
    if s["no_agent"]:
        text += f"; there is no Multica agent {s['no_agent']}, so only the issues its calls name are in"
    if s["unreadable"]:
        text += f"; {s['unreadable']} could not be read (see the index)"
    return text


# After the model calls, which name the issues they were about.
SOURCES = (Source("multica", snapshot_multica, False, multica_text,
                  lambda s: [f"issues: {s['issues']}"] if "issues" in s else [], lambda: f"{DREAM_MULTICA_MAX_MB} MB"),)
