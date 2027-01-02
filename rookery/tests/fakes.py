# SPDX-License-Identifier: AGPL-3.0-only
"""What the Rookery's tests share: one fake per service it talks to, the container side stubbed, and the
helpers the tests use to drive it. conftest.py builds the fixtures from these.

  * Fake, the base of every HTTP fake: it records each call and replies with what `answer()` says.
    FakeForgejo, FakeMultica and FakeMLflow are its subclasses; serve() runs one on a free port.
  * Wuji is not a fake: it is wuji itself (its gateway and its token admin API) running in this process.
  * FakeDocker stands in for the agents' containers, FakeDreamerDocker for Docker during a Dreamer's run.
  * ah is AgentHost's modules as one (AgentHost below): what a test reads or replaces there, it reads or replaces
    in every module that holds it.

No Docker daemon: agenthost.app (agenthost.fleet) connects to Docker as it is imported, so without one it is imported
with a stand-in client, and nothing here talks to Docker. (test_app.py needs a real daemon.)
"""
import base64
import hashlib
import io
import json
import os
import re
import shutil
import socket
import subprocess
import sys
import tarfile
import textwrap
import threading
import time
from datetime import datetime, timezone
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from unittest import mock
from urllib.parse import parse_qs, urlsplit

import docker
import httpx
import pytest
import requests
import uvicorn
from starlette.responses import JSONResponse

try:  # the repository's uv environment has wuji (just test)
    import wuji  # noqa: F401
except ImportError:  # a Rookery-only one (rookery/requirements.txt) has what it needs: its source is next door
    sys.path.insert(0, str(Path(__file__).resolve().parents[2] / "wuji" / "src"))
from wuji import tokens as wuji_tokens  # noqa: E402
from wuji.admin import create_admin_app as wuji_admin_app  # noqa: E402
from wuji.proxy import create_app as wuji_app  # noqa: E402

# Forced, not defaults: a shell that exports AGENTHOST_PREFIX=agenthost (say) must not make the tests act on the
# real agents' containers and image (test_app.py removes the image), nor use their token or quotas, nor reach the
# real services. Every service setting is required, so each has a stand-in here; the fixtures point them at the fakes.
# The provider table is required too: the tests use the one Northworld ships, as the Rookery always gets it.
os.environ.update(AGENTHOST_PROVIDERS_FILE=str(Path(__file__).resolve().parents[2] / "providers" / "providers.toml"),
                  AGENTHOST_TOKEN="t" * 32, AGENTHOST_PREFIX="ahtest", AGENTHOST_MAX_AGENTS="3",
                  AGENTHOST_MAX_CPUS="1", AGENTHOST_MAX_MEMORY_MB="512",
                  AGENTHOST_TOTAL_CPUS="1.2", AGENTHOST_TOTAL_MEMORY_MB="1024",
                  FORGEJO_URL="http://forgejo.invalid", FORGEJO_ADMIN_TOKEN="fj-admin-token",
                  FORGEJO_TEAM="northworld/agents", FORGEJO_TEAM_TOKEN="fj-team-token", FORGEJO_DREAMS_ORG="dreams",
                  FORGEJO_DREAMS_TOKEN="fj-dreams-token", MULTICA_SERVER_URL="http://multica.example",
                  MULTICA_API_URL="http://multica.invalid", MULTICA_TOKEN="mul-token", MULTICA_WORKSPACE="northworld",
                  WUJI_URL="http://wuji", WUJI_ADMIN_URL="http://wuji", WUJI_ADMIN_TOKEN="wuji-admin")
from fastapi.testclient import TestClient  # noqa: E402,F401 (the tests take it from here)

try:
    from agenthost import app  # noqa: F401 (and with it every module of agenthost)
except docker.errors.DockerException:  # no Docker daemon here: nothing below talks to it
    with mock.patch.object(docker, "from_env", lambda: mock.MagicMock()):
        from agenthost import app  # noqa: F401


OUTSIDE = ("agenthost.web", "agenthost.harnesses")  # not split from app.py: only what they import is AgentHost's
# What every role offers, under the same names in each role's module (docs/architecture.md): never one thing, so never
# ah's. A test reaches them through the role's module (agenthost.forge.enroll, say), or by the role's own names.
PER_ROLE = {"CREDENTIAL", "SOURCES", "enroll", "agent_env", "summary", "retire", "archive"}


class AgentHost:
    """`ah`: AgentHost's modules as one, the way the tests use it. AgentHost is a package of modules (config, state,
    fleet, ..., app), and a module uses another's names by importing them, so each has its own reference to, say,
    FORGEJO_URL or run(). A test that replaces one (monkeypatch.setattr(ah, "run", fake)) means it everywhere, so
    setting a name here sets it in every agenthost module that holds it, and getting one reads it there.
    Undoing (monkeypatch's undo) sets the old value back everywhere the same way."""
    __slots__ = ()  # no instance __dict__: every name is the modules', and monkeypatch's undo sets it back there

    @staticmethod
    def modules() -> list:
        return [m for k, m in sorted(sys.modules.items()) if k == "agenthost" or k.startswith("agenthost.")]

    def _holders(self, name: str) -> list:
        """The modules that hold `name` (a value, not a module), and that value: one value, wherever it is. The UI
        (web.py) and the harness table's reader (harnesses.py) count only where they hold that same value: their
        own helpers (web.py's dreamer_token, harnesses.py's load) aren't the service's. Two different values
        anywhere else would be two things of one name; that fails."""
        if name.startswith("__"):
            raise AttributeError(name)
        if name in PER_ROLE:
            raise AttributeError(f"{name!r}: each role has its own (PER_ROLE); use the role's module")
        held = [(m, vars(m)[name]) for m in self.modules()
                if name in vars(m) and not isinstance(vars(m)[name], type(sys))]
        service = [(m, v) for m, v in held if m.__name__ not in OUTSIDE]
        if not service:
            raise AttributeError(f"no agenthost module has {name!r}")
        if len({id(v) for _, v in service}) > 1:
            raise AttributeError(f"{name!r} is a different thing in {', '.join(m.__name__ for m, _ in service)}")
        return [(m, v) for m, v in held if v is service[0][1]]

    def __getattr__(self, name):
        return self._holders(name)[0][1]

    def __setattr__(self, name, value):
        for m, _ in self._holders(name):
            setattr(m, name, value)


