# SPDX-License-Identifier: AGPL-3.0-only
"""The harnesses an agent can be registered with, from Northworld's provider table.

A harness is a CLI in the agent image whose runtime the container's daemon registers
in Multica. Northworld's `providers/providers.toml` lists them (`[harness.NAME]`:
`title`, `multica_provider`, `model`) and, per way of getting a model, which harness
it enables and the secret it needs (`[provider.NAME]`: `harness`, `secret`, `prompt`).
AgentHost reads only those keys, so the table may carry more.

`load(path)` returns {name: {"title", "provider", "model", "needs"}}, in the order the
providers enable them. With no path it returns the built-in harnesses, so AgentHost
runs on its own. A path that doesn't exist logs a warning and also gives the
built-ins; a file that exists but is not a usable table raises `TableError`, so a
wrong table stops AgentHost instead of silently changing what it offers.

What each harness needs on the agent's side (files, environment) is code in app.py
and the image, by harness name. A new harness is written there once; a new provider
for an existing harness is a table entry only.
"""
import logging
import tomllib
from pathlib import Path

log = logging.getLogger("agenthost")

BUILTIN = {
    "claude": {"title": "Claude Code", "provider": "claude", "model": "claude-sonnet-5-5",
               "needs": "a Claude login: CLAUDE_CODE_OAUTH_TOKEN in AgentHost's .env"},
    "opencode": {"title": "OpenCode", "provider": "opencode", "model": "wuji/glm-5.3", "needs": ""},
}


class TableError(Exception):
    pass


def load(path: str = "") -> dict:
    if not path:
        return {k: dict(v) for k, v in BUILTIN.items()}
    p = Path(path)
    if not p.is_file():
        log.warning("provider table %s not found; using the built-in harnesses", path)
        return {k: dict(v) for k, v in BUILTIN.items()}
    try:
        table = tomllib.loads(p.read_text(encoding="utf-8"))
    except (OSError, UnicodeDecodeError, tomllib.TOMLDecodeError) as e:
        raise TableError(f"{path}: {e}")
    return parse(table, path)


def load_providers(path: str = "") -> list:
    """The table's providers as [{"name", "title", "held_by"}], in its order, for the heartbeat's
    view of which credentials are switched on. Public text only: never a secret's value. Empty when
    there is no table (nothing to show)."""
    p = Path(path) if path else None
    if p is None or not p.is_file():
        return []
    try:
        table = tomllib.loads(p.read_text(encoding="utf-8"))
    except (OSError, UnicodeDecodeError, tomllib.TOMLDecodeError) as e:
        raise TableError(f"{path}: {e}")
    parse(table, path)  # the same checks as the harness list
    out = []
    for name, pr in (table.get("provider") or {}).items():
        if pr.get("held_by") not in ("gateway", "agent") or not isinstance(pr.get("title"), str):
            raise TableError(f"{path}: provider.{name}: held_by is gateway or agent, and title is text")
        out.append({"name": name, "title": pr["title"], "held_by": pr["held_by"]})
    return out


def parse(table: dict, where: str = "the provider table") -> dict:
    hs, ps = table.get("harness"), table.get("provider") or {}
    if table.get("schema") != 1:
        raise TableError(f"{where}: schema is {table.get('schema')!r}; this AgentHost reads schema 1")
    if not isinstance(hs, dict) or not hs or not isinstance(ps, dict):
        raise TableError(f"{where}: no [harness.NAME] sections")
    out: dict = {}
    for name, h in hs.items():
        if not isinstance(h, dict):
            raise TableError(f"{where}: harness.{name} is not a section")
        for k in ("title", "multica_provider", "model"):
            if not isinstance(h.get(k), str) or not h[k]:
                raise TableError(f"{where}: harness.{name}: {k} must be text")
    # A harness is listed in the order its first provider appears; one no provider enables is
    # listed last, and is never ready.
    order: list = []
    needs: dict = {}
    for pname, p in ps.items():
        if not isinstance(p, dict) or p.get("harness") not in hs:
            raise TableError(f"{where}: provider.{pname}: harness {p.get('harness') if isinstance(p, dict) else p!r} "
                             "has no [harness.NAME] section")
        h = p["harness"]
        if h not in order:
            order.append(h)
        if not isinstance(p.get("secret"), str) or not isinstance(p.get("prompt"), str):
            raise TableError(f"{where}: provider.{pname}: secret and prompt must be text")
        needs.setdefault(h, []).append(f"the {p['prompt']} ({p['secret']}) in .env")
    for name in [*order, *(n for n in hs if n not in order)]:
        h = hs[name]
        out[name] = {"title": h["title"], "provider": h["multica_provider"], "model": h["model"],
                     "needs": " or ".join(needs.get(name, [])) or "a provider that enables it"}
    return out
