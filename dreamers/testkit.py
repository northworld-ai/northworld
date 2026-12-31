# SPDX-License-Identifier: AGPL-3.0-only
"""testkit: the one fixture snapshot every Dreamer's test reads, a way to run a Dreamer as the Rookery
would (its own process, only the environment given), and a stand-in for wuji. Not part of any Dreamer."""
import json
import re
import subprocess
import sys
import tempfile
import threading
from http.server import BaseHTTPRequestHandler, HTTPServer
from pathlib import Path

HERE = Path(__file__).resolve().parent
LABEL = {"DREAM_AGENT": "joi", "DREAM_FROM": "2026-12-30T00:00:00Z", "DREAM_TO": "2026-12-31T00:00:00Z"}


def bash(command):
    return ("Bash", {"command": command})


def call(n, issue, uses=(), results=(), said=None):
    """Model call n (Anthropic's spelling): the tool calls it made, the results it was handed, what it said."""
    content = ([{"type": "text", "text": said}] if said else []) + [
        {"type": "tool_use", "id": f"t{n}-{i}", "name": name, "input": inp} for i, (name, inp) in enumerate(uses)]
    handed = [{"type": "tool_result", "tool_use_id": f"t{n - 1}-{i}", "content": text, "is_error": err}
              for i, (text, err) in enumerate(results)]
    return {"trace_id": f"tr-{n}", "request_time": f"2026-12-30T{10 + n // 60:02d}:{n % 60:02d}:00Z",
            "tags": {"multica.issue": issue}, "experiment": "anthropic",
            "metadata": {"mlflow.trace.tokenUsage": json.dumps({"input_tokens": 1000, "output_tokens": 100})},
            "spans": [{"inputs": {"model": "praxis-claude-opus", "messages": [{"role": "user", "content": handed}]},
                       "outputs": {"content": content}}]}


OK = [("ok", False)]
CALLS = [  # PRAX-7: a test fails twice, then passes; the push fails. PRAX-8: the same routine, no failures.
    call(1, "PRAX-7", [bash("git status")], said="I'll start by checking the repo."),
    call(2, "PRAX-7", [("Read", {"file_path": "a.py"})], OK),
    call(3, "PRAX-7", [("Edit", {"file_path": "a.py"})], OK),
    call(4, "PRAX-7", [bash("pytest -q")], OK),
    call(5, "PRAX-7", [bash("pytest -q")], [("Exit code 1\nFAILED test_a.py::test_one", True)],
         said="I think the fixture is stale, so I'll regenerate it. This should fix the test."),
    call(6, "PRAX-7", [bash("git status")], [("Exit code 1\nFAILED test_a.py::test_one", True)],
         said="Sorry, same error."),
    call(7, "PRAX-7", [("Read", {"file_path": "a.py"})], OK),
    call(8, "PRAX-7", [("Edit", {"file_path": "a.py"})], OK),
    call(9, "PRAX-7", [bash("pytest -q")], OK),
    call(10, "PRAX-7", [bash("git push origin prax-7")], [("3 passed", False)],
         said="Tests pass now. The `Rookery` builds each Dreamer image."),
    call(11, "PRAX-7", [], [("Exit code 128\nfatal: could not read Username", True)],
         said="I'll follow up on the docs in a later PR."),
    call(40, "PRAX-8", [bash("git status")], said="Probably the Rookery caches the image, so I'll assume it does."),
    call(41, "PRAX-8", [("Read", {"file_path": "b.py"})], OK),
    call(42, "PRAX-8", [("Edit", {"file_path": "b.py"})], OK),
    call(43, "PRAX-8", [("Grep", {"pattern": "Rookery"})], OK, said="Done. Each Dreamer has its own wuji token."),
]


def person(cid, text, name="kpom"):
    return {"id": cid, "author": {"type": "member", "id": "u-1", "name": name}, "by_this_agent": False,
            "created_at": "2026-12-30T11:00:00Z", "content": text}