ah = AgentHost()
H = {"Authorization": "Bearer " + "t" * 32}


# --- The services, over HTTP --------------------------------------------------------------
class Fake(BaseHTTPRequestHandler):
    """Records every call in `calls` as (method, path with its query, headers, JSON body); subclasses
    answer them with `answer()`: (status, body[, headers]), a body being JSON, bytes or None. Each keeps
    its state in class attributes, which its reset() sets back to a new service's."""
    calls: list = []

    def _reply(self, code, body=None, headers=None):
        self.send_response(code)
        for k, v in (headers or {}).items():
            self.send_header(k, v)
        self.end_headers()
        self.wfile.write(body if isinstance(body, bytes) else json.dumps(body).encode() if body is not None else b"")

    def _body(self):
        n = int(self.headers.get("Content-Length") or 0)
        return json.loads(self.rfile.read(n)) if n else None

    def _record(self, body=None):
        self.calls.append((self.command, self.path, dict(self.headers), body))

    def do_GET(self):
        self._record()
        self._reply(*self.answer())

    def do_POST(self):
        self._record(self._body())
        self._reply(*self.answer())

    do_PUT = do_PATCH = do_POST
    do_DELETE = do_POST  # FakeMultica answers token revocations

    def log_message(self, *a):
        pass


def serve(handler):
    """Serve `handler` (a Fake) on a free port, in a thread; .shutdown() it after."""
    srv = ThreadingHTTPServer(("127.0.0.1", 0), handler)
    threading.Thread(target=srv.serve_forever, daemon=True).start()
    return srv


