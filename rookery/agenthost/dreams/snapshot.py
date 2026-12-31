# SPDX-License-Identifier: AGPL-3.0-only
"""The snapshot: its sources (MLflow, Multica, Forgejo, the home listing), the manifest's texts, and its volume."""
import json
import re
import tarfile
import tempfile
import urllib.error
import urllib.parse
from datetime import datetime, timezone
from pathlib import Path

from docker.errors import NotFound

from agenthost.board import listed, multica, multica_configured, multica_name
from agenthost.config import (
    DREAM_FORGEJO_MAX_MB, DREAM_FORGEJO_PULLS, DREAM_LISTING_MAX_LINES, DREAM_LISTING_MAX_MB, DREAM_MULTICA_ISSUES,
    DREAM_MULTICA_MAX_MB, DREAM_MULTICA_SCAN, DREAM_TRACES_MAX_MB, FORGEJO_URL, LABEL, PREFIX,
)
from agenthost.dreams import utc
from agenthost.fleet import build, container, dk, svname, vname, volume_job
from agenthost.forge import forgejo, forgejo_error
from agenthost.gateway import mlflow_api, mlflow_experiments, mlflow_trace_ids
from agenthost.state import credentials, state


# --- The snapshot: static files, made by AgentHost, on a volume of its own ------


def otlp(v: dict):
    """An OpenTelemetry AnyValue (how MLflow sends span attributes) as plain JSON."""
    if "kvlist_value" in v:
        return {kv["key"]: otlp(kv.get("value") or {}) for kv in v["kvlist_value"].get("values") or []}
    if "array_value" in v:
        return [otlp(x) for x in v["array_value"].get("values") or []]
    if "int_value" in v:
        return int(v["int_value"])
    for k in ("string_value", "bool_value", "double_value", "bytes_value"):
        if k in v:
            return v[k]
    return None


def trace_line(t: dict, experiments: dict) -> dict:
    """One model call, for mlflow/traces.jsonl: the trace's info, and its spans with their inputs and
    outputs in full (the info's own copies of them are cut at 250 characters, so they are left out)."""
    info = t.get("trace_info") or {}
    exp = ((info.get("trace_location") or {}).get("mlflow_experiment") or {}).get("experiment_id")
    spans = []
    for s in t.get("spans") or []:
        attrs = {a["key"]: otlp(a.get("value") or {}) for a in s.get("attributes") or [] if "key" in a}
        spans.append({"name": s.get("name"), "type": attrs.pop("mlflow.spanType", None),
                      "start_ns": int(s.get("start_time_unix_nano") or 0),
                      "end_ns": int(s.get("end_time_unix_nano") or 0), "status": (s.get("status") or {}).get("code"),
                      "inputs": attrs.pop("mlflow.spanInputs", None), "outputs": attrs.pop("mlflow.spanOutputs", None),
                      "attributes": attrs})
    return {"trace_id": info.get("trace_id"), "experiment": experiments.get(exp, exp),
            "request_time": info.get("request_time"), "execution_duration": info.get("execution_duration"),
            "state": info.get("state"), "tags": info.get("tags") or {},
            "metadata": {k: v for k, v in (info.get("trace_metadata") or {}).items()
                         if k not in ("mlflow.traceInputs", "mlflow.traceOutputs")},
            "spans": spans}


