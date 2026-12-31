# SPDX-License-Identifier: AGPL-3.0-only
"""dreamlib: the small shared part of the Dreamers that write items (blunders, ledger, habits, ...).

This file is the one source. `dreamer-kit/sync.py` copies it into each Dreamer's folder, because a Dreamer's
image is built from its own folder and nothing else. Never edit a copy: `sync.py --check` fails if one differs.

What it does, and nothing more:
  * Settings: reads config.yaml (and other files in the Dreamer's folder) and compose environment values.
    There are no defaults. A missing or wrong setting raises SettingError, naming the key, and the Dreamer
    exits non-zero, so the dream records `failed`.
  * Snapshot: reads the snapshot the Rookery wrote (traces, Multica, Forgejo, home listing).
  * tool_events: pairs each tool call with its result, using the harness descriptions in harnesses.yaml.
  * Item and Dream: the item format from PRAX-126, written out as Markdown.
  * ask_model: one chat call to wuji, for the Dreamers that have `model: true`.

It has no wording of its own. The words of a dream (claims, the story) are templates in config.yaml.
"""
import hashlib
import json
import os
import re
import sys
import time
import urllib.error
import urllib.request
from dataclasses import dataclass, field
from pathlib import Path

import yaml

OUTPUT_LIMIT = 256 * 1024  # the most the Rookery takes from a Dreamer: its contract, not a setting here
SOURCES = ("mlflow", "multica", "forgejo", "home")  # the snapshot's sources: the Rookery's contract too
CONTROL = re.compile(r"[\x00-\x08\x0b\x0c\x0e-\x1f\x7f]")


class SettingError(Exception):
    """A setting is missing or wrong. The message names it."""


# --------------------------------------------------------------------------------------------- settings
_KINDS = {
    "str": lambda v: isinstance(v, str) and v.strip() != "",
    "int": lambda v: isinstance(v, int) and not isinstance(v, bool),
    "float": lambda v: isinstance(v, (int, float)) and not isinstance(v, bool),
    "bool": lambda v: isinstance(v, bool),
    "list": lambda v: isinstance(v, list),
    "dict": lambda v: isinstance(v, dict),
    "strs": lambda v: isinstance(v, list) and all(isinstance(x, str) and x != "" for x in v),
}


def _check(where: str, value, kind: str, lo=None, hi=None):
    if kind not in _KINDS:
        raise SettingError(f"{where}: dreamlib has no setting kind {kind!r}")
    if not _KINDS[kind](value):
        raise SettingError(f"{where}: must be {kind}, not {value!r}")
    if lo is not None and value < lo:
        raise SettingError(f"{where}: must be at least {lo}, not {value!r}")
    if hi is not None and value > hi:
        raise SettingError(f"{where}: must be at most {hi}, not {value!r}")
    return value