class FakeForgejo(Fake):
    """Users (with their password and whether they may sign in), their tokens and SSH keys, and the
    org's teams with their members. A user's tokens answer only Basic auth with its current password,
    which a user that may not sign in has none of. Like Forgejo, a key's content can be on one account
    only (422), and `fail_keys` makes adding keys fail with that status."""
    users: dict = {}  # login -> {"full_name", "password", "prohibit_login"}
    tokens: dict = {}  # login -> {id: sha1}
    keys: dict = {}  # login -> [{"id", "key", "title"}]
    fail_keys = None
    minted = 0
    # The dreams organisation: private, so only its owner's token (DREAMS_TOKEN) sees it; anyone else's
    # token, the admin's included here, gets 404 as from Forgejo. name -> {"private", "archived", "files"}.
    DREAMS_TOKEN = "fj-dreams-token"
    repos: dict = {}
    fail_dreams = None  # an HTTP status every dreams call answers with

    @classmethod
    def reset(cls):
        cls.calls, cls.members, cls.fail_keys = [], set(), None
        cls.users, cls.tokens, cls.keys, cls.minted = {}, {}, {}, 0
        cls.repos, cls.fail_dreams = {}, None
        cls.pulls, cls.fail_pulls = [], None

    def dreams(self, method, parts, headers, body):
        if headers.get("Authorization") != f"token {self.DREAMS_TOKEN}":
            return (404, {"message": "not found"})
        if self.fail_dreams:
            return (self.fail_dreams, {"message": f"boom {self.DREAMS_TOKEN}"})
        if method == "POST" and parts == ["orgs", "dreams", "repos"]:
            if body["name"] in self.repos:
                return (409, {"message": "repository already exists"})
            self.repos[body["name"]] = {"private": body["private"], "archived": False, "files": {}, "commits": []}
            return (201, self.repo_view(body["name"]))
        if parts[:2] != ["repos", "dreams"] or len(parts) < 3 or parts[2] not in self.repos:
            return (404, {"message": "not found"})
        name, rest, repo = parts[2], parts[3:], self.repos[parts[2]]
        if not rest and method == "GET":
            return (200, self.repo_view(name))
        if not rest and method == "PATCH":
            repo.update({k: v for k, v in body.items() if k in ("private", "archived")})
            return (200, self.repo_view(name))
        if rest == ["contents"] and method == "POST":  # several files, one commit
            if repo["archived"]:
                return (423, {"message": "repo is archived"})
            if body.get("branch") != "main" or not repo["files"]:
                return (404, {"message": "branch does not exist"})
            if any(f["operation"] != "create" or f["path"] in repo["files"] for f in body["files"]):
                return (422, {"message": "file already exists"})
            for f in body["files"]:
                repo["files"][f["path"]] = base64.b64decode(f["content"])
            repo["commits"].append({"message": body["message"], "files": [f["path"] for f in body["files"]]})
            return (201, {"commit": {"message": body["message"]}})
        if rest[:1] == ["contents"]:
            path = "/".join(rest[1:])
            have = repo["files"].get(path)
            if method == "GET":
                return (200, {"content": base64.b64encode(have).decode(), "sha": _sha(have)}) if have is not None \
                    else (404, {"message": "not found"})
            if repo["archived"]:
                return (423, {"message": "repo is archived"})
            if (method == "POST") != (have is None) or (method == "PUT" and body.get("sha") != _sha(have)):
                return (422, {"message": "sha mismatch, or the file exists"})
            repo["files"][path] = base64.b64decode(body["content"])
            return (201, {})
        if rest == ["archive", "main.tar.gz"] and repo["files"]:
            out = io.BytesIO()
            with tarfile.open(fileobj=out, mode="w:gz") as t:
                t.addfile(_dir(name))
                for path, data in sorted(repo["files"].items()):
                    if path.endswith("@link"):  # a symlink in the repository
                        info = tarfile.TarInfo(f"{name}/{path.removesuffix('@link')}")
                        info.type, info.linkname = tarfile.SYMTYPE, data.decode()
                        t.addfile(info)
                        continue
                    for i in range(1, path.count("/") + 1):
                        if f"{name}/{'/'.join(path.split('/')[:i])}" not in t.getnames():
                            t.addfile(_dir(f"{name}/{'/'.join(path.split('/')[:i])}"))
                    info = tarfile.TarInfo(f"{name}/{path}")
                    info.size, info.mode = len(data), 0o664
                    t.addfile(info, io.BytesIO(data))
            return (200, out.getvalue())
        return (404, {"message": f"fake forgejo: {method} {'/'.join(parts)}"})

    # PRs, for the snapshot's forgejo source: {"repo": "owner/name", "number", "title", "author" (a login),
    # "updated" (as AgentHost writes times), "body", "commits", "reviews" (each with its "comments"),
    # "comments"}. Read with an agent's own token only (Forgejo's issue search needs a signed-in user).
    pulls: list = []
    fail_pulls = None  # an HTTP status every PR call answers with

    def token_user(self, headers) -> str | None:
        token = (headers.get("Authorization") or "").removeprefix("token ")
        return next((u for u, mine in self.tokens.items() if token in mine.values()), None)

    def pulls_api(self, method, parts, query, headers):
        if self.fail_pulls:
            return (self.fail_pulls, {"message": "boom"})
        if not (user := self.token_user(headers)):
            return (401, {"message": "token is required"})
        assert method == "GET", "the snapshot only reads"
        if parts == ["repos", "issues", "search"]:
            assert query["type"] == ["pulls"] and query["created"] == ["true"] and query["state"] == ["all"], query
            limit, page = int(query["limit"][0]), int(query.get("page", ["1"])[0])
            hits = [p for p in self.pulls if p["author"] == user and p["updated"] > query["since"][0]]
            return (200, [{"number": p["number"], "title": p["title"], "pull_request": {"merged": False},
                           "repository": {"full_name": p["repo"], "name": p["repo"].split("/")[1]}}
                          for p in hits[(page - 1) * limit:page * limit]])
        repo, rest = "/".join(parts[1:3]), parts[3:]
        kind = rest[0] if rest else None
        pr = next((p for p in self.pulls if p["repo"] == repo and rest[1:2] == [str(p["number"])]), None)
        if pr is None or kind not in ("pulls", "issues"):
            return (404, {"message": "not found"})
        if kind == "pulls" and rest[2:] == []:
            return (200, {"number": pr["number"], "title": pr["title"], "state": "open", "merged": False,
                          "user": {"login": pr["author"], "email": "x@example"}, "body": pr["body"],
                          "head": {"ref": "dream-5", "sha": "abc123", "repo": {"full_name": repo}},
                          "base": {"ref": "main"}, "created_at": pr["updated"], "updated_at": pr["updated"],
                          "html_url": f"http://forgejo/{repo}/pulls/{pr['number']}", "diff_url": "x"})
        page = int(query.get("page", ["1"])[0])
        if kind == "pulls" and rest[2:] == ["commits"]:
            return (200, [{"sha": f"c{i}", "author": {"login": pr["author"]}, "url": "http://forgejo/x",
                           "commit": {"message": m, "author": {"name": pr["author"], "date": pr["updated"]}}}
                          for i, m in enumerate(pr["commits"])] if page == 1 else [])
        if kind == "pulls" and rest[2:] == ["reviews"]:
            return (200, [{"id": r["id"], "user": {"login": r["user"]}, "state": r["state"], "body": r["body"],
                           "submitted_at": pr["updated"], "comments_count": len(r["comments"])}
                          for r in pr["reviews"]] if page == 1 else [])
        if kind == "pulls" and rest[2] == "reviews" and rest[4:] == ["comments"]:
            r = next(r for r in pr["reviews"] if str(r["id"]) == rest[3])
            return (200, [{"path": "app.py", "position": 3, "user": {"login": r["user"]}, "body": c,
                           "created_at": pr["updated"], "diff_hunk": "@@ -1 +1 @@"} for c in r["comments"]])
        if kind == "issues" and rest[2:] == ["comments"]:
            return (200, [{"user": {"login": u}, "body": c, "created_at": pr["updated"]} for u, c in pr["comments"]])
        return (404, {"message": f"fake forgejo: {'/'.join(parts)}"})

    def repo_view(self, name):
        r = self.repos[name]
        return {"name": name, "full_name": f"dreams/{name}", "private": r["private"], "archived": r["archived"],
                "default_branch": "main", "empty": not r["files"]}

    def as_user(self, user, headers):
        u = self.users[user]
        return not u["prohibit_login"] and headers.get("Authorization") == \
            "Basic " + base64.b64encode(f"{user}:{u['password']}".encode()).decode()

    def answer(self):
        method, path, headers, body = self.calls[-1]
        page = int(parse_qs(urlsplit(path).query).get("page", ["1"])[0])
        path = urlsplit(path).path.removeprefix("/api/v1")
        parts = path.strip("/").split("/")
        if parts[:2] in (["repos", "dreams"], ["orgs", "dreams"]):
            return self.dreams(method, parts, headers, body)
        if parts[0] == "repos":
            return self.pulls_api(method, parts, parse_qs(urlsplit(self.calls[-1][1]).query), headers)
        user = (parts[1] if parts[0] == "users" else
                parts[2] if parts[:2] == ["admin", "users"] and len(parts) > 2 else None)
        if user and user not in self.users:
            return (404, {"message": "not found"})
        if method == "GET" and len(parts) == 2 and parts[0] == "users":
            return (200, {"login": parts[1], **{k: v for k, v in self.users[parts[1]].items() if k != "password"}})
        if method == "POST" and path == "/admin/users":
            self.users[body["username"]] = {"full_name": body["full_name"], "password": body["password"],
                                            "prohibit_login": False}
            return (201, body)
        if method == "PATCH" and parts[:2] == ["admin", "users"] and len(parts) == 3:
            self.users[parts[2]].update({k: v for k, v in body.items() if k in ("password", "prohibit_login")})
            return (200, {})
        if parts[0] == "users" and parts[2:3] == ["tokens"]:
            if not self.as_user(parts[1], headers):
                return (401, {"message": "unauthorized"})
            mine = self.tokens.setdefault(parts[1], {})
            if method == "POST":
                type(self).minted += 1
                mine[self.minted] = f"fj-agent-token-{self.minted}"
                return (201, {"id": self.minted, "sha1": mine[self.minted]})
            if method == "GET":
                return (200, [{"id": i, "name": f"t{i}"} for i in mine] if page == 1 else [])
            if method == "DELETE":
                return (204, None) if mine.pop(int(parts[3]), None) else (404, {"message": "no token"})
        if method == "GET" and parts[0] == "users" and parts[2:] == ["keys"]:
            return (200, list(self.keys.get(parts[1], [])) if page == 1 else [])
        if method == "POST" and parts[:2] == ["admin", "users"] and parts[3:] == ["keys"]:
            if self.fail_keys:
                return (self.fail_keys, {"message": f"auth method not allowed {ah.FORGEJO_ADMIN_TOKEN}"})
            if any(k["key"] == body["key"] for ks in self.keys.values() for k in ks):
                return (422, {"message": "Key content has been used as non-deploy key"})
            key = {"id": 1 + max((k["id"] for ks in self.keys.values() for k in ks), default=0),
                   "key": body["key"], "title": body["title"]}
            self.keys.setdefault(parts[2], []).append(key)
            return (201, key)
        if method == "DELETE" and parts[:2] == ["admin", "users"] and parts[3:4] == ["keys"]:
            mine = self.keys.get(parts[2], [])
            if not any(str(k["id"]) == parts[4] for k in mine):
                return (404, {"message": "no key"})
            self.keys[parts[2]] = [k for k in mine if str(k["id"]) != parts[4]]
            return (204, None)
        if method == "GET" and path == "/orgs/northworld/teams":
            return (200, [{"id": 3, "name": "owners"}, {"id": 7, "name": "agents"}])
        if method == "PUT" and path.startswith("/teams/7/members/"):
            self.members.add(path.rsplit("/", 1)[1])
            return (204, None)
        return (404, {"message": f"fake forgejo: {method} {path}"})


