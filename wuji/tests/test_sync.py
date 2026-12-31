# SPDX-License-Identifier: AGPL-3.0-only
import contextlib
from pathlib import Path

import httpx

from fake_mlflow import FakeMlflow

from wuji import config as config_mod
from wuji.mlflow_api import MlflowApi
from wuji.reconcile import reconcile
from wuji.sync import MIN_RESYNC, Syncer

ROOT = Path(__file__).resolve().parent.parent


class Clock:
    def __init__(self):
        self.t = 1000.0

    def __call__(self):
        return self.t


class Catalogs:
    def __init__(self, ollama, anthropic=None):
        self.lists = {"ollama-cloud": ollama, "anthropic-placeholder": anthropic}
        self.calls = 0

    async def __call__(self, conn):
        self.calls += 1
        models = self.lists.get(conn.name)
        return list(models) if models is not None else None


async def make(fake, cats, clock):
    cfg = config_mod.load(ROOT / "wuji.toml", env={"OLLAMA_API_KEY": "k", "WUJI_MLFLOW_URL": "http://mlflow.test"})
    client = fake.client()
    api = MlflowApi(client)
    plan = await reconcile(api, cfg, fetch_catalog=cats)
    return Syncer(api, cfg, plan, fetch_catalog=cats, clock=clock), client


async def test_unknown_model_triggers_one_sync_then_found():
    fake, clock = FakeMlflow(), Clock()
    cats = Catalogs(["glm-5.3", "gpt-oss:20b", "gemma4:31b", "deepseek-v4.1-flash"])
    syncer, client = await make(fake, cats, clock)
    async with contextlib.aclosing(client):
        cats.lists["ollama-cloud"].append("glm-6:big")  # the provider adds a model
        clock.t += MIN_RESYNC
        entry, on_demand = await syncer.ensure("glm-6:big", anthropic=False)
        assert entry.endpoint == "glm-6_big" and not on_demand
        assert fake.summary()["glm-6_big"] == ("glm-6:big", "ollama-cloud")
        assert syncer.index.resolve("glm-6:big") == entry


async def test_resync_is_rate_limited():
    fake, clock = FakeMlflow(), Clock()
    cats = Catalogs(["glm-5.3", "gpt-oss:20b", "gemma4:31b", "deepseek-v4.1-flash"])
    syncer, client = await make(fake, cats, clock)
    async with contextlib.aclosing(client):
        before = cats.calls
        for _ in range(5):
            assert await syncer.ensure("nonsense", anthropic=False) == (None, True)
        assert cats.calls == before  # synced at startup moments ago
        clock.t += MIN_RESYNC
        await syncer.ensure("nonsense", anthropic=False)
        assert cats.calls == before + 2  # one sync: both connections listed once


async def test_on_demand_creates_and_discards():
    fake, clock = FakeMlflow(), Clock()
    syncer, client = await make(fake, Catalogs(["glm-5.3", "gpt-oss:20b", "gemma4:31b",
                                                "deepseek-v4.1-flash"]), clock)
    async with contextlib.aclosing(client):
        # Anthropic's catalog is unreadable (no login configured): created on first call
        entry, on_demand = await syncer.ensure("claude-haiku-5-5", anthropic=True)
        assert on_demand and entry.endpoint == "claude-haiku-5-5"
        assert fake.summary()["claude-haiku-5-5"] == ("claude-haiku-5-5", "anthropic-placeholder")
        # ... and kept by later syncs, since there is no catalog to compare with
        await syncer.sync()
        assert "claude-haiku-5-5" in fake.summary()
        assert syncer.index.resolve("claude-haiku-5-5") is not None
        # A name the provider rejects is removed again.
        bad, _ = await syncer.ensure("claude-typo", anthropic=True)
        await syncer.discard(bad)
        assert "claude-typo" not in fake.summary()
        assert "wuji:claude-typo" not in {m["name"] for m in fake.models.values()}
        assert syncer.index.resolve("claude-typo") is None
        # Not for names outside the include pattern, nor on the other route.
        assert await syncer.ensure("gpt-5", anthropic=True) == (None, True)
        assert await syncer.ensure("claude-x", anthropic=False) == (None, True)


async def test_no_on_demand_when_catalog_was_read():
    fake, clock = FakeMlflow(), Clock()
    syncer, client = await make(fake, Catalogs(["glm-5.3"], anthropic=["claude-sonnet-5-5"]), clock)
    async with contextlib.aclosing(client):
        assert await syncer.ensure("claude-made-up", anthropic=True) == (None, True)
        assert "claude-made-up" not in fake.summary()


async def test_failed_sync_keeps_serving():
    fake, clock = FakeMlflow(), Clock()
    syncer, client = await make(fake, Catalogs(["glm-5.3"]), clock)
    async with contextlib.aclosing(client):
        n = len(syncer.index)
        client._transport = httpx.MockTransport(lambda request: httpx.Response(503))
        await syncer.sync()
        assert len(syncer.index) == n