def snapshot_mlflow(n: str, d: dict, root: Path) -> dict:
    """mlflow/traces.jsonl: the agent's model calls in the window, oldest first, one JSON object per line,
    every credential AgentHost holds for it replaced by [REDACTED]. At most DREAM_TRACES_MAX_MB: past
    that the window's first calls are kept, and the manifest says how many there were."""
    experiments = mlflow_experiments()
    ids = mlflow_trace_ids(n, d["from"], d["to"], list(experiments))
    out, cap, secrets = root / "mlflow" / "traces.jsonl", DREAM_TRACES_MAX_MB * 2**20, credentials(state[n])
    out.parent.mkdir(parents=True, exist_ok=True)
    kept = size = redacted = 0
    truncated = False
    issues = d.setdefault("trace_issues", set())  # its calls' `multica.issue` tags, for snapshot_multica
    with out.open("w", encoding="utf-8") as f:
        for i in range(0, len(ids), 20):
            batch = mlflow_api("GET", "/api/3.0/mlflow/traces/batchGet",
                               query=[("trace_ids", x) for x in ids[i:i + 20]]) or {}
            got = {(t.get("trace_info") or {}).get("trace_id"): t for t in batch.get("traces") or []}
            for tid in ids[i:i + 20]:
                row = (trace_line(got[tid], experiments) if tid in got else
                       {"trace_id": tid, "error": "MLflow returned no trace for this id"})
                if isinstance(tag := (row.get("tags") or {}).get("multica.issue"), str) and ISSUE_REF.match(tag):
                    issues.add(tag)
                line = json.dumps(row, ensure_ascii=False)
                for v in secrets:
                    redacted += line.count(v)
                    line = line.replace(v, "[REDACTED]")
                if size + len(line.encode()) + 1 > cap:
                    truncated = True
                    break
                f.write(line + "\n")
                size, kept = size + len(line.encode()) + 1, kept + 1
            if truncated:
                break
    return {"file": "mlflow/traces.jsonl", "found": len(ids), "kept": kept, "bytes": size,
            "truncated": truncated, "redacted": redacted}


# --- More snapshot sources: Multica, Forgejo and the home listing ----------------------------
# Each is optional: one that isn't set up for the agent is recorded as off, one that fails as failed (its
# files are removed), and the dream carries on. Each reads with the agent's own credentials only (its
# runtime-<name> Multica token, its own Forgejo token, its own home volume), so a Dreamer can never see
# anything the agent couldn't, and makes read calls only. Each writes static JSON or text of fields chosen
# here, never an answer as it came, so no URL token or live handle comes along, with every credential
# AgentHost holds for the agent replaced by [REDACTED], and at most its cap.
ISSUE_REF = re.compile(r"^(?:[A-Za-z][A-Za-z0-9]{0,15}-\d{1,9}|[0-9a-f]{8}(?:-[0-9a-f]{4}){3}-[0-9a-f]{12})$")
FILE_PART = re.compile(r"[^A-Za-z0-9._-]")


def scrub(text: str, secrets: list[str]) -> tuple[str, int]:
    """`text` with each of `secrets` replaced by [REDACTED] wherever it appears, and how many were."""
    count = 0
    for v in secrets:
        if v in text:
            count += text.count(v)
            text = text.replace(v, "[REDACTED]")
    return text, count


def file_part(s) -> str:
    """`s` as one safe path component."""
    s = FILE_PART.sub("_", str(s))[:100]
    return s if s.strip(".") else "_" + s


def when(s) -> datetime | None:
    """An API's timestamp (RFC 3339) as a UTC datetime, or None."""
    try:
        t = datetime.fromisoformat(str(s or "").replace("Z", "+00:00"))
    except ValueError:
        return None
    return t if t.tzinfo else t.replace(tzinfo=timezone.utc)


class SourceFiles:
    """One source's files in the snapshot, under <root>/<folder>: JSON or text, every credential AgentHost
    holds for the agent replaced, at most `cap` bytes in all (its index aside). Past the cap nothing more
    is written, and it says so."""
    def __init__(self, n: str, root: Path, folder: str, cap: float):
        self.dir, self.cap, self.secrets = root / folder, cap, credentials(state[n])
        self.bytes = self.files = self.redacted = 0
        self.truncated = False

    def write(self, rel: str, content, index: bool = False) -> bool:
        """Write `content` (a str, or JSON) at <folder>/<rel>. False, writing nothing, once it doesn't fit;
        an `index` always does."""
        text = content if isinstance(content, str) else json.dumps(content, ensure_ascii=False, indent=1) + "\n"
        text, count = scrub(text, self.secrets)
        data = text.encode()
        if not index and (self.truncated or self.bytes + len(data) > self.cap):
            self.truncated = True
            return False
        p = self.dir / rel
        p.parent.mkdir(parents=True, exist_ok=True)
        p.write_bytes(data)
        self.bytes, self.files, self.redacted = self.bytes + len(data), self.files + 1, self.redacted + count
        return True

    def result(self, file: str, **more) -> dict:
        return {"file": file, "files": self.files, "bytes": self.bytes, "truncated": self.truncated,
                "redacted": self.redacted, **more}


