# SPDX-License-Identifier: AGPL-3.0-only
"""Keep MLflow's gateway endpoints in step with what the providers offer.

For every configured connection wuji asks the provider for its model catalog and keeps one
MLflow endpoint per model, named after the model. `[aliases]` adds extra names. There is no
per-model configuration.

What wuji owns, and therefore may change or delete:
  * the connections listed in the config,
  * endpoints whose model definition is wuji's own, named `wuji:<endpoint>`,
  * endpoints named in `[aliases]` (claimed even if someone else created them).
Everything else on the server (e.g. `jev-evaluator`) is left alone.

MLflow endpoint names allow only letters, digits, `_`, `-` and `.`, so a model like
`gpt-oss:20b` gets the endpoint `gpt-oss_20b`. Consumers still send `gpt-oss:20b`: the proxy
looks the name up in the ModelIndex built here and rewrites the request's `model`.

Safety: a connection whose catalog cannot be read this round (provider down, no catalog
credential) keeps all its endpoints; only a model missing from a catalog that *was* read
is pruned.
"""

from __future__ import annotations

import logging
import re
from dataclasses import dataclass, field

from . import catalog as catalog_mod
from .config import Config, Connection
from .mlflow_api import MlflowApi, MlflowError

log = logging.getLogger("wuji.reconcile")

DEF_PREFIX = "wuji:"
_NOT_ALLOWED = re.compile(r"[^A-Za-z0-9_.-]")


class ReconcileError(RuntimeError):
    pass


def endpoint_name(model: str) -> str:
    """The MLflow endpoint name for a provider's model name."""
    return _NOT_ALLOWED.sub("_", model)


def model_definition_name(endpoint: str) -> str:
    return f"{DEF_PREFIX}{endpoint}"


@dataclass(frozen=True)
class Entry:
    name: str  # what a consumer sends as `model`: the provider's name, or an alias
    endpoint: str  # the MLflow endpoint it resolves to
    model: str  # the provider's model name
    connection: str
    provider: str
    alias: bool = False


class ModelIndex:
    """The models wuji serves, by the name consumers use. Immutable; replaced on each sync."""

    def __init__(self, entries: list[Entry] | None = None):
        self.entries: tuple[Entry, ...] = tuple(entries or ())
        self._by_name = {e.name: e for e in self.entries}
        self._by_endpoint = {e.endpoint: e for e in self.entries}

    def __len__(self) -> int:
        return len(self.entries)

    def resolve(self, model: str) -> Entry | None:
        return self._by_name.get(model) or self._by_endpoint.get(model)

    def for_route(self, anthropic: bool) -> list[Entry]:
        """Models usable on a route: MLflow passes Anthropic's format only to Anthropic."""
        return [e for e in self.entries if (e.provider == "anthropic") == anthropic]

    def with_entry(self, entry: Entry) -> ModelIndex:
        return ModelIndex([e for e in self.entries if e.endpoint != entry.endpoint] + [entry])

    def without_endpoint(self, endpoint: str) -> ModelIndex:
        return ModelIndex([e for e in self.entries if e.endpoint != endpoint])


@dataclass
class Plan:
    actions: list[str] = field(default_factory=list)
    warnings: list[str] = field(default_factory=list)
    index: ModelIndex = field(default_factory=ModelIndex)
    secret_ids: dict[str, str] = field(default_factory=dict)
    # connection -> its catalog, or None when it could not be read this round
    catalogs: dict[str, list[str] | None] = field(default_factory=dict)
    # connections left out this round: no key set, and none stored in MLflow to fall back on
    skipped: set[str] = field(default_factory=set)

    def do(self, msg: str) -> None:
        log.info(msg)
        self.actions.append(msg)

    def warn(self, msg: str) -> None:
        # Logged by the caller, which knows whether it has said so before (periodic sync).
        self.warnings.append(msg)


@dataclass(frozen=True)
class _Want:
    endpoint: str
    model: str
    connection: str
    consumer: str
    alias: bool


def _primary_def_id(endpoint: dict) -> str | None:
    mappings = endpoint.get("model_mappings") or []
    return mappings[0].get("model_definition_id") if len(mappings) == 1 else None


def _wanted_def(secret_id: str, conn: Connection, model: str) -> dict[str, str]:
    return {"secret_id": secret_id, "provider": conn.provider, "model_name": model}


