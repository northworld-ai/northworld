# SPDX-License-Identifier: AGPL-3.0-only
"""The provider table (providers.toml): its one loader and its checks.

The table is TOML, restricted to what a shell can read with awk: `schema = 1`,
`[harness.NAME]` and `[provider.NAME]` sections, and one `key = "string"` per
line. Python 3.11 or later (tomllib); standard library only, so the Rookery's
image carries this file (and rules.py) as it is.

Two ways to read it:
  strict   `load(path)` parses it twice, with a line reader of its own and with
           tomllib, and refuses a file where the two disagree, so no consumer can
           see a different table from another. `problems(table)` lists every
           problem (empty when valid). The wizard's table check (providers.py
           check) and render.py use this.
  lenient  `read(path)` with tomllib alone, then `usable(table, where)` raises
           TableError at the first thing the Rookery can't use. Extra keys are
           fine, and a harness no provider enables is allowed. The Rookery
           (rookery/agenthost/harnesses.py) uses this, `public(table, where)`
           for the heartbeat's list of providers, and `secrets(table, where)`
           for which secret it gives which agents.

`wuji_problems(table, wuji)` checks the table against wuji's wuji.toml: every
`wuji_connection` is a connection there, and the provider's secret is the key
that connection reads. `providers(table)` and `harnesses(table)` give the
sections in file order.
"""
import importlib.util
import re
import sys
import tomllib
from pathlib import Path


def _rules():
    """rules.py, next to this file: one module however this one was loaded (by path, everywhere)."""
    key = "northworld_rules"
    if key not in sys.modules:
        spec = importlib.util.spec_from_file_location(key, Path(__file__).with_name("rules.py"))
        mod = importlib.util.module_from_spec(spec)
        sys.modules[key] = mod
        spec.loader.exec_module(mod)
    return sys.modules[key]


rules = _rules()

SCHEMA = 1
DEFAULT_FILE = Path(__file__).with_name("providers.toml")
DEFAULT_WUJI = Path(__file__).resolve().parents[1] / "wuji" / "wuji.toml"

NAME = re.compile(r"^[a-z][a-z0-9]*(-[a-z0-9]+)*$")
HELD_BY = ("gateway", "agent")

# Every key: (required, kind). A string is single-line text without a quote or a backslash.
HARNESS_KEYS = {"title": True, "multica_provider": True, "model": True}
PROVIDER_KEYS = {
    "title": True, "harness": True, "secret": True, "held_by": True,
    "prompt": True, "hint": True, "risk": True, "leak": True, "revoke": True,
    "expect": False, "expect_note": False,
    "wuji_connection": False,
}

# One line of the shell-readable subset.
_BLANK = re.compile(r"^\s*(#.*)?$")
_SECTION = re.compile(r"^\[([a-z]+)\.([a-z][a-z0-9-]*)\]\s*(#.*)?$")
_SETTING = re.compile(r'^([a-z_]+) = (?:"([^"\\\x00-\x1f]*)"|(-?[0-9]+))\s*(#.*)?$')


class TableError(Exception):
    pass


def read_lines(text: str) -> dict:
    """The table as a line reader (the one awk and the shell implement) sees it."""
    table: dict = {}
    section = table
    for n, line in enumerate(text.splitlines(), 1):
        if _BLANK.match(line):
            continue
        m = _SECTION.match(line)
        if m:
            kind, name = m.group(1), m.group(2)
            if name in table.setdefault(kind, {}):
                raise TableError(f"line {n}: [{kind}.{name}] appears twice")
            section = table[kind][name] = {}
            continue
        m = _SETTING.match(line)
        if not m:
            raise TableError(f"line {n}: not in the table's subset of TOML (one `key = \"text\"` per line, "
                             f"no quotes or backslashes inside the text): {line.strip()[:60]}")
        key = m.group(1)
        if key in section:
            raise TableError(f"line {n}: {key} is set twice")
        section[key] = m.group(2) if m.group(2) is not None else int(m.group(3))
    return table


def load(path=DEFAULT_FILE) -> dict:
    text = Path(path).read_text(encoding="utf-8")
    try:
        full = tomllib.loads(text)
    except tomllib.TOMLDecodeError as e:
        raise TableError(f"not valid TOML: {e}")
    lines = read_lines(text)
    if full != lines:
        raise TableError("the table reads differently as TOML than line by line; keep to one "
                         "`key = \"text\"` per line under [harness.NAME] and [provider.NAME]")
    return full


def harnesses(table: dict) -> dict:
    return table.get("harness", {})


def providers(table: dict) -> dict:
    return table.get("provider", {})