class Settings:
    """Everything a Dreamer is set by: config.yaml, the other files in its folder, and its compose
    environment. Each read is remembered, so `digest()` covers what the run used."""

    def __init__(self, folder: Path, env, name: str):
        self.folder, self.env_values, self.name = Path(folder), env, name
        self.files: dict[str, str] = {}
        self.env_used: dict[str, str] = {}
        self.config = self.yaml("config.yaml")
        if not isinstance(self.config, dict):
            raise SettingError("config.yaml: must hold a map of settings")

    def text(self, filename: str) -> str:
        """A file in the Dreamer's folder (prompt.md, ...), recorded for the digest."""
        try:
            raw = (self.folder / filename).read_text(encoding="utf-8")
        except OSError as e:
            raise SettingError(f"{filename}: cannot read it ({e.strerror or e})") from None
        self.files[filename] = hashlib.sha256(raw.encode()).hexdigest()
        return raw

    def file_digest(self, filename: str) -> str:
        """A short digest of a file I have read (a prompt), for `by: model:<model>@<digest>`."""
        if filename not in self.files:
            self.text(filename)
        return "sha256:" + self.files[filename][:12]

    def yaml(self, filename: str):
        try:
            return yaml.safe_load(self.text(filename))
        except yaml.YAMLError as e:
            raise SettingError(f"{filename}: not valid YAML ({str(e).splitlines()[0]})") from None

    def get(self, path: str, kind: str, lo=None, hi=None):
        """A setting in config.yaml, by its dotted path (`rules.retry.min`)."""
        value = self.config
        for part in path.split("."):
            if not isinstance(value, dict) or part not in value:
                raise SettingError(f"config.yaml {path}: missing")
            value = value[part]
        return _check(f"config.yaml {path}", value, kind, lo, hi)

    def env(self, name: str, kind: str = "str", lo=None, hi=None):
        """A value from the compose environment. `kind` is str, int, float or bool (true/false)."""
        raw = self.env_values.get(name)
        if raw is None or raw.strip() == "":
            raise SettingError(f"env {name}: missing (set it in compose.yaml)")
        self.env_used[name] = raw
        try:
            value = {"str": str, "int": int, "float": float,
                     "bool": lambda s: {"true": True, "false": False}[s.strip().lower()]}[kind](raw)
        except (KeyError, ValueError):
            raise SettingError(f"env {name}: must be {kind}, not {raw!r}") from None
        return _check(f"env {name}", value, kind, lo, hi)

    def patterns(self, path: str) -> list[re.Pattern]:
        """A list of regular expressions in config.yaml, compiled. A bad one names its place in the list."""
        out = []
        for i, p in enumerate(self.get(path, "strs")):
            try:
                out.append(re.compile(p))
            except re.error as e:
                raise SettingError(f"config.yaml {path}[{i}]: not a regular expression ({e})") from None
        return out

    def digest(self) -> str:
        """sha256 of every setting this run could have used: all of config.yaml, each other file it read,
        and each environment value it read."""
        blob = json.dumps({"config": self.config, "files": self.files, "env": self.env_used}, sort_keys=True,
                          ensure_ascii=False, default=str)
        return "sha256:" + hashlib.sha256(blob.encode()).hexdigest()


def say(template: str, **words) -> str:
    """Fill a template from config.yaml. A word the template needs and isn't given is a SettingError."""
    try:
        return template.format(**words)
    except (KeyError, IndexError, ValueError) as e:
        raise SettingError(f"template {template!r}: cannot fill it ({e!r}; given {sorted(words)})") from None


# --------------------------------------------------------------------------------------------- snapshot
def walk(v):
    """Every dict inside `v`, depth first, in order."""
    stack = [v]
    while stack:
        x = stack.pop()
        if isinstance(x, dict):
            yield x
            stack.extend(reversed(list(x.values())))
        elif isinstance(x, list):
            stack.extend(reversed(x))


def clean(text: str, n: int) -> str:
    """One line, no control characters, at most n characters (an ellipsis marks a cut)."""
    text = " ".join(CONTROL.sub(" ", str(text)).split())
    return text if len(text) <= n else text[: max(0, n - 1)] + "…"


def text_of(v, n: int) -> str:
    """The words in a message's content (a string, or blocks with text/output/content), at most n characters."""
    if isinstance(v, str):
        return clean(v, n)
    parts = []
    for d in walk(v):
        for k in ("text", "output", "content"):
            if isinstance(d.get(k), str):
                parts.append(d[k])
        if sum(map(len, parts)) > n:
            break
    return clean(" ".join(parts), n)


