"""Make MLflow's gateway configuration match wuji.toml.

Only touches what wuji owns:
  * connections listed in the config,
  * endpoints whose names start with the owned prefix (and their `<endpoint>-model`
    model definitions).
Everything else on the server is left alone.
"""

from __future__ import annotations

import logging
from dataclasses import dataclass, field

from .config import Config
from .mlflow_api import MlflowApi

log = logging.getLogger("wuji.reconcile")


class ReconcileError(RuntimeError):
    pass


@dataclass
class Plan:
    actions: list[str] = field(default_factory=list)
    warnings: list[str] = field(default_factory=list)

    def do(self, msg: str) -> None:
        log.info(msg)
        self.actions.append(msg)

    def warn(self, msg: str) -> None:
        log.warning(msg)
        self.warnings.append(msg)


def model_definition_name(endpoint_name: str) -> str:
    return f"{endpoint_name}-model"


async def reconcile(api: MlflowApi, cfg: Config, dry_run: bool = False) -> Plan:
    plan = Plan()

    # --- connections ----------------------------------------------------------
    secrets = {s["secret_name"]: s for s in await api.list_secrets()}
    secret_ids: dict[str, str] = {}
    for conn in cfg.connections.values():
        existing = secrets.get(conn.name)
        if existing is None:
            if conn.api_key is None:
                raise ReconcileError(
                    f"connection {conn.name!r} does not exist in MLflow and its key "
                    f"({conn.api_key_source}) is not set"
                )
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
            if conn.api_key is None:
                plan.warn(
                    f"connection {conn.name}: {conn.api_key_source} not set, "
                    "keeping the key already stored in MLflow"
                )
            if conn.api_key is not None or base_changed:
                what = ["key"] if conn.api_key is not None else []
                if base_changed:
                    what.append(f"api_base {current_base!r} -> {conn.api_base!r}")
                plan.do(f"update connection {conn.name} ({', '.join(what)})")
                if not dry_run:
                    await api.update_secret(
                        existing["secret_id"], conn.api_key, conn.api_base if base_changed else None
                    )
        secret_ids[conn.name] = existing["secret_id"]

    # --- model definitions ----------------------------------------------------
    model_defs = {d["name"]: d for d in await api.list_model_definitions()}
    model_def_ids: dict[str, str] = {}
    for ep in cfg.endpoints.values():
        conn = cfg.connections[ep.connection]
        want = {
            "secret_id": secret_ids[ep.connection],
            "provider": conn.provider,
            "model_name": ep.model,
        }
        name = model_definition_name(ep.name)
        existing = model_defs.get(name)
        if existing is None:
            plan.do(f"create model definition {name} ({conn.provider}/{ep.model} via {conn.name})")
            if not dry_run:
                existing = await api.create_model_definition(name, **want)
            else:
                existing = {"model_definition_id": f"<new:{name}>"}
        elif any(existing.get(k) != v for k, v in want.items()):
            plan.do(
                f"update model definition {name}: "
                f"{existing.get('provider')}/{existing.get('model_name')} via "
                f"{existing.get('secret_name')} -> {conn.provider}/{ep.model} via {conn.name}"
            )
            if not dry_run:
                existing = await api.update_model_definition(
                    existing["model_definition_id"], **want
                )
        model_def_ids[ep.name] = existing["model_definition_id"]

    # --- endpoints ------------------------------------------------------------
    endpoints = {e["name"]: e for e in await api.list_endpoints()}
    for ep in cfg.endpoints.values():
        md_id = model_def_ids[ep.name]
        existing = endpoints.get(ep.name)
        if existing is None:
            plan.do(f"create endpoint {ep.name}")
            if not dry_run:
                await api.create_endpoint(ep.name, md_id)
            continue
        mappings = existing.get("model_mappings", [])
        ok = (
            len(mappings) == 1
            and mappings[0].get("model_definition_id") == md_id
            and mappings[0].get("linkage_type", "PRIMARY") == "PRIMARY"
            and existing.get("usage_tracking", False)
        )
        if not ok:
            plan.do(f"update endpoint {ep.name} (point at {model_definition_name(ep.name)}, tracing on)")
            if not dry_run:
                await api.update_endpoint(existing["endpoint_id"], md_id)

    stale = sorted(
        name
        for name in endpoints
        if name.startswith(cfg.owned_prefix) and name not in cfg.endpoints
    )
    for name in stale:
        if cfg.prune:
            plan.do(f"delete endpoint {name} (owned, not in config)")
            if not dry_run:
                await api.delete_endpoint(endpoints[name]["endpoint_id"])
        else:
            plan.warn(f"endpoint {name} is owned but not in config; set prune = true to delete it")

    if not plan.actions:
        log.info("MLflow already matches config (%d endpoints)", len(cfg.endpoints))
    return plan