def snapshot_multica(n: str, d: dict, root: Path) -> dict:
    """multica/: the issues the agent took part in during the window, one file each with its comments
    (multica/<identifier>.json), and multica/index.json saying which and why. Taking part is: the issue is
    assigned to the agent's Multica agent, or that agent commented on it in the window (both looked for
    among the DREAM_MULTICA_SCAN issues most recently active in the window), or the agent's calls in the
    window name it (their `multica.issue` tag, from snapshot_mlflow). All read as its runtime-<name>
    account, with the token its daemon has: it sees what the agent sees."""
    if not multica_configured():
        return {"off": "Multica is not configured (MULTICA_WORKSPACE)"}
    token = (state[n].get("multica") or {}).get("token")
    if not token:
        raise ValueError(f"multica: AgentHost has no token of runtime-{n}, the agent's own Multica account")

    def get(path: str, headers: dict | None = None):
        return multica("GET", path, token=token, headers=headers)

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
                      no_agent=None if me else multica_name(n), most=len(keys) > DREAM_MULTICA_ISSUES)


def forgejo_pages(get, path: str, most: int) -> list:
    """Every item of Forgejo's paged list at `path`, at most `most`."""
    out = []
    for page in range(1, 101):
        batch = get(f"{path}{'&' if '?' in path else '?'}limit=50&page={page}") or []
        out += batch
        if len(batch) < 50 or len(out) >= most:
            break
    return out[:most]


def forgejo_user(u) -> str | None:
    return (u or {}).get("login") if isinstance(u, dict) else None


def snapshot_forgejo(n: str, d: dict, root: Path) -> dict:
    """forgejo/: the PRs the agent's Forgejo user opened that were updated in the window, one file each
    (forgejo/<owner>/<repo>/<number>.json) with their commits, reviews, review comments and conversation,
    and forgejo/index.json. Read with the agent's own Forgejo token, with GET calls only."""
    fj = state[n].get("forgejo") or {}
    if not FORGEJO_URL:
        return {"off": "Forgejo is not configured (FORGEJO_URL)"}
    if not fj.get("token"):
        raise ValueError("forgejo: AgentHost has no Forgejo token of the agent")

    def get(path: str):  # read calls only, as the agent
        try:
            return forgejo("GET", path, auth=f"token {fj['token']}")
        except urllib.error.HTTPError as e:
            raise ValueError(forgejo_error(e)) from None
        except OSError as e:
            raise ValueError(f"forgejo: cannot reach {FORGEJO_URL}: {getattr(e, 'reason', e)}") from None

    frm, to, q = d["from"], d["to"], urllib.parse.quote
    hits = forgejo_pages(get, f"/repos/issues/search?type=pulls&state=all&created=true&since={q(utc(frm))}",
                         DREAM_FORGEJO_PULLS)
    out, index = SourceFiles(n, root, "forgejo", DREAM_FORGEJO_MAX_MB * 2**20), []
    for hit in hits:
        repo, number = ((hit.get("repository") or {}).get("full_name") or ""), hit.get("number")
        if repo.count("/") != 1 or not isinstance(number, int):
            continue
        base = f"/repos/{'/'.join(q(x) for x in repo.split('/'))}"
        try:
            pr = get(f"{base}/pulls/{number}")
            commits = forgejo_pages(get, f"{base}/pulls/{number}/commits?stat=false&verification=false&files=false",
                                    250)
            reviews = forgejo_pages(get, f"{base}/pulls/{number}/reviews", 250)
            for r in reviews:
                r["comments"] = (get(f"{base}/pulls/{number}/reviews/{r['id']}/comments") or []) \
                    if r.get("comments_count") else []
            talk = get(f"{base}/issues/{number}/comments") or []
        except ValueError as e:
            index.append({"pull": f"{repo}#{number}", "error": str(e)[:300]})
            continue
        doc = {
            "repository": repo, "number": number, "title": pr.get("title"), "state": pr.get("state"),
            "draft": pr.get("draft"), "merged": pr.get("merged"), "author": forgejo_user(pr.get("user")),
            "head": {"ref": (pr.get("head") or {}).get("ref"), "sha": (pr.get("head") or {}).get("sha"),
                     "repository": ((pr.get("head") or {}).get("repo") or {}).get("full_name")},
            "base": {"ref": (pr.get("base") or {}).get("ref")},
            "created_at": pr.get("created_at"), "updated_at": pr.get("updated_at"),
            "closed_at": pr.get("closed_at"), "merged_at": pr.get("merged_at"), "body": pr.get("body"),
            "commits": [{"sha": c.get("sha"), "author": forgejo_user(c.get("author")),
                         "author_name": ((c.get("commit") or {}).get("author") or {}).get("name"),
                         "date": ((c.get("commit") or {}).get("author") or {}).get("date"),
                         "message": (c.get("commit") or {}).get("message")} for c in commits],
            "reviews": [{"id": r.get("id"), "reviewer": forgejo_user(r.get("user")), "state": r.get("state"),
                         "submitted_at": r.get("submitted_at"), "body": r.get("body"),
                         "comments": [{"path": c.get("path"), "line": c.get("position") or c.get("original_position"),
                                       "author": forgejo_user(c.get("user")), "created_at": c.get("created_at"),
                                       "body": c.get("body"), "diff_hunk": c.get("diff_hunk")}
                                      for c in r["comments"]]} for r in reviews],
            "comments": [{"author": forgejo_user(c.get("user")), "created_at": c.get("created_at"),
                          "body": c.get("body")} for c in talk]}
        entry = {"pull": f"{repo}#{number}", "title": pr.get("title"), "state": pr.get("state"),
                 "merged": bool(pr.get("merged")), "commits": len(commits), "reviews": len(reviews),
                 "review_comments": sum(len(r["comments"]) for r in reviews), "comments": len(talk),
                 "file": "/".join(file_part(x) for x in repo.split("/")) + f"/{number}.json"}
        if not out.write(entry["file"], doc):
            entry["file"] = None
        index.append(entry)
    out.write("index.json", {"agent": n, "forgejo_user": fj.get("user"), "from": utc(frm), "to": utc(to),
                             "pulls": index}, index=True)
    found = [x for x in index if "error" not in x]
    return out.result("forgejo/index.json", pulls=len(found), kept=sum(1 for x in found if x["file"]),
                      commits=sum(x["commits"] for x in found), reviews=sum(x["reviews"] for x in found),
                      unreadable=len(index) - len(found), most=len(hits) >= DREAM_FORGEJO_PULLS)