async def _connections(api: MlflowApi, cfg: Config, plan: Plan, dry_run: bool, refresh_keys: bool):
    secrets = {s["secret_name"]: s for s in await api.list_secrets()}
    for conn in cfg.connections.values():
        existing = secrets.get(conn.name)
        if existing is None:
            if conn.api_key is None:
                # Not an error: a provider you have no key for is simply off. It creates no
                # endpoints, and the other connections carry on.
                plan.skipped.add(conn.name)
                plan.warn(
                    f"connection {conn.name}: {conn.api_key_source} is not set and MLflow has no "
                    "such connection; skipping it (its models are not served)"
                )
                continue
            plan.do(f"create connection {conn.name} ({conn.provider})")
            if not dry_run:
                existing = await api.create_secret(
                    conn.name, conn.provider, conn.api_key, conn.api_base
                )
            else:
                existing = {"secret_id": f"<new:{conn.name}>"}
        else:
            if existing.get("provider") and existing["provider"] != conn.provider:
                raise ReconcileError(
                    f"connection {conn.name!r} exists with provider "
                    f"{existing['provider']!r}, config says {conn.provider!r}; "
                    "MLflow cannot change a connection's provider, fix it by hand"
                )
            current_base = (existing.get("auth_config") or {}).get("api_base")
            base_changed = bool(conn.api_base) and current_base != conn.api_base
            write_key = refresh_keys and conn.api_key is not None
            if refresh_keys and conn.api_key is None:
                plan.warn(
                    f"connection {conn.name}: {conn.api_key_source} not set, "
                    "keeping the key already stored in MLflow"
                )
            if write_key or base_changed:
                what = ["key"] if write_key else []
                if base_changed:
                    what.append(f"api_base {current_base!r} -> {conn.api_base!r}")
                plan.do(f"update connection {conn.name} ({', '.join(what)})")
                if not dry_run:
                    await api.update_secret(
                        existing["secret_id"],
                        conn.api_key if write_key else None,
                        conn.api_base if base_changed else None,
                    )
        plan.secret_ids[conn.name] = existing["secret_id"]


async def _catalogs(cfg: Config, plan: Plan, fetch_catalog) -> None:
    for conn in cfg.connections.values():
        if conn.name in plan.skipped:
            continue
        models = await fetch_catalog(conn)
        plan.catalogs[conn.name] = models
        if models is None and catalog_mod.available(conn):
            plan.warn(
                f"connection {conn.name}: could not list its models; keeping its endpoints as they are"
            )


def _wants(cfg: Config, plan: Plan) -> tuple[dict[str, _Want], set[str]]:
    wants: dict[str, _Want] = {}
    keep: set[str] = set()  # leave these endpoints exactly as they are
    for alias in cfg.aliases.values():
        conn = alias.connection or next(
            (n for n, models in plan.catalogs.items() if models and alias.model in models), None
        )
        if conn in plan.skipped:
            plan.warn(f"alias {alias.name}: connection {conn} is skipped (no key); not served")
            keep.add(alias.name)
            continue
        if conn is None:
            plan.warn(
                f"alias {alias.name}: no connection lists model {alias.model!r}; "
                "leaving the endpoint as it is (set `connection` on the alias to pin it)"
            )
            keep.add(alias.name)
            continue
        wants[alias.name] = _Want(alias.name, alias.model, conn, alias.name, alias=True)

    for conn in cfg.connections.values():
        for model in sorted(set(plan.catalogs.get(conn.name) or ())):
            if not conn.wants(model):
                continue
            ep = endpoint_name(model)
            other = wants.get(ep)
            if other is not None:
                if not (other.model == model and other.alias):
                    plan.warn(
                        f"model {model!r} of {conn.name} would use endpoint {ep}, which is already "
                        f"{'alias' if other.alias else 'model'} {other.consumer!r} "
                        f"of {other.connection}; skipped"
                    )
                continue
            wants[ep] = _Want(ep, model, conn.name, model, alias=False)
    return wants, keep