class Snapshot:
    """The read-only snapshot at /snapshot. Any source can be missing: say so in `sources()`, and carry on."""

    def __init__(self, path: Path):
        self.path = Path(path)
        self.unread = 0  # lines of traces.jsonl that could not be read

    def sources(self) -> dict:
        have = {"mlflow": (self.path / "mlflow" / "traces.jsonl").is_file(),
                "multica": (self.path / "multica" / "index.json").is_file(),
                "forgejo": (self.path / "forgejo" / "index.json").is_file(),
                "home": (self.path / "home" / "listing.txt").is_file()}
        return {k: "ok" if have[k] else "missing" for k in SOURCES}

    def calls(self):
        """The agent's model calls, oldest first. Lines that are not a call (or are an error) are counted in
        `self.unread` and skipped."""
        f = self.path / "mlflow" / "traces.jsonl"
        if not f.is_file():
            return
        with f.open(encoding="utf-8", errors="replace") as lines:
            for line in lines:
                try:
                    call = json.loads(line)
                except ValueError:
                    self.unread += 1
                    continue
                if not isinstance(call, dict) or "error" in call:
                    self.unread += 1
                    continue
                yield call

    def _json(self, *parts):
        try:
            return json.loads(self.path.joinpath(*parts).read_text(encoding="utf-8"))
        except (OSError, ValueError):
            return None

    def issue_index(self) -> list[dict]:
        data = self._json("multica", "index.json")
        items = data.get("issues") if isinstance(data, dict) else None
        return [x for x in items or [] if isinstance(x, dict) and "error" not in x]

    def issues(self):
        """Each Multica issue file, with its comments: the documents `multica/index.json` points to."""
        for entry in self.issue_index():
            doc = self._json("multica", entry["file"]) if isinstance(entry.get("file"), str) else None
            if isinstance(doc, dict):
                yield doc

    def pull_index(self) -> list[dict]:
        data = self._json("forgejo", "index.json")
        items = data.get("pulls") if isinstance(data, dict) else None
        return [x for x in items or [] if isinstance(x, dict) and "error" not in x]

    def pulls(self):
        """Each Forgejo PR file: the documents `forgejo/index.json` points to."""
        for entry in self.pull_index():
            doc = self._json("forgejo", entry["file"]) if isinstance(entry.get("file"), str) else None
            if isinstance(doc, dict):
                yield doc

    def listing(self) -> list[str]:
        try:
            return (self.path / "home" / "listing.txt").read_text(encoding="utf-8", errors="replace").splitlines()
        except OSError:
            return []


# ---------------------------------------------------------------------------------------- tool events
@dataclass
class ToolEvent:
    seq: int                 # the order the calls were made in
    id: str                  # the harness's id for the call
    tool: str                # the tool's name as the harness reported it
    input: object            # a dict, or the string the harness gave
    command: str | None      # the command line, for a shell tool
    result: str | None       # the result's text, cut to max_text; None when no later call carried it
    is_error: bool           # the harness marked the result as an error
    exit_code: int | None    # read from the result's text with the patterns in harnesses.yaml
    trace_id: str | None     # the model call that made the tool call
    at: str | None           # that call's request_time
    tags: dict = field(default_factory=dict)  # that call's tags (the trace's, e.g. which issue it was for)


def _path(d, dotted: str):
    for part in dotted.split("."):
        if not isinstance(d, dict):
            return None
        d = d.get(part)
    return d


def _matches(d: dict, where: dict) -> bool:
    return all(_path(d, k) == v for k, v in where.items())


def _flatten(v, n: int) -> str:
    """A tool result's text: the string, or the text of its blocks. Keeps line breaks, cut to n characters."""
    if isinstance(v, str):
        text = v
    else:
        text = "\n".join(str(d[k]) for d in walk(v) for k in ("text", "output", "content") if isinstance(d.get(k), str))
    text = CONTROL.sub(" ", text)
    return text if len(text) <= n else text[: max(0, n - 1)] + "…"