# The home listing skips caches and dependency trees, which are most of a real home and say nothing about
# the agent's work: folders with these names anywhere, and these paths under the home. One list, here.
LISTING_SKIP_NAMES = (".cache", "node_modules", ".npm", ".pnpm-store", ".yarn", ".git", "__pycache__", ".venv",
                      "venv", ".tox", ".nox", ".mypy_cache", ".pytest_cache", ".ruff_cache", ".gradle", ".m2",
                      ".rustup", ".bun", ".deno", ".nvm", ".terraform")
LISTING_SKIP_PATHS = ("go/pkg/mod", ".cargo/registry", ".cargo/git", ".local/share/uv", ".local/share/pnpm",
                      ".local/share/virtualenvs", ".local/lib", ".claude/projects", ".codex/sessions")
# Runs in the one-shot listing container (python3 -I, uid 1000, the home read-only, no network): walks
# $LISTING's root, names sorted, never following a link and never opening a file, and prints one line per
# entry: modified (UTC), size (- for a folder), path (a folder's ends in /, a link's in @), tab-separated,
# with any control character, backslash or byte that isn't UTF-8 escaped (\xNN). It stops at one line, or
# one byte, past its caps, so AgentHost can tell the listing was cut.
LISTING_SCRIPT = r'''
import json, os, stat, sys, time
cfg = json.loads(os.environ["LISTING"])
names, paths, lines, room = set(cfg["names"]), set(cfg["paths"]), cfg["lines"] + 1, cfg["bytes"] + 1
out = sys.stdout.buffer

def shown(s):
    r = []
    for c in s:
        o = ord(c)
        if 0xdc80 <= o <= 0xdcff:
            r.append("\\x%02x" % (o - 0xdc00))
        elif c == "\\" or not c.isprintable():
            r.append("\\x%02x" % o if o < 256 else "\\u%04x" % o)
        else:
            r.append(c)
    return "".join(r)

def emit(st, size, rel, note=""):
    global lines, room
    t = time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime(st.st_mtime)) if st else "-"
    b = ("%s\t%s\t%s%s\n" % (t, size, shown(rel), note)).encode()
    out.write(b[:room])
    lines, room = lines - 1, room - len(b)
    if lines <= 0 or room <= 0:
        out.flush()
        sys.exit(0)

stack = []

def scan(top, rel):
    try:
        with os.scandir(top) as it:
            entries = sorted(it, key=lambda e: e.name)
    except OSError:
        emit(None, "-", rel or "./", "\t(could not be read)")
        return
    stack.extend((e, rel + e.name) for e in reversed(entries))

scan(cfg["root"], "")
while stack:  # a folder, then what it holds
    e, r = stack.pop()
    try:
        st = e.stat(follow_symlinks=False)
    except OSError:
        emit(None, "-", r, "\t(could not be read)")
        continue
    if stat.S_ISDIR(st.st_mode):
        if e.name in names or r in paths:
            emit(st, "-", r + "/", "\t(not listed: caches and dependencies)")
        else:
            emit(st, "-", r + "/")
            scan(e.path, r + "/")
    elif stat.S_ISLNK(st.st_mode):
        emit(st, "-", r + "@")
    else:
        emit(st, st.st_size, r)
out.flush()
'''
LISTING_HEADER = ("# The agent's home folder, /home/node, at bedtime: names only, never what a file holds.\n"
                  "# modified (UTC)\tsize (bytes, - for a folder)\tpath (a folder's ends in /, a link's in @)\n")