def problems(table: dict) -> list:
    out: list = []
    bad = out.append
    if table.get("schema") != SCHEMA:
        bad(f"schema must be {SCHEMA}, not {table.get('schema')!r}")
    for k in table:
        if k not in ("schema", "harness", "provider"):
            bad(f"unknown top-level entry: {k}")
    hs, ps = harnesses(table), providers(table)
    if not hs:
        bad("no [harness.NAME] section")
    if not ps:
        bad("no [provider.NAME] section")

    for name, h in hs.items():
        where = f"harness.{name}"
        if not NAME.fullmatch(name):
            bad(f"{where}: the name is lowercase letters, digits and '-'")
        out.extend(_keys(where, h, HARNESS_KEYS))
        if isinstance(h.get("model"), str) and not rules.MODEL_NAME.fullmatch(h["model"]):
            bad(f"{where}: model {h['model']!r} isn't a model name")
        mp = h.get("multica_provider")
        if isinstance(mp, str) and not NAME.fullmatch(mp):
            bad(f"{where}: multica_provider {mp!r} is lowercase letters, digits and '-'")

    secrets: dict = {}
    connections: dict = {}
    for name, p in ps.items():
        where = f"provider.{name}"
        if not NAME.fullmatch(name):
            bad(f"{where}: the name is lowercase letters, digits and '-'")
        out.extend(_keys(where, p, PROVIDER_KEYS))
        if p.get("harness") not in hs and isinstance(p.get("harness"), str):
            bad(f"{where}: harness {p['harness']!r} has no [harness.{p['harness']}] section")
        s = p.get("secret")
        if isinstance(s, str):
            out.extend(f"{where}: {why}" for why in secret_name_problems(s))
            if s in secrets:
                bad(f"{where}: secret {s} is already {secrets[s]}'s")
            secrets.setdefault(s, name)
        hb = p.get("held_by")
        if isinstance(hb, str) and hb not in HELD_BY:
            bad(f"{where}: held_by is {' or '.join(HELD_BY)}, not {hb!r}")
        ex = p.get("expect")
        if isinstance(ex, str):
            try:
                re.compile(ex)
            except re.error as e:
                bad(f"{where}: expect isn't a regular expression: {e}")
            if "expect_note" not in p:
                bad(f"{where}: expect needs an expect_note, shown when a value doesn't match")
        elif "expect_note" in p:
            bad(f"{where}: expect_note without expect")
        wc = p.get("wuji_connection")
        if isinstance(wc, str):
            if not NAME.fullmatch(wc):
                bad(f"{where}: wuji_connection {wc!r} is lowercase letters, digits and '-'")
            if wc in connections:
                bad(f"{where}: wuji_connection {wc} is already {connections[wc]}'s")
            connections.setdefault(wc, name)
        if p.get("held_by") == "gateway" and "wuji_connection" not in p:
            bad(f"{where}: a gateway-held secret needs a wuji_connection, or nothing could use it")

    # A harness nothing enables could never be used.
    used = {p.get("harness") for p in ps.values()}
    for name in hs:
        if name not in used:
            bad(f"harness.{name}: no provider enables it")
    return out


def secret_name_problems(s: str) -> list:
    """What is wrong with `s` as a provider's secret's name (rules.py): empty when it is fine. The strict checks
    list these, and the Rookery refuses to start on an agent-held one (secrets), as it hands that name over."""
    out = []
    if not rules.SECRET_NAME.fullmatch(s):
        out.append(f"secret {s!r} is an environment variable name (A-Z, 0-9, _)")
    elif not rules.SECRET_SHAPE.search(s):
        out.append(f"secret {s} must end in _KEY, _TOKEN or _SECRET, so the Rookery treats it as a credential")
    if s.startswith(rules.SECRET_RESERVED_PREFIXES) or s in rules.SECRET_RESERVED_NAMES:
        out.append(f"secret {s} is a name Northworld or an agent's environment uses itself")
    return out


def _keys(where: str, section: dict, spec: dict) -> list:
    out = []
    for k, required in spec.items():
        if k not in section:
            if required:
                out.append(f"{where}: {k} is missing")
        elif not isinstance(section[k], str) or (required and not section[k].strip()):
            out.append(f"{where}: {k} is text" + (", and not empty" if required else ""))
    for k in section:
        if k not in spec:
            out.append(f"{where}: unknown key {k}")
    return out


# --- Lenient: what the Rookery reads ---------------------------------------------------
# The Rookery reads the table with tomllib alone, and only the keys it uses, so the table may
# carry more. These raise TableError at the first thing it can't use, with the Rookery's own
# words ("this AgentHost"), since they stop it from starting.