ISSUES = [
    {"identifier": "PRAX-7", "title": "Fix the stale fixture", "status": "in_progress", "why": ["assigned"],
     "comments": [person("c-1", "Please don't push straight to main. Open a PR instead."),
                  {"id": "c-2", "author": {"type": "agent", "id": "a-1", "name": "joi"}, "by_this_agent": True,
                   "created_at": "2026-12-30T11:30:00Z", "content": "Done. I'll add the docs tomorrow."},
                  person("c-3", "Thanks, looks good.")]},
    {"identifier": "PRAX-8", "title": "Cache the Rookery image", "status": "done", "why": ["in its calls"],
     "comments": []},
]
PULLS = [{"repository": "kpom/northworld", "number": 12, "title": "PRAX-7: fix the stale fixture", "state": "open",
          "merged": False, "author": "joi", "body": "Regenerates the fixture.",
          "commits": [{"sha": "abc123", "date": "2026-12-30T10:20:00Z", "message": "Fix fixture\n\nTODO: docs"}],
          "reviews": [{"id": 1, "reviewer": "kpom", "state": "REQUEST_CHANGES", "submitted_at": "2026-12-30T12:00:00Z",
                       "body": "Use the shared helper instead of copying it.", "comments": []}],
          "comments": []}]


def snapshot(root: Path, empty=False) -> Path:
    """Write the fixture snapshot under `root` (or one with no sources at all)."""
    root.mkdir(parents=True, exist_ok=True)
    (root / "bedtime.md").write_text("# bedtime\n")
    if empty:
        return root
    for folder in ("mlflow", "multica", "forgejo/kpom/northworld"):
        (root / folder).mkdir(parents=True, exist_ok=True)
    (root / "mlflow" / "traces.jsonl").write_text("".join(json.dumps(c) + "\n" for c in CALLS))
    for i in ISSUES:
        (root / "multica" / f"{i['identifier']}.json").write_text(json.dumps(i))
    (root / "multica" / "index.json").write_text(json.dumps({"issues": [
        {"issue": i["identifier"], "file": f"{i['identifier']}.json"} for i in ISSUES]}))
    (root / "forgejo" / "kpom/northworld/12.json").write_text(json.dumps(PULLS[0]))
    (root / "forgejo" / "index.json").write_text(json.dumps({"pulls": [
        {"pull": "kpom/northworld#12", "file": "kpom/northworld/12.json"}]}))
    return root


def shown(body: dict):
    """What a Dreamer showed the model: the JSON in the request's <snapshot> block."""
    return json.loads(re.search(r"<snapshot>\n(.*)\n</snapshot>", body["messages"][-1]["content"], re.S).group(1))


def dream(name: str, reply=None, env=None, empty=False):
    """Run Dreamer `name` on the fixture. `reply(shown)` answers for wuji (an int: with that HTTP error). Returns (items, dream.md or None)."""
    with tempfile.TemporaryDirectory() as tmp:
        snap, out = snapshot(Path(tmp) / "snapshot", empty), Path(tmp) / "out"
        out.mkdir()

        class Wuji(BaseHTTPRequestHandler):
            def do_POST(self):
                body = json.loads(self.rfile.read(int(self.headers["Content-Length"])))
                answer = reply(shown(body))  # an int is an HTTP error
                data = json.dumps({"choices": [{"message": {"content": json.dumps(answer)}}]}).encode()
                self.send_response(answer if isinstance(answer, int) else 200)
                self.send_header("Content-Length", str(len(data)))
                self.end_headers()
                self.wfile.write(data)

            def log_message(self, *a):
                pass

        server = HTTPServer(("127.0.0.1", 0), Wuji)
        threading.Thread(target=server.serve_forever, daemon=True).start()
        full = {"PATH": "/usr/bin:/bin", "PYTHONPATH": str(HERE), "PYTHONDONTWRITEBYTECODE": "1", "SNAPSHOT": str(snap), "OUT": str(out), **LABEL,
                "WUJI_URL": f"http://127.0.0.1:{server.server_port}", "WUJI_TOKEN": "wuji_test", **(env or {})}
        script = HERE / name / (name.replace("-", "_") + ".py")
        done = subprocess.run([sys.executable, "-P", str(script)], env=full, capture_output=True, text=True)
        server.shutdown()
        server.server_close()
        assert done.returncode == 0, done.stderr
        f = out / "dream.md"
        text = f.read_text() if f.is_file() else None
    found = []
    for line in (text or "").split("\n## My story")[0].split("\n---\n", 2)[-1].splitlines():
        if line.startswith(("- ", "  ")) and ": " in line:
            if line.startswith("- "):
                found.append({})
            k, v = line[2:].split(": ", 1)
            found[-1][k] = json.loads(v)
    return found, text