def tool_events(snapshot: Snapshot, harnesses: dict, max_text: int) -> list[ToolEvent]:
    """Every tool call in the snapshot's model calls, with its result. Calls are read from a response (outputs);
    a result is read from a later request (inputs), because that is where a harness hands it back. Both repeat
    in every later request, so each id is taken once, and a call's input is filled in from a request that
    holds it whole when the response was streamed in pieces.

    `harnesses` is the parsed harnesses.yaml: how each harness spells a call and a result, how an exit code
    is written in a result's text, and which tools run a shell command (and where the command is)."""
    specs = harnesses["harnesses"]
    exit_patterns = [re.compile(p) for p in harnesses["exit_code"]]
    shell = harnesses["shell"]
    calls: dict[str, ToolEvent] = {}
    results: dict[str, tuple[str, bool]] = {}
    for call in snapshot.calls():
        for span in call.get("spans") or []:
            for side in ("outputs", "inputs"):
                for d in walk(span.get(side)):
                    for spec in specs:
                        c, r = spec["call"], spec["result"]
                        if _matches(d, c["where"]) and isinstance(_path(d, c["id"]), str):
                            cid, given = _path(d, c["id"]), _path(d, c["input"])
                            if isinstance(given, str):
                                try:
                                    given = json.loads(given)
                                except ValueError:
                                    pass
                            ev = calls.get(cid)
                            if ev is None and side == "outputs":
                                calls[cid] = ToolEvent(len(calls), cid, str(_path(d, c["name"]) or ""), given, None,
                                                       None, False, None, call.get("trace_id"),
                                                       call.get("request_time"), call.get("tags") or {})
                            elif ev is not None and ev.input in (None, "", {}) and given not in (None, "", {}):
                                ev.input = given
                        elif side == "inputs" and _matches(d, r["where"]) and isinstance(_path(d, r["call_id"]), str):
                            results.setdefault(_path(d, r["call_id"]),
                                               (_flatten(_path(d, r["content"]), max_text),
                                                _path(d, r["error"]) is True if r.get("error") else False))
    for ev in calls.values():
        if ev.tool in shell["tools"] and isinstance(ev.input, dict):
            cmd = next((ev.input[k] for k in shell["command_keys"] if isinstance(ev.input.get(k), (str, list))), None)
            ev.command = " ".join(map(str, cmd)) if isinstance(cmd, list) else cmd
        if ev.id in results:
            ev.result, ev.is_error = results[ev.id]
            for p in exit_patterns:
                if m := p.search(ev.result):
                    ev.exit_code = int(m.group(1))
                    break
    return sorted(calls.values(), key=lambda e: e.seq)


# ------------------------------------------------------------------------------------------ the dream
_PLAIN = re.compile(r"^[A-Za-z][A-Za-z0-9 ,._/()+'`:#=-]*$")
_PLAIN_FLOW = re.compile(r"^[A-Za-z][A-Za-z0-9 ._/()+'`:#=-]*$")
_YAML_WORDS = {"true", "false", "yes", "no", "on", "off", "null", "y", "n"}


def scalar(v, flow: bool = False) -> str:
    """A value as a YAML scalar: plain when that is safe and reads well, a JSON string otherwise."""
    if v is None:
        return "null"
    if isinstance(v, bool):
        return "true" if v else "false"
    if isinstance(v, (int, float)):
        return json.dumps(v)
    s = str(v)
    plain = _PLAIN_FLOW if flow else _PLAIN
    if (plain.match(s) and s == s.strip() and s.lower() not in _YAML_WORDS and ": " not in s and " #" not in s
            and not s.endswith(":")):
        return s
    return json.dumps(s, ensure_ascii=False)


def listed(xs) -> str:
    return "[" + ", ".join(scalar(x, flow=True) for x in xs) + "]"


def mapped(m: dict) -> str:
    """A map of plain values as a one-line YAML map: `{Bash: 12, Read: 3}`. Keys keep their order."""
    return "{" + ", ".join(f"{scalar(k, flow=True)}: {scalar(v, flow=True)}" for k, v in m.items()) + "}"


def by_rule(rule_id: str) -> str:
    return f"rule:{rule_id}"


def by_model(model: str, prompt_digest: str) -> str:
    return f"model:{model}@{prompt_digest}"


def by_classifier(name: str, version: str) -> str:
    return f"classifier:{name}@{version}"


@dataclass
class Item:
    """One claim. `kind` is `<dreamer>/<sub-kind>`. `by` says what produced it (by_rule, by_model or
    by_classifier). `confidence` is only for a model or a classifier. `extra` holds the fields this Dreamer adds."""
    claim: str
    kind: str
    by: str
    severity: str
    tags: list = field(default_factory=list)
    evidence: list = field(default_factory=list)
    confidence: float | None = None
    extra: dict = field(default_factory=dict)