def _sha(data: bytes) -> str:
    return hashlib.sha1(data).hexdigest()


def _dir(name):
    info = tarfile.TarInfo(name)
    info.type, info.mode = tarfile.DIRTYPE, 0o775
    return info


class FakeMultica(Fake):
    """One workspace: members and their invitations, sign-in codes, tokens, agents and
    runtimes. A runtime is there once its daemon "registered", and like Multica's it is
    private to its owner: the account whose token the daemon has, runtime-<name>. Each
    call is made as the user its token belongs to: MULTICA_TOKEN's is the workspace's
    owner (the human operator), a session or minted token is that account's, and any
    other token is refused (401)."""
    OPERATOR = "operator"
    members: set = set()
    pending: list = []
    pats: list = []
    revoked: set = set()
    requested: str = ""
    fail_mint = False
    shared: dict = {}  # runtime id -> the users it is shared with
    tasks = []  # the active tasks Multica's snapshot lists, or a function returning them
    # Issues and their comments, for the snapshot's multica source: an issue is a dict with at least "id",
    # "identifier", "title" and "last_activity_at"; comments[issue id] its comments, oldest first. The
    # runtime accounts can't see the issues in `hidden` (a private project's), as in Multica.
    issues: list = []
    comments: dict = {}
    hidden: set = set()

    @classmethod
    def reset(cls):
        cls.issues, cls.comments, cls.hidden = [], {}, set()
        cls.calls, cls.agents, cls.runtimes, cls.fail = [], [], [], False
        cls.members, cls.pending, cls.pats = set(), [], []
        cls.revoked, cls.requested, cls.fail_mint = set(), "", False
        cls.shared, cls.tasks = {}, []

    def issue_api(self, user, path, query):
        if user == self.OPERATOR:
            raise AssertionError("the snapshot reads Multica as the agent's runtime account, never as AgentHost")
        seen = [i for i in self.issues if i["id"] not in self.hidden]
        if path == "/api/issues":
            assert query["sort"] == ["last_activity"] and query["direction"] == ["desc"], query
            hits = sorted(seen, key=lambda i: i["last_activity_at"], reverse=True)
            offset, limit = int(query.get("offset", ["0"])[0]), min(int(query["limit"][0]), 100)
            return (200, {"issues": [{k: v for k, v in i.items() if k != "description"}
                                     for i in hits[offset:offset + limit]], "total": len(hits)})
        key, rest = path.split("/")[3], path.split("/")[4:]
        issue = next((i for i in seen if key in (i["id"], i["identifier"])), None)
        if issue is None:
            return (404, {"error": "issue not found"})
        if not rest:
            return (200, issue)
        if rest == ["comments"]:
            got = list(self.comments.get(issue["id"], []))
            if "since" in query:
                got = [c for c in got if c["created_at"] >= query["since"][0]]
            if query.get("summary") == ["true"]:
                got = [{**c, "content": c["content"][:100]} for c in got]
            limit = int(query.get("limit", ["200"])[0])
            return (200, got[-limit:], {"X-Comments-Truncated": "true"} if len(got) > limit else {})
        return (404, {"error": "fake multica"})

    @staticmethod
    def runtime_owner(daemon: str) -> str:
        return f"runtime-{daemon.removeprefix('agenthost-')}@noreply.multica.example"

    def caller(self, headers) -> str | None:
        token = (headers.get("Authorization") or "").removeprefix("Bearer ")
        if token == "mul-token":
            return self.OPERATOR
        if token.startswith("jwt-"):
            return token.removeprefix("jwt-")
        return next((p["user"] for p in self.pats if p["token"] == token and p["id"] not in self.revoked), None)

    def sees(self, user, agent) -> bool:
        """Multica's agent list: an owner/admin sees every agent, a member its own and public_to ones."""
        return user == self.OPERATOR or agent.get("owner_id") == user or agent.get("permission_mode") == "public_to"

    @classmethod
    def runtimes_view(cls):
        return [{"id": f"rt-{d}-{p}", "daemon_id": d, "provider": p, "owner_id": cls.runtime_owner(d),
                 "visibility": "private", "shared_with": list(cls.shared.get(f"rt-{d}-{p}", []))}
                for d, p in cls.runtimes]

    @staticmethod
    def may_use(user, rt) -> bool:
        """Multica's RuntimeAllowsUser for a private runtime: its owner, and whoever it is shared with."""
        return user == rt["owner_id"] or user in rt["shared_with"]

    def answer(self):
        method, raw, headers, body = self.calls[-1]
        path, query = urlsplit(raw).path, parse_qs(urlsplit(raw).query)
        if self.fail and path in ("/api/agents", "/api/runtimes"):
            return (500, {"error": f"boom {ah.MULTICA_TOKEN} {headers.get('Authorization')}"})
        if path.startswith("/auth/"):
            user = None
        elif not (user := self.caller(headers)):
            return (401, {"error": "invalid token"})
        if method == "GET" and path == "/api/me":
            return (200, {"id": user, "email": user})
        if method == "GET" and path == "/api/workspaces":
            return (200, {"workspaces": [{"id": "ws-1", "slug": "northworld", "name": "Northworld"}]})
        if method == "POST" and path == "/api/workspaces/ws-1/members":
            if body["email"] in self.members:
                return (409, {"error": "user is already a member"})
            self.pending.append({"id": f"inv-{len(self.pending) + 1}", "invitee_email": body["email"]})
            return (201, self.pending[-1])
        if method == "GET" and path == "/api/workspaces/ws-1/invitations":
            return (200, list(self.pending))
        if method == "POST" and path == "/auth/send-code":
            type(self).requested = body["email"]
            return (200, {"message": "Verification code sent"})
        if method == "POST" and path == "/auth/verify-code":
            assert body == {"email": self.requested, "code": "654321"}, body
            return (200, {"token": f"jwt-{body['email']}"})
        if method == "POST" and path.startswith("/api/invitations/") and path.endswith("/accept"):
            inv = next(i for i in self.pending if f"/api/invitations/{i['id']}/accept" == path)
            self.pending.remove(inv)
            self.members.add(inv["invitee_email"])
            return (200, {"user_id": "u-runtime", "role": "member"})
        if method == "POST" and path == "/api/tokens":
            if self.fail_mint:
                return (403, {"error": f"refused {ah.MULTICA_TOKEN}"})
            n = len(self.pats) + 1
            self.pats.append({**body, "id": f"pat-{n}", "token": f"mul_runtime_{n}", "user": user})
            return (201, {"id": f"pat-{n}", "token": f"mul_runtime_{n}"})
        if method == "DELETE" and path.startswith("/api/tokens/"):
            tid = path.rsplit("/", 1)[1]
            if tid in self.revoked:
                return (404, {"error": "not found"})
            self.revoked.add(tid)
            return (204, None)
        if method == "GET" and path == "/api/agents":
            return (200, {"agents": [a for a in self.agents if self.sees(user, a)]})
        if method == "GET" and path == "/api/agent-task-snapshot":
            if headers.get("X-Workspace-Slug") != "northworld":
                return (400, {"error": "workspace required"})
            tasks = type(self).tasks  # a function, or a list
            return (200, list(tasks() if callable(tasks) else tasks))
        if method == "GET" and (path == "/api/issues" or path.startswith("/api/issues/")):
            return self.issue_api(user, path, query)
        if method == "GET" and path == "/api/runtimes":
            mine = query.get("owner") == ["me"]
            return (200, {"runtimes": [r for r in self.runtimes_view() if r["owner_id"] == user
                                       or (user == self.OPERATOR and not mine)]})
        if method == "POST" and path == "/api/agents":
            rt = next((r for r in self.runtimes_view() if r["id"] == body["runtime_id"]), None)
            if rt is None:
                return (400, {"error": "invalid runtime_id"})
            if not self.may_use(user, rt):  # private: only its owner, and whom it shares it with
                return (403, {"error": "this runtime is private; ask its owner to grant you access before "
                                       "creating agents"})
            if any(a["name"] == body["name"] and not a.get("archived_at") for a in self.agents):
                return (409, {"error": f"an agent named {body['name']!r} already exists in this workspace"})
            self.agents.append({"id": f"ag{len(self.agents)}", **body, "owner_id": user,
                                "permission_mode": body.get("permission_mode") or "private"})
            return (201, self.agents[-1])
        if method == "PUT" and path.startswith("/api/agents/"):
            a = next((a for a in self.agents if a["id"] == path.rsplit("/", 1)[1] and self.sees(user, a)), None)
            if a is None:
                return (404, {"error": "agent not found"})
            if a["owner_id"] != user:
                return (403, {"error": "only the agent's owner can change it"})
            a.update(body)
            return (200, a)
        if method == "PATCH" and path.startswith("/api/runtimes/"):
            rt = next((r for r in self.runtimes_view() if r["id"] == path.rsplit("/", 1)[1]), None)
            if rt is None or not self.may_use(user, rt):
                return (404, {"error": "runtime not found"})
            if rt["owner_id"] != user or set(body) != {"shared_with"}:
                return (403, {"error": "only the runtime owner can change its visibility"})
            self.shared[rt["id"]] = [u for u in body["shared_with"] if u != user]
            return (200, self.runtimes_view()[[r["id"] for r in self.runtimes_view()].index(rt["id"])])
        return (404, {"error": "fake multica"})