async def reconcile(
    api: MlflowApi,
    cfg: Config,
    dry_run: bool = False,
    *,
    refresh_keys: bool = True,
    fetch_catalog: catalog_mod.Fetcher = catalog_mod.fetch,
) -> Plan:
    """Make MLflow match the providers' catalogs. `refresh_keys=False` skips rewriting
    connection keys (periodic syncs: the key only changes when wuji restarts)."""
    plan = Plan()
    await _connections(api, cfg, plan, dry_run, refresh_keys)
    await _catalogs(cfg, plan, fetch_catalog)
    wants, keep = _wants(cfg, plan)

    defs = {d["model_definition_id"]: d for d in await api.list_model_definitions()}
    defs_by_name = {d["name"]: d for d in defs.values()}
    endpoints = {e["name"]: e for e in await api.list_endpoints()}
    # endpoint -> the model definitions it references, kept current as we go
    refs = {n: {m.get("model_definition_id") for m in e.get("model_mappings") or []}
            for n, e in endpoints.items()}

    def owned(e: dict) -> bool:
        d = defs.get(_primary_def_id(e) or "")
        return d is not None and d.get("name") == model_definition_name(e["name"])

    entries: list[Entry] = []

    # --- wanted endpoints -----------------------------------------------------
    for w in wants.values():
        existing = endpoints.get(w.endpoint)
        if existing is not None and not w.alias and not owned(existing):
            plan.warn(
                f"endpoint {w.endpoint} exists but was not created by wuji; leaving it alone "
                f"(model {w.model!r} of {w.connection} is not served under that name)"
            )
            continue
        conn = cfg.connections[w.connection]
        want_def = _wanted_def(plan.secret_ids[conn.name], conn, w.model)
        dname = model_definition_name(w.endpoint)
        d = defs_by_name.get(dname)
        if d is None:
            plan.do(f"create model definition {dname} ({conn.provider}/{w.model} via {conn.name})")
            d = (await api.create_model_definition(dname, **want_def) if not dry_run
                 else {"model_definition_id": f"<new:{dname}>"})
        elif any(d.get(k) != v for k, v in want_def.items()):
            plan.do(
                f"update model definition {dname}: {d.get('provider')}/{d.get('model_name')} via "
                f"{d.get('secret_name')} -> {conn.provider}/{w.model} via {conn.name}"
            )
            if not dry_run:
                d = await api.update_model_definition(d["model_definition_id"], **want_def)
        md_id = d["model_definition_id"]

        if existing is None:
            plan.do(f"create endpoint {w.endpoint}" + (f" (for {w.model})" if w.endpoint != w.model else ""))
            if not dry_run:
                await api.create_endpoint(w.endpoint, md_id)
        else:
            mappings = existing.get("model_mappings") or []
            ok = (
                len(mappings) == 1
                and mappings[0].get("model_definition_id") == md_id
                and mappings[0].get("linkage_type", "PRIMARY") == "PRIMARY"
                and existing.get("usage_tracking", False)
            )
            if not ok:
                plan.do(f"update endpoint {w.endpoint} (point at {dname}, tracing on)")
                if not dry_run:
                    await api.update_endpoint(existing["endpoint_id"], md_id)
        refs[w.endpoint] = {md_id}
        entries.append(Entry(w.consumer, w.endpoint, w.model, conn.name, conn.provider, w.alias))

    # --- endpoints wuji owns but no longer wants ---------------------------------
    for name, e in sorted(endpoints.items()):
        if name in keep:
            # An alias whose model no catalog lists right now: still served, untouched.
            d = defs.get(_primary_def_id(e) or "")
            if d is not None and d.get("secret_name") in cfg.connections:
                conn = cfg.connections[d["secret_name"]]
                entries.append(Entry(name, name, d.get("model_name") or name, conn.name,
                                     conn.provider, alias=True))
            continue
        if name in wants or not owned(e):
            continue
        d = defs[_primary_def_id(e)]
        conn = cfg.connections.get(d.get("secret_name", ""))
        if conn is not None and plan.catalogs.get(conn.name) is None:
            # Its provider's list is unknown this round (or on-demand): keep serving it.
            model = d.get("model_name") or name
            consumer = model if endpoint_name(model) == name else name
            entries.append(Entry(consumer, name, model, conn.name, conn.provider))
            continue
        why = f"{conn.name} no longer offers {d.get('model_name')!r}" if conn else "its connection is not configured"
        if cfg.prune:
            plan.do(f"delete endpoint {name} ({why})")
            if not dry_run:
                await api.delete_endpoint(e["endpoint_id"])
            refs.pop(name, None)
        else:
            plan.warn(f"endpoint {name} is stale ({why}); set prune = true to delete it")

    # --- model definitions nothing uses any more ---------------------------------
    used = set().union(*refs.values()) if refs else set()
    for d in sorted(defs.values(), key=lambda d: d["name"]):
        if d["model_definition_id"] in used:
            continue
        if not d["name"].startswith(DEF_PREFIX):
            continue
        plan.do(f"delete unused model definition {d['name']}")
        if not dry_run:
            try:
                await api.delete_model_definition(d["model_definition_id"])
            except MlflowError as err:
                plan.warn(f"could not delete model definition {d['name']}: {err}")

    aliases = [e for e in entries if e.alias]
    rest = sorted((e for e in entries if not e.alias), key=lambda e: (e.provider, e.name))
    plan.index = ModelIndex(aliases + rest)
    if not plan.actions:
        log.info("MLflow already up to date (%d models)", len(plan.index))
    return plan


async def create_endpoint_for(
    api: MlflowApi, conn: Connection, secret_id: str, model: str
) -> Entry:
    """Create the endpoint for one model right away (on-demand connections)."""
    ep = endpoint_name(model)
    dname = model_definition_name(ep)
    want_def = _wanted_def(secret_id, conn, model)
    existing = next((d for d in await api.list_model_definitions() if d["name"] == dname), None)
    if existing is None:
        d = await api.create_model_definition(dname, **want_def)
    else:
        d = await api.update_model_definition(existing["model_definition_id"], **want_def)
    await api.create_endpoint(ep, d["model_definition_id"])
    log.info("created endpoint %s on demand (%s/%s via %s)", ep, conn.provider, model, conn.name)
    return Entry(model, ep, model, conn.name, conn.provider)


async def delete_endpoint_for(api: MlflowApi, entry: Entry) -> None:
    """Undo create_endpoint_for (the provider rejected the model)."""
    ep = next((e for e in await api.list_endpoints() if e["name"] == entry.endpoint), None)
    if ep is not None:
        await api.delete_endpoint(ep["endpoint_id"])
    dname = model_definition_name(entry.endpoint)
    for d in await api.list_model_definitions():
        if d["name"] == dname:
            await api.delete_model_definition(d["model_definition_id"])
    log.info("deleted endpoint %s: the provider does not know model %r", entry.endpoint, entry.model)