def listing_env(root: str) -> dict:
    return {"LISTING": json.dumps({"root": root, "names": LISTING_SKIP_NAMES, "paths": LISTING_SKIP_PATHS,
                                   "lines": DREAM_LISTING_MAX_LINES, "bytes": int(DREAM_LISTING_MAX_MB * 2**20)})}


def home_listing_raw(n: str) -> bytes:
    """LISTING_SCRIPT's output for agent `n`'s home volume, from a one-shot container of the agent image: the
    agent's uid, no capabilities, no network, a read-only root, and only the home volume, read-only."""
    try:
        dk.volumes.get(vname(n))
    except NotFound:
        raise ValueError(f"the agent has no home volume ({vname(n)})") from None
    img = build()
    return dk.containers.run(
        img.id, entrypoint=["python3", "-I", "-c", LISTING_SCRIPT], user="1000:1000", working_dir="/",
        environment=listing_env("/home/node"),
        labels={LABEL: "true", f"{PREFIX}.name": n, f"{PREFIX}.job": "home-listing"},
        volumes={vname(n): {"bind": "/home/node", "mode": "ro"}}, network_disabled=True, cap_drop=["ALL"],
        security_opt=["no-new-privileges"], read_only=True, mem_limit="256m", pids_limit=64, remove=True,
        stdout=True, stderr=False)


def snapshot_home(n: str, d: dict, root: Path) -> dict:
    """home/listing.txt: a listing of the agent's home folder (LISTING_SCRIPT), made while it is stopped,
    at most DREAM_LISTING_MAX_LINES lines and DREAM_LISTING_MAX_MB."""
    if (c := container(n)) and c.status in ("running", "paused", "restarting"):
        raise ValueError(f"the agent is {c.status}: its home is listed only while it is stopped")
    raw = home_listing_raw(n)
    text = raw.decode("utf-8", errors="replace")
    rows = text.split("\n")
    rows, partial = rows[:-1], rows[-1]  # what follows the last newline: nothing, or a cut line
    cut = bool(partial) or len(rows) > DREAM_LISTING_MAX_LINES or len(raw) > DREAM_LISTING_MAX_MB * 2**20
    rows = rows[:DREAM_LISTING_MAX_LINES]
    out = SourceFiles(n, root, "home", float("inf"))
    out.write("listing.txt", LISTING_HEADER + "".join(r + "\n" for r in rows)
              + (f"# cut here: the listing has more than this (AGENTHOST_DREAM_LISTING_MAX_LINES is "
                 f"{DREAM_LISTING_MAX_LINES})\n" if cut else ""))
    out.truncated = cut
    return out.result("home/listing.txt", lines=len(rows))