class FakeCodeSource:
    """The API container's logs: the code Multica "prints" for the email it was last asked
    about — the same line `just show` greps (agenthost/board.py reads it for real)."""
    def logs(self, since=None, tail=None):
        return f"[DEV] Verification code for {FakeMultica.requested}: 654321\n".encode()


def ms(t: datetime) -> int:
    return int(t.timestamp() * 1000)


def any_value(v):
    """A Python value as an OpenTelemetry AnyValue, as MLflow sends span attributes."""
    if isinstance(v, dict):
        return {"kvlist_value": {"values": [{"key": k, "value": any_value(x)} for k, x in v.items()]}}
    if isinstance(v, list):
        return {"array_value": {"values": [any_value(x) for x in v]}}
    if isinstance(v, bool):
        return {"bool_value": v}
    if isinstance(v, int):
        return {"int_value": str(v)}  # int64s arrive as strings in proto JSON
    return {"string_value": str(v)}


class FakeMLflow(Fake):
    """Experiments, and traces in them with their tags and spans. Search answers MLflow's filter syntax for
    the one filter AgentHost sends, in small pages; batchGet returns the full traces."""
    experiments = {"1": "gateway/praxis-claude-opus", "2": "gateway/praxis-small"}
    traces: list = []
    fail = None
    PAGE = 2

    @classmethod
    def reset(cls):
        cls.calls, cls.traces, cls.fail = [], [], None

    @classmethod
    def add(cls, token, at: datetime, tool="Bash", agent=None, issue="PRAX-7", text="hi", exp="1"):
        tid = f"tr-{len(cls.traces):04d}"
        tags = {"wuji.token": token, "wuji.call_id": tid, "mlflow.traceName": "/v1/messages",
                **({"multica.agent": agent} if agent else {}), **({"multica.issue": issue} if issue else {})}
        request = {"model": "praxis-claude-opus", "messages": [{"role": "user", "content": text}]}
        response = {"content": [{"type": "tool_use", "name": tool, "input": {"command": "ls"}}],
                    "usage": {"input_tokens": 10, "output_tokens": 5}}
        cls.traces.append({"id": tid, "exp": exp, "ms": ms(at), "tags": tags, "request": request,
                           "response": response})
        return tid

    @staticmethod
    def info(t):
        return {"trace_id": t["id"], "trace_location": {"type": "MLFLOW_EXPERIMENT",
                                                        "mlflow_experiment": {"experiment_id": t["exp"]}},
                "request_time": datetime.fromtimestamp(t["ms"] / 1000, timezone.utc).isoformat(
                    timespec="milliseconds").replace("+00:00", "Z"),
                "execution_duration": "1.5s", "state": "OK", "tags": t["tags"],
                "trace_metadata": {"mlflow.trace_schema.version": "3",
                                   "mlflow.traceInputs": json.dumps(t["request"])[:250],
                                   "mlflow.traceOutputs": json.dumps(t["response"])[:250]}}

    def answer(self):
        method, raw, headers, body = self.calls[-1]
        path, query = urlsplit(raw).path, parse_qs(urlsplit(raw).query)
        if self.fail:
            return (self.fail, {"error_code": "INTERNAL_ERROR", "message": "boom"})
        if method == "POST" and path == "/api/2.0/mlflow/experiments/search":
            ids = sorted(self.experiments)
            start = int(body.get("page_token") or 0)
            page = ids[start:start + 1]  # one per page: AgentHost must follow the pages
            return (200, {"experiments": [{"experiment_id": i, "name": self.experiments[i]} for i in page],
                          **({"next_page_token": str(start + 1)} if start + 1 < len(ids) else {})})
        if method == "POST" and path == "/api/3.0/mlflow/traces/search":
            m = re.fullmatch(r"tags\.`wuji\.token` = '([a-z0-9-]+)' AND trace\.timestamp_ms > (\d+) "
                             r"AND trace\.timestamp_ms <= (\d+)", body["filter"])
            assert m and body["order_by"] == ["timestamp_ms ASC"], body
            exps = {loc["mlflow_experiment"]["experiment_id"] for loc in body["locations"]}
            hits = sorted((t for t in self.traces if t["exp"] in exps and t["tags"].get("wuji.token") == m[1]
                           and int(m[2]) < t["ms"] <= int(m[3])), key=lambda t: t["ms"])
            start = int(body.get("page_token") or 0)
            n = min(body["max_results"], self.PAGE)
            return (200, {"traces": [self.info(t) for t in hits[start:start + n]],
                          **({"next_page_token": str(start + n)} if start + n < len(hits) else {})})
        if method == "GET" and path == "/api/3.0/mlflow/traces/batchGet":
            by_id = {t["id"]: t for t in self.traces}
            out = []
            for tid in query["trace_ids"]:
                t = by_id[tid]
                start_ns = t["ms"] * 1_000_000
                out.append({"trace_info": self.info(t), "spans": [{
                    "trace_id": "x", "span_id": "y", "name": "/v1/messages", "start_time_unix_nano": str(start_ns),
                    "end_time_unix_nano": str(start_ns + 1_500_000_000), "status": {"code": "STATUS_CODE_OK"},
                    "attributes": [{"key": "mlflow.spanType", "value": any_value("LLM")},
                                   {"key": "mlflow.spanInputs", "value": any_value(t["request"])},
                                   {"key": "mlflow.spanOutputs", "value": any_value(t["response"])},
                                   {"key": "mlflow.llm.model", "value": any_value("claude-opus-5-5")}]}]})
            return (200, {"traces": out})
        return (404, {"error_code": "ENDPOINT_NOT_FOUND", "message": f"fake mlflow: {method} {path}"})