class Dream:
    """A Dreamer's output: front matter, the items, and a story."""

    def __init__(self, name: str, settings: Settings, agent: str, frm: str, to: str, sources: dict, front: dict | None = None):
        self.name, self.settings, self.agent, self.frm, self.to = name, settings, agent, frm, to
        self.sources, self.front, self.items = sources, front or {}, []
        self.severities = settings.get("severities", "strs")
        self.evidence_kinds = settings.get("evidence_kinds", "strs")

    def add(self, item: Item) -> Item:
        """Check an item against the format and the config's lists, then keep it."""
        if not item.claim or "\n" in item.claim:
            raise ValueError(f"an item's claim must be one line: {item.claim!r}")
        if not item.kind.startswith(self.name + "/"):
            raise ValueError(f"kind {item.kind!r} must start with {self.name}/")
        if not re.match(r"^(rule|model|classifier):\S+$", item.by):
            raise ValueError(f"by {item.by!r} must say rule:, model: or classifier:")
        if item.severity not in self.severities:
            raise ValueError(f"severity {item.severity!r} is not one of config.yaml severities {self.severities}")
        if (item.confidence is not None) != (not item.by.startswith("rule:")):
            raise ValueError(f"{item.kind}: confidence goes on items made by a model or classifier, and only those")
        if item.confidence is not None and not 0 <= item.confidence <= 1:
            raise ValueError(f"confidence {item.confidence!r} must be between 0 and 1")
        for e in item.evidence:
            if e.split(":", 1)[0] not in self.evidence_kinds:
                raise ValueError(f"evidence {e!r} must start with one of config.yaml evidence_kinds {self.evidence_kinds}")
        self.items.append(item)
        return item

    def render(self, story: str) -> str:
        head = [("dreamer", self.name), ("agent", self.agent),
                ("window", "{from: " + scalar(self.frm, True) + ", to: " + scalar(self.to, True) + "}"),
                ("config", self.settings.digest()),
                ("sources", "{" + ", ".join(f"{k}: {v}" for k, v in self.sources.items()) + "}"),
                ("items", str(len(self.items)))]
        lines = ["---"]
        lines += [f"{k}: {v if k in ('window', 'sources', 'config', 'items') else scalar(v)}" for k, v in head]
        lines += [f"{k}: {scalar(v) if not isinstance(v, list) else listed(v)}" for k, v in self.front.items()]
        lines += ["---", ""]
        for it in self.items:
            lines += [f"- claim: {scalar(it.claim)}", f"  kind: {it.kind}", f"  by: {scalar(it.by)}",
                      f"  severity: {it.severity}"]
            if it.confidence is not None:
                lines.append(f"  confidence: {round(it.confidence, 2)}")
            lines += [f"  tags: {listed(it.tags)}", f"  evidence: {listed(it.evidence)}"]
            lines += [f"  {k}: {listed(v) if isinstance(v, list) else mapped(v) if isinstance(v, dict) else scalar(v)}"
                      for k, v in it.extra.items()]
        text = "\n".join(lines) + ("\n" if self.items else "") + "\n" + story.strip() + "\n"
        if len(text.encode()) > OUTPUT_LIMIT:
            raise ValueError(f"the dream is {len(text.encode())} bytes: more than the Rookery's {OUTPUT_LIMIT}")
        return text


def parse_dream(text: str) -> tuple[dict, list[dict], str]:
    """Read a dream back: (front matter, items, story). What the organizer does, and what the tests check."""
    m = re.match(r"^---\n(.*?)\n---\n(.*)$", text, re.S)
    if not m:
        raise ValueError("no front matter")
    front = yaml.safe_load(m.group(1))
    rest = m.group(2)
    cut = re.search(r"^## ", rest, re.M)
    items_text, story = (rest[: cut.start()], rest[cut.start():]) if cut else (rest, "")
    items = yaml.safe_load(items_text) or []
    return front, items, story


# ------------------------------------------------------------------------------------------- the model
def untrusted(text: str, tag: str) -> str:
    """The snapshot text in a block it can't close: the closing tag, and the opening one, are replaced."""
    text = re.sub(rf"</?\s*{re.escape(tag)}\s*>", f"[{tag} tag]", text, flags=re.I)
    return f"<{tag}>\n{text}\n</{tag}>"


