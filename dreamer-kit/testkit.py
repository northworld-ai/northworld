# SPDX-License-Identifier: AGPL-3.0-only
"""testkit: what the Dreamers' tests share. It builds a snapshot like the Rookery's, runs a Dreamer the way
the Rookery does (its own process, its own environment), and stands in for wuji. Never copied into an image."""
import json
import subprocess
import sys
import threading
from contextlib import contextmanager
from http.server import BaseHTTPRequestHandler, HTTPServer
from pathlib import Path

# The image runs `python -I`. A machine that keeps PyYAML in the user's own site-packages (not the image) can't
# see it under -I, so there the tests use -P, which also leaves the script's folder off the path.
ISOLATE = "-I" if subprocess.run([sys.executable, "-I", "-c", "import yaml"], capture_output=True).returncode == 0 else "-P"
LABEL = {"DREAM_AGENT": "joi", "DREAM_FROM": "2026-12-30T00:00:00Z", "DREAM_TO": "2026-12-31T00:00:00Z"}


def tool_use(id, name, input):
    return {"type": "tool_use", "id": id, "name": name, "input": input}


def tool_result(id, text, is_error=False):
    return {"type": "tool_result", "tool_use_id": id, "content": text, "is_error": is_error}


def call(n, said=None, uses=(), results=(), time=None, issue=None, user=None):
    """One model call, as the Rookery writes it (Anthropic's spelling). `uses` are tool calls it made, `results`
    are the tool results it was handed, `said` is its text, `user` is a person's message it was handed."""
    given = [{"role": "user", "content": list(results)}] if results else []
    if user is not None:
        given.append({"role": "user", "content": [{"type": "text", "text": user}]})
    out = ([{"type": "text", "text": said}] if said else []) + list(uses)
    return {"trace_id": f"tr-{n}", "experiment": "anthropic", "request_time": time or f"2026-12-30T{n % 24:02d}:00:00Z",
            "state": "OK", "tags": {"multica.issue": issue} if issue else {}, "metadata": {},
            "spans": [{"name": "messages", "type": "CHAT_MODEL", "status": "STATUS_CODE_OK",
                       "inputs": {"messages": given}, "outputs": {"content": out}, "attributes": {}}]}


def snapshot(root: Path, calls=(), issues=(), pulls=(), listing=None) -> Path:
    """Write a snapshot under `root`. Leave a source out (None or empty) and its files are not written."""
    root.mkdir(parents=True, exist_ok=True)
    (root / "bedtime.md").write_text("# bedtime\n")
    if calls:
        (root / "mlflow").mkdir(exist_ok=True)
        (root / "mlflow" / "traces.jsonl").write_text("".join(json.dumps(c) + "\n" for c in calls))
    if issues:
        (root / "multica").mkdir(exist_ok=True)
        index = []
        for doc in issues:
            (root / "multica" / f"{doc['identifier']}.json").write_text(json.dumps(doc))
            index.append({"issue": doc["identifier"], "title": doc.get("title"), "status": doc.get("status"),
                          "why": doc.get("why", ["assigned"]), "comments": len(doc.get("comments", [])),
                          "file": f"{doc['identifier']}.json"})
        (root / "multica" / "index.json").write_text(json.dumps({"agent": "joi", "issues": index}))
    if pulls:
        (root / "forgejo").mkdir(exist_ok=True)
        index = []
        for doc in pulls:
            name = f"{doc['number']}.json"
            (root / "forgejo" / name).write_text(json.dumps(doc))
            index.append({"pull": f"{doc['repository']}#{doc['number']}", "title": doc.get("title"),
                          "state": doc.get("state"), "merged": bool(doc.get("merged")),
                          "commits": len(doc.get("commits", [])), "reviews": len(doc.get("reviews", [])),
                          "review_comments": 0, "comments": len(doc.get("comments", [])), "file": name})
        (root / "forgejo" / "index.json").write_text(json.dumps({"agent": "joi", "pulls": index}))
    if listing:
        (root / "home").mkdir(exist_ok=True)
        (root / "home" / "listing.txt").write_text("\n".join(listing) + "\n")
    return root


def run_dreamer(folder: Path, script: str, snap: Path, out: Path, env: dict | None = None, label: dict | None = None):
    """Run `python -I <script>` in `folder` as the Rookery would: only the environment given, SNAPSHOT and OUT
    pointing at scratch folders. Returns (exit code, stderr, text of /out/dream.md or None)."""
    out.mkdir(parents=True, exist_ok=True)
    home = {"HOME": str(Path.home())} if ISOLATE == "-P" else {}
    full = {"PATH": "/usr/bin:/bin", **home, "SNAPSHOT": str(snap), "OUT": str(out), **(label or LABEL), **(env or {})}
    done = subprocess.run([sys.executable, ISOLATE, str(folder / script)], env=full, capture_output=True, text=True,
                          cwd=out)
    f = out / "dream.md"
    return done.returncode, done.stderr, f.read_text() if f.is_file() else None


@contextmanager
def fake_wuji(reply):
    """A stand-in for wuji's chat route. `reply(body, token)` returns the model's text, or an int HTTP status
    to answer with an error. Yields (url, calls) where `calls` collects each request's body and token."""
    calls = []

    class H(BaseHTTPRequestHandler):
        def do_POST(self):
            body = json.loads(self.rfile.read(int(self.headers["Content-Length"])))
            token = self.headers.get("Authorization", "").removeprefix("Bearer ")
            calls.append({"body": body, "token": token, "path": self.path})
            r = reply(body, token)
            if isinstance(r, int):
                self.send_response(r)
                self.end_headers()
                self.wfile.write(b"no")
                return
            data = json.dumps({"choices": [{"message": {"content": r}}]}).encode()
            self.send_response(200)
            self.send_header("Content-Length", str(len(data)))
            self.end_headers()
            self.wfile.write(data)

        def log_message(self, *a):
            pass

    server = HTTPServer(("127.0.0.1", 0), H)
    threading.Thread(target=server.serve_forever, args=(0.01,), daemon=True).start()
    try:
        yield f"http://127.0.0.1:{server.server_port}", calls
    finally:
        server.shutdown()
        server.server_close()