class CountingSecrets:
    """In place of the `secrets` module in wuji.tokens: the n-th token wuji issues is wuji_secret<n>, with
    the id id<n>, so a test (and a golden file) can name them. Each issue takes one of each."""
    def __init__(self):
        self.ids = self.values = 0

    def token_hex(self, nbytes=None):
        self.ids += 1
        return f"id{self.ids}"

    def token_urlsafe(self, nbytes=None):
        self.values += 1
        return f"secret{self.values}"


class Wuji:
    """wuji itself, not a fake: its two apps on one token store in memory, each served by uvicorn on a free port
    in this process, as `wuji serve` serves them: the gateway (wuji.proxy.create_app) at `url` and the token admin
    API (wuji.admin.create_admin_app) at `admin_url`. So the Rookery calls wuji's real token admin API over HTTP.

    `calls` records each request to the admin API as (method, path, headers, body), with the header names in
    lower case, and `gateway_calls` each one to the gateway. `fail`, an HTTP status, makes wuji answer every call
    with it, as a wuji that is down. Its admin token is ADMIN. conftest's wuji fixture puts CountingSecrets in
    wuji.tokens, for tokens a test can name."""
    ADMIN = "wuji-admin"

    def __init__(self):
        self.store = wuji_tokens.TokenStore(None)
        # The Rookery only issues and revokes tokens: nothing is forwarded to MLflow.
        upstream = httpx.AsyncClient(base_url="http://mlflow.invalid")
        self.calls, self.gateway_calls, self.fail = [], [], None
        self.servers = []
        self.url = self._serve(wuji_app(upstream, None, tokens=self.store), self.gateway_calls)
        self.admin_url = self._serve(wuji_admin_app(self.store, self.ADMIN), self.calls)

    def _serve(self, app, calls) -> str:
        sock = socket.socket()
        sock.bind(("127.0.0.1", 0))
        server = uvicorn.Server(uvicorn.Config(self.recorded(app, calls), interface="asgi3", lifespan="off",
                                               log_config=None, log_level="warning", access_log=False))
        thread = threading.Thread(target=server.run, kwargs={"sockets": [sock]}, daemon=True)
        thread.start()
        self.servers.append((server, thread))
        deadline = time.monotonic() + 10
        while not server.started:
            assert time.monotonic() < deadline and thread.is_alive(), "wuji did not start"
            time.sleep(0.005)
        return f"http://127.0.0.1:{sock.getsockname()[1]}"

    def tokens(self) -> dict:
        """The tokens wuji holds now: {id: name}."""
        return {r.id: r.name for r in self.store.list()}

    def revoke_all(self):
        for r in self.store.list():
            self.store.revoke(r.id)

    def stop(self):
        for server, _ in self.servers:
            server.should_exit = True
        for _, thread in self.servers:
            thread.join(10)

    def recorded(self, app, calls):
        async def recorded(scope, receive, send):
            if scope["type"] != "http":
                return await app(scope, receive, send)
            chunks, more = [], True
            while more:
                m = await receive()
                chunks.append(m.get("body", b""))
                more = m.get("more_body", False)
            raw = b"".join(chunks)
            headers = {k.decode("latin-1"): v.decode("latin-1") for k, v in scope["headers"]}
            calls.append((scope["method"], scope["path"], headers, json.loads(raw) if raw else None))
            if self.fail:
                return await JSONResponse({"error": "wuji is having a bad day"}, status_code=self.fail)(
                    scope, receive, send)
            given = False

            async def again():
                nonlocal given
                if not given:
                    given = True
                    return {"type": "http.request", "body": raw, "more_body": False}
                return await receive()
            await app(scope, again, send)
        return recorded