# The snapshot's sources, in order: (name, function, required). A source writes its files under the
# snapshot's root, in a folder named after it, and returns what it found, for the manifest (or {"off": why}
# when it isn't set up for this agent); a required one that fails fails the dream, any other is recorded as
# failed, its folder removed, and the dream carries on. Each source's files are then checked for the
# credentials AgentHost holds for the agent (credential_in, as the Dreamers' outputs are): one that holds
# any fails as above. multica comes after mlflow, which names the issues the agent's calls were about.
SNAPSHOT_SOURCES = (("mlflow", snapshot_mlflow, True), ("multica", snapshot_multica, False),
                    ("forgejo", snapshot_forgejo, False), ("home", snapshot_home, False))


def size_text(b: int) -> str:
    return f"{b / 2**20:.1f} MB" if b >= 2**20 else f"{b / 2**10:.1f} KB" if b >= 2**10 else f"{b} bytes"


def plural(k: int, what: str) -> str:
    return f"{k} {what}{'' if k == 1 else 's'}"


def source_text(name: str, s: dict) -> str:
    """One source's line in bedtime.md: what it returned, or why it is off or failed."""
    if "error" in s:
        return f"failed: {s['error']}"
    if "off" in s:
        return f"off: {s['off']}"
    if name == "mlflow":
        text = f"{plural(s['kept'], 'model call')}, {size_text(s['bytes'])}"
        if s["truncated"]:
            text += (f"; truncated: the first {s['kept']} of {s['found']} in the window "
                     f"(AGENTHOST_DREAM_TRACES_MAX_MB is {DREAM_TRACES_MAX_MB})")
    elif name == "multica":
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
    elif name == "forgejo":
        text = (f"{plural(s['pulls'], 'PR')}, {plural(s['commits'], 'commit')}, {plural(s['reviews'], 'review')}, "
                f"{size_text(s['bytes'])}")
        if s["truncated"]:
            text += (f"; truncated: {s['kept']} of the {s['pulls']} PRs kept "
                     f"(AGENTHOST_DREAM_FORGEJO_MAX_MB is {DREAM_FORGEJO_MAX_MB})")
        if s["most"]:
            text += f"; only the first {DREAM_FORGEJO_PULLS} PRs were looked at"
        if s["unreadable"]:
            text += f"; {s['unreadable']} could not be read (see the index)"
    elif name == "home":
        text = f"{plural(s['lines'], 'line')}, {size_text(s['bytes'])}"
        if s["truncated"]:
            text += (f"; truncated at {DREAM_LISTING_MAX_LINES} lines or {DREAM_LISTING_MAX_MB} MB "
                     "(AGENTHOST_DREAM_LISTING_MAX_LINES)")
    else:
        return json.dumps(s)
    if s.get("redacted"):
        text += f"; {plural(s['redacted'], 'credential')} replaced by [REDACTED]"
    return text


def snapshot_tar(root: Path, f):
    """The snapshot's files as a tar in `f`: plain files and folders, root's, readable by everyone."""
    with tarfile.open(fileobj=f, mode="w") as t:
        for p in sorted(root.rglob("*")):
            info = tarfile.TarInfo(p.relative_to(root).as_posix())
            info.mtime = int(p.stat().st_mtime)
            if p.is_dir():
                info.type, info.mode = tarfile.DIRTYPE, 0o755
                t.addfile(info)
            elif p.is_file():
                info.size, info.mode = p.stat().st_size, 0o644
                with p.open("rb") as src:
                    t.addfile(info, src)


SNAPSHOT_SCRIPT = 'set -eu; tar -x --no-same-owner -f "$TARBALL" -C "$SNAPSHOT"'


def snapshot_write(n: str, root: Path):
    """Put the snapshot's files on the agent's snapshot volume, made new for this dream, in a one-shot
    container (volume_job). No agent container mounts that volume."""
    snapshot_remove(n)
    with tempfile.TemporaryFile() as f:
        snapshot_tar(root, f)
        size = f.tell()
        f.seek(0)
        volume_job(n, "snapshot", svname(n), "/snapshot", SNAPSHOT_SCRIPT,
                   {"SNAPSHOT": "/snapshot", "TARBALL": "/tmp/snapshot.tar"}, f, size)


def snapshot_remove(n: str):
    try:
        dk.volumes.get(svname(n)).remove(force=True)
    except NotFound:
        pass
