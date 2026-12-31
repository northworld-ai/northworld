# SPDX-License-Identifier: AGPL-3.0-only
"""Keep the endpoint set current while wuji runs.

  * every `sync_interval` seconds, re-read the providers' catalogs (reconcile without
    rewriting keys);
  * when a call names a model MLflow has no endpoint for, sync once (at most every
    MIN_RESYNC seconds) so a model the provider added since is picked up, and the caller's
    call is retried;
  * if that model is still unknown and an on-demand connection for that route matches
    it, create its endpoint right away.
"""

from __future__ import annotations

import asyncio
import logging
import time

from . import catalog as catalog_mod
from .config import Config
from .mlflow_api import MlflowApi
from .reconcile import (
    Entry,
    ModelIndex,
    Plan,
    create_endpoint_for,
    delete_endpoint_for,
    endpoint_name,
    reconcile,
)

log = logging.getLogger("wuji.sync")

MIN_RESYNC = 60.0


class Syncer:
    def __init__(
        self,
        api: MlflowApi,
        cfg: Config,
        plan: Plan,
        *,
        fetch_catalog: catalog_mod.Fetcher = catalog_mod.fetch,
        clock=time.monotonic,
    ):
        self._api = api
        self._cfg = cfg
        self._fetch = fetch_catalog
        self._clock = clock
        self._lock = asyncio.Lock()
        self._warned: set[str] = set(plan.warnings)  # already logged at startup
        self._apply(plan)

    @property
    def index(self) -> ModelIndex:
        return self._index

    def _apply(self, plan: Plan) -> None:
        self._index = plan.index
        self._secret_ids = plan.secret_ids
        self._catalogs = plan.catalogs
        self._last_sync = self._clock()

    async def _sync_locked(self) -> None:
        try:
            plan = await reconcile(self._api, self._cfg, refresh_keys=False, fetch_catalog=self._fetch)
        except Exception as e:  # noqa: BLE001 - keep serving with what we have
            log.warning("model sync failed, keeping the current endpoints: %s", e)
            self._last_sync = self._clock()
            return
        for w in plan.warnings:
            if w not in self._warned:
                log.warning("%s", w)
        self._warned = set(plan.warnings)
        self._apply(plan)

    async def sync(self) -> None:
        async with self._lock:
            await self._sync_locked()

    async def run_forever(self) -> None:
        interval = self._cfg.sync_interval
        if interval <= 0:
            return
        while True:
            await asyncio.sleep(interval)
            await self.sync()

    async def ensure(self, model: str, anthropic: bool) -> tuple[Entry | None, bool]:
        """Find (or make) the endpoint for a model MLflow just reported as unknown.

        Returns (entry, created_on_demand)."""
        async with self._lock:
            if self._clock() - self._last_sync >= MIN_RESYNC:
                log.info("model %r is unknown to MLflow; syncing", model)
                await self._sync_locked()
            entry = self._index.resolve(model)
            if entry is not None:
                return entry, False
            return await self._on_demand_locked(model, anthropic), True

    async def _on_demand_locked(self, model: str, anthropic: bool) -> Entry | None:
        for conn in self._cfg.connections.values():
            if not (conn.on_demand and conn.wants(model)):
                continue
            if (conn.provider == "anthropic") != anthropic:
                continue
            if self._catalogs.get(conn.name) is not None:
                continue  # its catalog was read and does not list this model
            if self._index.resolve(endpoint_name(model)) is not None:
                return None  # the name is taken by another model
            secret_id = self._secret_ids.get(conn.name)
            if secret_id is None:
                return None
            try:
                entry = await create_endpoint_for(self._api, conn, secret_id, model)
            except Exception as e:  # noqa: BLE001
                log.warning("could not create endpoint for %r on demand: %s", model, e)
                return None
            self._index = self._index.with_entry(entry)
            return entry
        return None

    async def discard(self, entry: Entry) -> None:
        """Remove an on-demand endpoint the provider turned out not to know."""
        async with self._lock:
            self._index = self._index.without_endpoint(entry.endpoint)
            try:
                await delete_endpoint_for(self._api, entry)
            except Exception as e:  # noqa: BLE001
                log.warning("could not delete endpoint %s: %s", entry.endpoint, e)