# --- The container side, stubbed --------------------------------------------------------
class Container:
    """An agent's container in FakeDocker (or, made with no arguments, one that just has `status`)."""
    status = "running"

    def __init__(self, n=None, docker=None):
        self.n, self.docker = n, docker
        if docker is not None:
            self.status = "paused" if n in docker.paused else "running" if n in docker.running else "exited"

    def stats(self, stream=False):
        return {}

    def remove(self, force=False):
        pass

    def restart(self, timeout=None):
        pass

    def stop(self, timeout=None):
        if self.docker is not None:
            self.docker.running.discard(self.n)
            self.docker.paused.discard(self.n)
            self.docker.stopped.add(self.n)
            self.docker.events.append(("stop", self.n))

    def pause(self):
        assert self.n in self.docker.running and self.n not in self.docker.paused, "pause needs it running"
        self.docker.paused.add(self.n)
        self.docker.events.append(("pause", self.n))

    def unpause(self):
        assert self.n in self.docker.paused, "unpause needs it paused"
        self.docker.paused.discard(self.n)
        self.docker.events.append(("unpause", self.n))


class FakeDocker:
    """The container side, stubbed: which agents' containers run, and which exist but are stopped.
    run() and container() stand in for AgentHost's own."""
    def __init__(self):
        self.running, self.stopped, self.paused, self.events = set(), set(), set(), []

    def run(self, n, env, start=True):
        self.events.append(("run", n, start))
        if start:
            self.running.add(n)
            self.stopped.discard(n)
        elif n not in self.running:
            self.stopped.add(n)

    def container(self, n):
        return Container(n, self) if n in self.running | self.stopped else None

    def stop_all(self):
        """`docker stop` on every agent, behind AgentHost's back: what stopping the stack does."""
        self.stopped |= self.running
        self.running.clear()


def homes(tmp_path):
    """home_pubkey without Docker: the same key script, with a directory per agent as its home."""
    if not shutil.which("ssh-keygen"):
        pytest.skip("ssh-keygen not installed")

    def home_pubkey(n):
        home = tmp_path / "homes" / n
        home.mkdir(parents=True, exist_ok=True)
        return subprocess.run(["sh", "-c", ah.SSH_KEY_SCRIPT], env={"HOME": str(home), "KEY_COMMENT": f"ahtest-{n}",
                                                                    "PATH": "/usr/bin:/bin"},
                              capture_output=True, text=True, check=True).stdout
    return home_pubkey


def copies(tmp_path):
    """dreams_copy without Docker: the same sync script, with a directory per agent as its volume."""
    def dreams_copy(n, tarball):
        vol, tar = tmp_path / "dreams" / n, tmp_path / f"dreams-{n}.tar"
        vol.mkdir(parents=True, exist_ok=True)
        tar.write_bytes(tarball)
        subprocess.run(["sh", "-c", ah.DREAMS_SYNC_SCRIPT], env={"DREAMS": str(vol), "TARBALL": str(tar),
                                                                "PATH": "/usr/bin:/bin"},
                       capture_output=True, text=True, check=True)
    return dreams_copy


# --- Driving it ---------------------------------------------------------------------------
def wait_step(name, step, until, seconds=5, saying=""):
    deadline = time.monotonic() + seconds
    while time.monotonic() < deadline:
        s = ah.state[name]["setup"].get(step, {})
        if s.get("state") == until and saying in s.get("detail", ""):
            return s
        time.sleep(0.02)
    raise AssertionError(f"{name}: {step} is {ah.state[name]['setup'].get(step)}, not {until}")


def steps(body) -> dict:
    return {s["step"]: s["state"] for s in body["setup"]["steps"]}


def on_disk(name=None):
    """The state as it is on disk: the whole agent map, or one agent's record."""
    agents = json.loads(ah.STATE.read_text())["agents"]
    return agents if name is None else agents[name]


def files(root: Path) -> dict:
    return {p.relative_to(root).as_posix(): p.read_bytes() for p in sorted(root.rglob("*")) if p.is_file()}


T0 = datetime(2026, 12, 31, 4, 12, 0, tzinfo=timezone.utc)


def add(c, n):
    r = c.post("/agents", json={"name": n, "cpus": 0.5, "memory_mb": 256}, headers=H)
    assert r.status_code == 201, r.text


def wait_dream(n, seconds=10) -> dict:
    deadline = time.monotonic() + seconds
    while time.monotonic() < deadline:
        if not ah.is_dreaming(n) and (ah.state[n].get("dream") or {}).get("last", {}).get("state") != "running":
            return ah.state[n]["dream"]["last"]
        time.sleep(0.01)
    raise AssertionError(f"{n}: the dream is still running: {ah.state[n].get('dream')}")


