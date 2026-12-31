#!/usr/bin/env python3
# SPDX-License-Identifier: AGPL-3.0-only
"""Read and validate the provider table (providers.toml).

  python3 -I providers/providers.py check [FILE]   validate; print each problem; exit 1 if any
  python3 -I providers/providers.py list [FILE]    one line per provider: name, harness, secret, held_by

The table is TOML, restricted to what a shell can read with awk: `schema = 1`,
`[harness.NAME]` and `[provider.NAME]` sections, and one `key = "string"` per
line. `load` parses it twice, with a line reader of its own and with tomllib, and
refuses a file where the two disagree, so no consumer can see a different table
from another. Python 3.11 or later (tomllib).

Importable: `load(path)` returns the table, `problems(table)` the list of
problems (empty when valid), `providers(table)` and `harnesses(table)` the
sections in file order.
"""
import re
import sys
import tomllib
from pathlib import Path

SCHEMA = 1
DEFAULT_FILE = Path(__file__).with_name("providers.toml")

NAME = re.compile(r"^[a-z][a-z0-9]*(-[a-z0-9]+)*$")
ENV_VAR = re.compile(r"^[A-Z][A-Z0-9_]{0,63}$")
# The Rookery shows an agent's `env` on its page and returns it from the API, so it
# refuses names that look like credentials there; a provider's secret has to be
# one of those names, or the Rookery would treat it as plain settings.
SECRET_SHAPE = re.compile(r"(_KEY|_TOKEN|_SECRET)$")
# Names Northworld and its services use for their own settings. A provider's secret
# may not take one, and may not be a variable an agent's environment is built from.
RESERVED_PREFIXES = ("NORTHWORLD_", "WUJI_", "AGENTHOST_", "FORGEJO_", "MULTICA_", "DOCKER_", "MLFLOW_", "LD_")
RESERVED_NAMES = {"PATH", "HOME", "USER", "GIT_EMAIL"}
# What an agent's --model may be: the Rookery's own rule for a model name.
MODEL_NAME = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._:/@+-]{0,127}$")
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
        if not NAME.match(name):
            bad(f"{where}: the name is lowercase letters, digits and '-'")
        out.extend(_keys(where, h, HARNESS_KEYS))
        if isinstance(h.get("model"), str) and not MODEL_NAME.match(h["model"]):
            bad(f"{where}: model {h['model']!r} isn't a model name")
        mp = h.get("multica_provider")
        if isinstance(mp, str) and not NAME.match(mp):
            bad(f"{where}: multica_provider {mp!r} is lowercase letters, digits and '-'")

    secrets: dict = {}
    connections: dict = {}
    for name, p in ps.items():
        where = f"provider.{name}"
        if not NAME.match(name):
            bad(f"{where}: the name is lowercase letters, digits and '-'")
        out.extend(_keys(where, p, PROVIDER_KEYS))
        if p.get("harness") not in hs and isinstance(p.get("harness"), str):
            bad(f"{where}: harness {p['harness']!r} has no [harness.{p['harness']}] section")
        s = p.get("secret")
        if isinstance(s, str):
            if not ENV_VAR.match(s):
                bad(f"{where}: secret {s!r} is an environment variable name (A-Z, 0-9, _)")
            elif not SECRET_SHAPE.search(s):
                bad(f"{where}: secret {s} must end in _KEY, _TOKEN or _SECRET, so the Rookery treats it as a credential")
            if s.startswith(RESERVED_PREFIXES) or s in RESERVED_NAMES:
                bad(f"{where}: secret {s} is a name Northworld or an agent's environment uses itself")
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
            if not NAME.match(wc):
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


def main(argv: list) -> int:
    if not argv or argv[0] not in ("check", "list") or len(argv) > 2:
        print(__doc__.split("\n\n")[0], file=sys.stderr)
        return 2
    path = argv[1] if len(argv) == 2 else DEFAULT_FILE
    try:
        table = load(path)
    except (TableError, OSError) as e:
        print(f"providers: {path}: {e}", file=sys.stderr)
        return 1
    found = problems(table)
    for p in found:
        print(f"providers: {p}", file=sys.stderr)
    if found:
        return 1
    if argv[0] == "list":
        for name, p in providers(table).items():
            print(name, p["harness"], p["secret"], p["held_by"], sep="\t")
    else:
        print(f"ok: {len(providers(table))} providers, {len(harnesses(table))} harnesses")
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
