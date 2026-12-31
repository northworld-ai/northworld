# SPDX-License-Identifier: AGPL-3.0-only
"""The harnesses an agent can be registered with, from Northworld's provider table.

A harness is a CLI in the agent image whose runtime the container's daemon registers
on the board. Northworld's `providers/providers.toml` lists them (`[harness.NAME]`:
`title`, `multica_provider`, `model`) and, per way of getting a model, which harness
it enables and the secret it needs (`[provider.NAME]`: `harness`, `secret`, `prompt`).
AgentHost reads only those keys, so the table may carry more: it reads the table with
Northworld's one loader (providers/table.py, see shared.py) in its lenient mode, which
checks what this needs and nothing else.

`load(path)` returns {name: {"title", "provider", "model", "needs"}}, in the order the
providers enable them. With no path it returns the built-in harnesses (Northworld
always gives one). A path that doesn't exist logs a warning and also gives the
built-ins; a file that exists but is not a usable table raises `TableError`, so a
wrong table stops AgentHost instead of silently changing what it offers.

What each harness needs on the agent's side (files, environment) is code in gateway.py
and the image, by harness name. A new harness is written there once; a new provider
for an existing harness is a table entry only.
"""
import logging
from pathlib import Path

from agenthost.shared import table

log = logging.getLogger("agenthost")

BUILTIN = {
    "claude": {"title": "Claude Code", "provider": "claude", "model": "claude-sonnet-5-5",
               "needs": "a Claude login: CLAUDE_CODE_OAUTH_TOKEN in AgentHost's .env"},
    "opencode": {"title": "OpenCode", "provider": "opencode", "model": "wuji/glm-5.3", "needs": ""},
}

TableError = table.TableError


def load(path: str = "") -> dict:
    if not path:
        return {k: dict(v) for k, v in BUILTIN.items()}
    if not Path(path).is_file():
        log.warning("provider table %s not found; using the built-in harnesses", path)
        return {k: dict(v) for k, v in BUILTIN.items()}
    return parse(table.read(path), path)


def load_providers(path: str = "") -> list:
    """The table's providers as [{"name", "title", "held_by"}], in its order, for the heartbeat's
    view of which credentials are switched on. Public text only: never a secret's value. Empty when
    there is no table (nothing to show)."""
    if not path or not Path(path).is_file():
        return []
    t = table.read(path)
    table.usable(t, path)  # the same checks as the harness list
    return table.public(t, path)


def parse(t: dict, where: str = "the provider table") -> dict:
    table.usable(t, where)
    hs, ps = t["harness"], t.get("provider") or {}
    # A harness is listed in the order its first provider appears; one no provider enables is
    # listed last, and is never ready.
    order: list = []
    needs: dict = {}
    for p in ps.values():
        if p["harness"] not in order:
            order.append(p["harness"])
        needs.setdefault(p["harness"], []).append(f"the {p['prompt']} ({p['secret']}) in .env")
    return {name: {"title": hs[name]["title"], "provider": hs[name]["multica_provider"], "model": hs[name]["model"],
                   "needs": " or ".join(needs.get(name, [])) or "a provider that enables it"}
            for name in [*order, *(n for n in hs if n not in order)]}
