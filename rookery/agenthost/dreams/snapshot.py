# SPDX-License-Identifier: AGPL-3.0-only
"""The snapshot: what every source shares (Source, SourceFiles), the home listing, and the snapshot's volume. The
other sources are their roles' (each role's SOURCES); bedtime.py lists them all, in order (SNAPSHOT_SOURCES)."""
import json
import re
import tarfile
import tempfile
from datetime import datetime, timezone
from pathlib import Path
from typing import Callable, NamedTuple

from docker.errors import NotFound

from agenthost.config import DREAM_LISTING_MAX_LINES, DREAM_LISTING_MAX_MB, LABEL, PREFIX
from agenthost.fleet import build, container, dk, svname, vname, volume_job
from agenthost.state import credentials, scrub, state


# --- The snapshot: static files, made by AgentHost, on a volume of its own ------
class Source(NamedTuple):
    """One of the snapshot's sources. `read(n, d, root)` writes its files under the snapshot's root, in a folder
    named after it, and returns what it found, for the manifest; a `required` one that fails fails the dream.
    `text(found)` is bedtime.md's line for what it found, `props(found)` its lines in bedtime.md's properties,
    and `cap()` the most it may hold, as the help page says it."""
    name: str
    read: Callable[[str, dict, Path], dict]
    required: bool
    text: Callable[[dict], str]
    props: Callable[[dict], list[str]]
    cap: Callable[[], str]


# Every source but the first (the model calls) may fail without failing the dream: it is recorded as failed (its
# files are removed), and the dream carries on. Each reads with the agent's own credentials only (its own board
# account's token, its own forge user's token, its own home volume), so a Dreamer can never see anything the agent
# couldn't, and makes read calls only. Each writes static JSON or text of fields chosen by its role, never an answer
# as it came, so no URL token or live handle comes along, with every credential AgentHost holds for the agent
# replaced by [REDACTED], and at most its cap.
FILE_PART = re.compile(r"[^A-Za-z0-9._-]")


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


def size_text(b: int) -> str:
    return f"{b / 2**20:.1f} MB" if b >= 2**20 else f"{b / 2**10:.1f} KB" if b >= 2**10 else f"{b} bytes"


def plural(k: int, what: str) -> str:
    return f"{k} {what}{'' if k == 1 else 's'}"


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


def home_text(s: dict) -> str:
    text = f"{plural(s['lines'], 'line')}, {size_text(s['bytes'])}"
    if s["truncated"]:
        text += (f"; truncated at {DREAM_LISTING_MAX_LINES} lines or {DREAM_LISTING_MAX_MB} MB "
                 "(AGENTHOST_DREAM_LISTING_MAX_LINES)")
    return text


HOME = Source("home", snapshot_home, False, home_text,
              lambda s: [f"listing_lines: {s['lines']}"] if "lines" in s else [],
              lambda: f"{DREAM_LISTING_MAX_LINES} lines, {DREAM_LISTING_MAX_MB} MB")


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