def ask_model(url: str, token: str, model: str, system: str, user: str, timeout: float, tries: int,
              wait: float) -> str:
    """One chat completion on wuji's OpenAI-compatible route, with the Dreamer's own token. A failure that may
    pass (wuji or the provider busy, the connection dropped) is tried again, `tries` times in all, `wait` s apart."""
    body = json.dumps({"model": model, "stream": False,
                       "messages": [{"role": "system", "content": system}, {"role": "user", "content": user}]}).encode()
    why = ""
    for attempt in range(1, tries + 1):
        req = urllib.request.Request(f"{url.rstrip('/')}/gateway/openai/v1/chat/completions", data=body, method="POST",
                                     headers={"Content-Type": "application/json", "Authorization": f"Bearer {token}"})
        try:
            with urllib.request.urlopen(req, timeout=timeout) as r:
                answer = json.loads(r.read())
            text = answer["choices"][0]["message"]["content"]
            if not isinstance(text, str) or not text.strip():
                raise RuntimeError("the model wrote nothing")
            return text.replace(token, "[secret]")
        except urllib.error.HTTPError as e:
            why = f"wuji answered {e.code}: {e.read()[:300].decode(errors='replace')}"
            if e.code < 500 and e.code != 429:
                raise RuntimeError(why) from None
        except (urllib.error.URLError, OSError, ValueError, KeyError, IndexError, TypeError) as e:
            why = f"cannot use wuji's answer at {url}: {getattr(e, 'reason', e)!r}"
        if attempt < tries:
            print(f"model: {why}; trying again", file=sys.stderr)
            time.sleep(wait)
    raise RuntimeError(why)


def json_reply(text: str):
    """The JSON in a model's reply, which may sit in a code fence or have a line of talk around it."""
    text = text.strip()
    if m := re.search(r"```(?:json)?\s*(.*?)```", text, re.S):
        text = m.group(1).strip()
    for opener, closer in sorted((("{", "}"), ("[", "]")), key=lambda p: text.find(p[0]) if p[0] in text else len(text)):
        a, b = text.find(opener), text.rfind(closer)
        if a != -1 and b > a:
            try:
                return json.loads(text[a: b + 1])
            except ValueError:
                continue
    raise ValueError("the model's reply holds no JSON")


# ------------------------------------------------------------------------------------------- the run
@dataclass
class Context:
    name: str
    settings: Settings
    snapshot: Snapshot
    agent: str
    frm: str
    to: str

    def dream(self, front: dict | None = None) -> Dream:
        return Dream(self.name, self.settings, self.agent, self.frm, self.to, self.snapshot.sources(), front)

    def wuji(self) -> tuple[str, str]:
        """WUJI_URL and WUJI_TOKEN: the Rookery gives them to a Dreamer with `x-dreamer.model: true`, and only it."""
        url, token = self.settings.env_values.get("WUJI_URL", ""), self.settings.env_values.get("WUJI_TOKEN", "")
        if not url or not token:
            raise SettingError("env WUJI_URL and WUJI_TOKEN: missing (the Rookery gives them to a Dreamer with "
                               "x-dreamer.model: true)")
        return url, token


def run(name: str, folder: Path, build) -> int:
    """Run a Dreamer. `build(ctx)` returns the text to write to /out/dream.md, or None to write nothing.
    Exit codes: 0 done (or nothing to write), 1 the Dreamer could not finish, 2 a setting is missing or wrong."""
    env = os.environ
    try:
        settings = Settings(folder, env, name)
        label = re.compile(settings.get("label_pattern", "str"))
        values = {k: env.get(k, "") for k in ("DREAM_AGENT", "DREAM_FROM", "DREAM_TO")}
        for k, v in values.items():
            if not label.fullmatch(v):
                raise SettingError(f"env {k}: {v!r} does not match config.yaml label_pattern")
        ctx = Context(name, settings, Snapshot(Path(env.get("SNAPSHOT", "/snapshot"))),
                      values["DREAM_AGENT"], values["DREAM_FROM"], values["DREAM_TO"])
        text = build(ctx)
    except SettingError as e:
        print(f"{name}: setting {e}", file=sys.stderr)
        return 2
    except (RuntimeError, ValueError) as e:
        print(f"{name}: {e}", file=sys.stderr)
        return 1
    if text is None:
        print(f"{name}: nothing to write", file=sys.stderr)
        return 0
    (Path(env.get("OUT", "/out")) / "dream.md").write_text(text, encoding="utf-8")
    return 0