def dream_now(c, n) -> dict:
    r = c.post(f"/agents/{n}/dream", headers=H)
    assert r.status_code == 202, r.text
    return wait_dream(n)


def recorded(fj, n) -> dict:
    return {p: v.decode() for p, v in fj.repos[n]["files"].items() if p.endswith("/bedtime.md")}


# --- Dreamers ------------------------------------------------------------------------------
DOCKERFILE = "FROM python:3.12-slim\nCOPY x.py /app/x.py\n"
COMPOSE = """\
x-dreamer:
  title: {title}
  about: Counts what happened in the window
  timeout: 10m
  model: false
services:
  dreamer:
    build: .
    command: ["python", "/app/x.py"]
    environment: {{LEVEL: brief}}
"""


def folder(root: Path, name: str, compose: str | None = None, files: dict | None = None) -> Path:
    p = root / name
    p.mkdir(parents=True, exist_ok=True)
    (p / "compose.yaml").write_text(COMPOSE.format(title=name.title()) if compose is None else textwrap.dedent(compose))
    for k, v in ({"Dockerfile": DOCKERFILE, "x.py": "print('hi')\n"} if files is None else files).items():
        (p / k).parent.mkdir(parents=True, exist_ok=True)
        (p / k).write_text(v)
    return p


def parse(tmp_path, compose: str, files: dict | None = None, name="x") -> dict:
    return ah.parse_dreamer(folder(tmp_path, name, compose, files))


def refused(tmp_path, compose: str, files: dict | None = None, name="x") -> str:
    with pytest.raises(ah.Invalid) as e:
        parse(tmp_path, compose, files, name)
    return str(e.value)


class FakeDreamerDocker:
    """Docker, for Dreamer runs: records what AgentHost creates and with which options. A container of the
    `dreamer` service plays `parts[<dreamer>](env)`: (exit code, {path in /out: bytes}), or None to hang
    until it is killed."""
    def __init__(self, parts):
        self.parts, self.created, self.nets, self.vols, self.built, self.pulled = parts, [], [], [], [], []
        self.removed, self.killed, self.started, self.images_here, self.connected = [], [], [], set(), []
        self.active = self.most = 0
        self.mu = threading.Lock()
        fake = self

        class Images:
            def get(self, ref):
                if ref not in fake.images_here:
                    raise ah.ImageNotFound(ref)
                return type("Img", (), {"id": f"sha256:{ref}"})()

            def pull(self, ref):
                fake.pulled.append(ref)
                fake.images_here.add(ref)
                return self.get(ref)

            def build(self, **kw):
                fake.built.append(kw)
                fake.images_here.add(kw["tag"])
                return self.get(kw["tag"]), []

        class Containers:
            def create(self, image, **kw):
                c = FakeDreamerContainer(fake, image, kw)
                fake.created.append(c)
                return c

            def list(self, **kw):
                return []

        class Network:
            def __init__(self, name):
                self.name = name

            def connect(self, c, **kw):
                assert not kw and not c.up  # joined before it starts, with no options
                fake.connected.append((self.name, c.kw["name"]))

        class Networks:
            def create(self, name, **kw):
                fake.nets.append((name, kw))

            def get(self, name):
                return Network(name)

            def list(self, **kw):
                return []

        class Volumes:
            def create(self, name, **kw):
                fake.vols.append(name)

            def list(self, **kw):
                return []

        class Api:
            def create_endpoint_config(self, **kw):
                return {"Aliases": kw["aliases"]}

        self.images, self.containers, self.networks, self.volumes, self.api = \
            Images(), Containers(), Networks(), Volumes(), Api()


class FakeDreamerContainer:
    def __init__(self, fake, image, kw):
        self.fake, self.image, self.kw, self.files, self.code = fake, image, kw, {}, 0
        self.svc, self.up = kw["hostname"], False
        self.dreamer = kw["labels"]["ahtest.dreamer"]
        self.gone = threading.Event()

    def start(self):
        self.up = True
        self.fake.started.append(self.kw["name"])
        if self.svc != "dreamer":
            return
        with self.fake.mu:
            self.fake.active += 1
            self.fake.most = max(self.fake.most, self.fake.active)
        self.part = self.fake.parts[self.dreamer](self.kw["environment"])

    def wait(self, timeout=None):
        try:
            if self.part is None:
                raise requests.exceptions.ReadTimeout("read timed out")
            time.sleep(0.05)  # long enough for the others to start meanwhile
            self.code, self.files = self.part
            return {"StatusCode": self.code}
        finally:
            with self.fake.mu:
                self.fake.active -= 1

    def kill(self):
        self.fake.killed.append(self.kw["name"])

    def logs(self, tail=None):
        return b"a log line\n"

    def get_archive(self, path):
        assert path == "/out"
        buf = io.BytesIO()
        with tarfile.open(fileobj=buf, mode="w") as t:
            info = tarfile.TarInfo("out")
            info.type = tarfile.DIRTYPE
            t.addfile(info)
            for p, data in self.files.items():
                if data is None:
                    info = tarfile.TarInfo(f"out/{p}")
                    info.type = tarfile.DIRTYPE
                    t.addfile(info)
                    continue
                info = tarfile.TarInfo(f"out/{p}")
                info.size = len(data)
                t.addfile(info, io.BytesIO(data))
        raw = buf.getvalue()
        return (raw[i:i + 65536] for i in range(0, len(raw), 65536)), {}

    def remove(self, force=False):
        self.fake.removed.append(self.kw["name"])


def turn_on(c, n, names):
    r = c.post("/dreamers/reload", headers=H)
    assert r.status_code == 200, r.text
    r = c.put(f"/agents/{n}/dreamers", json={"on": names}, headers=H)
    assert r.status_code == 200, r.text


SUMMARY = """\
x-dreamer:
  title: Summary
  about: What the agent worked on, and what went wrong
  timeout: 10m
  model: true
services:
  dreamer:
    build: .
    command: ["python", "/app/x.py"]
    environment: {SUMMARY_MODEL: "gpt-oss:20b"}
"""
