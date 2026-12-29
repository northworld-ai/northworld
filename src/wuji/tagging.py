# SPDX-License-Identifier: AGPL-3.0-only
"""Attach Multica labels to the trace MLflow's gateway writes for each call.

MLflow 3.17's gateway does not copy arbitrary request headers into its trace. It
only records `X-MLflow-Gateway-Caller` as trace metadata (`mlflow.gateway.caller`).
So wuji sends a unique caller value per call (`wuji/<call_id>`), waits for the
gateway to finish writing the trace, finds it by that metadata value, and sets the
labels as trace tags through MLflow's API. Tags are filterable in the MLflow UI,
e.g. `tags.multica.agent = 'bernard-north'`.
"""

from __future__ import annotations

import asyncio
import logging
from dataclasses import dataclass

from .mlflow_api import MlflowApi

log = logging.getLogger("wuji.tagging")

# Delays (seconds) between attempts to find the trace. The gateway writes the trace
# once the response (or stream) has finished, normally within a second or two.
RETRY_DELAYS = (0.5, 1, 2, 3, 5, 8, 13)


@dataclass(frozen=True)
class CallLabels:
    call_id: str
    endpoint: str
    tags: dict[str, str]

    @property
    def caller(self) -> str:
        return caller_for(self.call_id)


def caller_for(call_id: str) -> str:
    return f"wuji/{call_id}"


class ExperimentLookup:
    """Maps endpoint name -> MLflow experiment id (where its traces go)."""

    def __init__(self, api: MlflowApi):
        self._api = api
        self._cache: dict[str, str] = {}
        self._lock = asyncio.Lock()

    async def get(self, endpoint: str) -> str | None:
        if endpoint in self._cache:
            return self._cache[endpoint]
        async with self._lock:
            if endpoint not in self._cache:
                for e in await self._api.list_endpoints():
                    if e.get("experiment_id") and e.get("usage_tracking", False):
                        self._cache[e["name"]] = e["experiment_id"]
        return self._cache.get(endpoint)


class Tagger:
    def __init__(self, api: MlflowApi, lookup: ExperimentLookup, max_concurrency: int = 16):
        self._api = api
        self._lookup = lookup
        self._sem = asyncio.Semaphore(max_concurrency)
        self._tasks: set[asyncio.Task] = set()

    def schedule(self, labels: CallLabels) -> None:
        task = asyncio.create_task(self._run(labels))
        self._tasks.add(task)
        task.add_done_callback(self._tasks.discard)

    async def drain(self) -> None:
        if self._tasks:
            await asyncio.gather(*self._tasks, return_exceptions=True)

    async def _run(self, labels: CallLabels) -> bool:
        async with self._sem:
            try:
                return await self.tag(labels)
            except Exception:
                log.exception("tagging call %s failed", labels.call_id)
                return False

    async def tag(self, labels: CallLabels, delays=RETRY_DELAYS) -> bool:
        experiment_id = await self._lookup.get(labels.endpoint)
        if experiment_id is None:
            log.debug("endpoint %r has no traced experiment; not tagging", labels.endpoint)
            return False
        flt = f"metadata.`mlflow.gateway.caller` = '{labels.caller}'"
        for delay in delays:
            await asyncio.sleep(delay)
            traces = await self._api.search_traces([experiment_id], flt, max_results=2)
            if traces:
                trace_id = traces[0]["trace_id"]
                for key, value in labels.tags.items():
                    await self._api.set_trace_tag(trace_id, key, value)
                log.info("tagged trace %s (call %s): %s", trace_id, labels.call_id, labels.tags)
                return True
        log.warning(
            "no trace found for call %s on %s after %.0fs; labels not attached",
            labels.call_id,
            labels.endpoint,
            sum(delays),
        )
        return False