def read(path) -> dict:
    """The table as tomllib reads it (no line reader): for the lenient checks."""
    try:
        return tomllib.loads(Path(path).read_text(encoding="utf-8"))
    except (OSError, UnicodeDecodeError, tomllib.TOMLDecodeError) as e:
        raise TableError(f"{path}: {e}")


def usable(table: dict, where: str = "the provider table") -> None:
    """Whether the Rookery can list the table's harnesses: TableError at the first thing it can't use.
    Extra keys are fine, and so is a harness no provider enables (the Rookery lists it last, never ready)."""
    hs, ps = table.get("harness"), table.get("provider") or {}
    if table.get("schema") != SCHEMA:
        raise TableError(f"{where}: schema is {table.get('schema')!r}; this AgentHost reads schema {SCHEMA}")
    if not isinstance(hs, dict) or not hs or not isinstance(ps, dict):
        raise TableError(f"{where}: no [harness.NAME] sections")
    for name, h in hs.items():
        if not isinstance(h, dict):
            raise TableError(f"{where}: harness.{name} is not a section")
        for k in ("title", "multica_provider", "model"):
            if not isinstance(h.get(k), str) or not h[k]:
                raise TableError(f"{where}: harness.{name}: {k} must be text")
    for pname, p in ps.items():
        if not isinstance(p, dict) or p.get("harness") not in hs:
            raise TableError(f"{where}: provider.{pname}: harness {p.get('harness') if isinstance(p, dict) else p!r} "
                             "has no [harness.NAME] section")
        if not isinstance(p.get("secret"), str) or not isinstance(p.get("prompt"), str):
            raise TableError(f"{where}: provider.{pname}: secret and prompt must be text")


def public(table: dict, where: str = "the provider table") -> list:
    """A usable table's providers as [{"name", "title", "held_by"}], in its order, for the Rookery's
    heartbeat. Public text only: never a secret's value."""
    out = []
    for name, pr in (table.get("provider") or {}).items():
        if pr.get("held_by") not in HELD_BY or not isinstance(pr.get("title"), str):
            raise TableError(f"{where}: provider.{name}: held_by is gateway or agent, and title is text")
        out.append({"name": name, "title": pr["title"], "held_by": pr["held_by"]})
    return out


def secrets(table: dict, where: str = "the provider table") -> list:
    """A usable table's providers as [{"name", "harness", "secret", "held_by"}], in its order: which secret, by
    name, enables which harness, and who holds it. The Rookery gives each agent-held one to every agent whose
    harness it enables, so an agent-held secret's name is held to the strict rules (secret_name_problems): a
    table that named, say, one of the Rookery's own tokens there would hand that token to agents. TableError
    at the first problem."""
    out = []
    for name, p in (table.get("provider") or {}).items():
        if p.get("held_by") not in HELD_BY:
            raise TableError(f"{where}: provider.{name}: held_by is gateway or agent")
        if p["held_by"] == "agent" and (why := secret_name_problems(p["secret"])):
            raise TableError(f"{where}: provider.{name}: {why[0]}")
        out.append({"name": name, "harness": p["harness"], "secret": p["secret"], "held_by": p["held_by"]})
    return out


# --- The contract with wuji --------------------------------------------------------------

def read_wuji(path=DEFAULT_WUJI) -> dict:
    try:
        return tomllib.loads(Path(path).read_text(encoding="utf-8"))
    except (OSError, UnicodeDecodeError, tomllib.TOMLDecodeError) as e:
        raise TableError(f"{path}: {e}")


def wuji_problems(table: dict, wuji: dict, where: str = "wuji/wuji.toml") -> list:
    """The table against wuji's configuration: each provider's wuji_connection is a connection in
    wuji.toml, and its secret is the variable that connection reads its key from (api_key_env) or
    lists its models with (catalog_key_env). Otherwise wuji would serve nothing with that secret."""
    conns = wuji.get("connections")
    conns = conns if isinstance(conns, dict) else {}
    out: list = []
    for name, p in providers(table).items():
        wc = p.get("wuji_connection")
        if not isinstance(wc, str):
            continue
        c = conns.get(wc)
        if not isinstance(c, dict):
            out.append(f"provider.{name}: wuji_connection {wc} is not a connection in {where} "
                       f"(no [connections.{wc}])")
            continue
        reads = [c[k] for k in ("api_key_env", "catalog_key_env") if isinstance(c.get(k), str)]
        if p.get("secret") not in reads:
            out.append(f"provider.{name}: secret {p.get('secret')} is neither api_key_env nor catalog_key_env "
                       f"of connection {wc} in {where} ({', '.join(reads) or 'it has neither'}), so wuji would "
                       "never use it")
    return out
