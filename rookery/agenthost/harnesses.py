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
providers enable them. The table is required (Northworld always gives it): no path, a
path with no file, or a file that is not a usable table raises `TableError`, which
stops AgentHost at start and says why (config.py), instead of it guessing what to offer.

What each harness needs on the agent's side (files, environment) is code in gateway.py
and the image, by harness name. A new harness is written there once; a new provider
for an existing harness is a table entry only, an agent-held one included: the Rookery
gives its secret, by the name the table gives, to each agent whose harness it enables
(`load_secrets`).
"""
from pathlib import Path

from agenthost.shared import table

TableError = table.TableError


def read(path: str) -> dict:
    """The provider table at `path`, as the lenient loader reads it; TableError, naming the problem, when
    there is none to read."""
    if not path:
        raise TableError("AGENTHOST_PROVIDERS_FILE is not set: it names Northworld's provider table "
                         "(providers/providers.toml), which Northworld's compose.yaml mounts and sets")
    if not Path(path).is_file():
        raise TableError(f"the provider table {path} (AGENTHOST_PROVIDERS_FILE) is missing: there is no file there")
    return table.read(path)


def load(path: str) -> dict:
    return parse(read(path), path)


def load_providers(path: str) -> list:
    """The table's providers as [{"name", "title", "held_by"}], in its order, for the heartbeat's
    view of which credentials are switched on. Public text only: never a secret's value."""
    t = read(path)
    table.usable(t, path)  # the same checks as the harness list
    return table.public(t, path)


def load_secrets(path: str) -> list:
    """The table's providers as [{"name", "harness", "secret", "held_by"}], in its order: which secret, by name,
    enables which harness and who holds it. The Rookery gives each agent-held one (held_by = "agent") to every
    agent whose harness it enables (gateway.py's wuji_env), so a new one is a table entry only. Names only: the
    values are in this service's environment (config.py)."""
    t = read(path)
    table.usable(t, path)
    return table.secrets(t, path)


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
