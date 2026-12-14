"""Reconcile tests against an in-memory fake of MLflow's gateway API.

An optional integration test runs against a real MLflow server when
WUJI_TEST_MLFLOW_URL points at a disposable one (it creates endpoints there).
"""

import itertools
import os
from pathlib import Path

import httpx
import pytest

from wuji import config as config_mod
from wuji.mlflow_api import MlflowApi
from wuji.reconcile import ReconcileError, reconcile

ROOT = Path(__file__).resolve().parent.parent
EXPECTED = {
    "praxis-small": ("gpt-oss:20b", "ollama-cloud"),
    "praxis-fast": ("gemma4:31b", "ollama-cloud"),
    "praxis-large": ("deepseek-v4.1-flash", "ollama-cloud"),
    "praxis-xl": ("glm-5.3", "ollama-cloud"),
    "praxis-claude-sonnet": ("claude-sonnet-5-5", "anthropic-placeholder"),
    "praxis-claude-opus": ("claude-opus-5-5", "anthropic-placeholder"),
}


class FakeMlflow:
    """Just enough of the MLflow 3.17 gateway REST API."""

    def __init__(self):
        self.ids = itertools.count(1)
        self.secrets: dict[str, dict] = {}
        self.models: dict[str, dict] = {}
        self.endpoints: dict[str, dict] = {}
        self.writes: list[str] = []

    def _mapping(self, md_id):
        md = self.models[md_id]
        return {"model_definition_id": md_id, "model_definition": md, "linkage_type": "PRIMARY"}

    def handler(self, request: httpx.Request) -> httpx.Response:
        import json

        p = request.url.path.removeprefix("/api/3.0/mlflow/gateway/")
        body = json.loads(request.content) if request.content else {}
        if request.method != "GET":
            self.writes.append(p)
        if p == "secrets/list":
            return httpx.Response(200, json={"secrets": list(self.secrets.values())})
        if p == "secrets/create":
            sid = f"s-{next(self.ids)}"
            self.secrets[sid] = {
                "secret_id": sid,
                "secret_name": body["secret_name"],
                "provider": body["provider"],
                "auth_config": body.get("auth_config", {}),
                "_value": body["secret_value"],
            }
            return httpx.Response(200, json={"secret": self.secrets[sid]})
        if p == "secrets/update":
            s = self.secrets[body["secret_id"]]
            if "secret_value" in body:
                s["_value"] = body["secret_value"]
            if "auth_config" in body:
                s["auth_config"] = body["auth_config"]
            return httpx.Response(200, json={"secret": s})
        if p == "model-definitions/list":
            return httpx.Response(200, json={"model_definitions": list(self.models.values())})
        if p in ("model-definitions/create", "model-definitions/update"):
            mid = body.get("model_definition_id") or f"d-{next(self.ids)}"
            md = self.models.get(mid, {"model_definition_id": mid, "name": body.get("name")})
            md.update({k: body[k] for k in ("secret_id", "provider", "model_name")})
            md["secret_name"] = self.secrets[body["secret_id"]]["secret_name"]
            self.models[mid] = md
            return httpx.Response(200, json={"model_definition": md})
        if p == "endpoints/list":
            for e in self.endpoints.values():
                e["model_mappings"] = [self._mapping(m) for m in e["_md"]]
            return httpx.Response(200, json={"endpoints": list(self.endpoints.values())})
        if p == "endpoints/create":
            eid = f"e-{next(self.ids)}"
            self.endpoints[eid] = {
                "endpoint_id": eid,
                "name": body["name"],
                "_md": [c["model_definition_id"] for c in body["model_configs"]],
                "experiment_id": str(next(self.ids)),
                "usage_tracking": body.get("usage_tracking", True),
            }
            return httpx.Response(200, json={"endpoint": self.endpoints[eid]})
        if p == "endpoints/update":
            e = self.endpoints[body["endpoint_id"]]
            e["_md"] = [c["model_definition_id"] for c in body["model_configs"]]
            e["usage_tracking"] = body.get("usage_tracking", e["usage_tracking"])
            return httpx.Response(200, json={"endpoint": e})
        if p == "endpoints/delete":
            del self.endpoints[body["endpoint_id"]]
            return httpx.Response(200, json={})
        return httpx.Response(404, json={"error": p})

    def summary(self):
        out = {}
        for e in self.endpoints.values():
            (md_id,) = e["_md"]
            md = self.models[md_id]
            out[e["name"]] = (md["model_name"], md["secret_name"])
        return out


def load_cfg(**env):
    return config_mod.load(ROOT / "wuji.toml", env={"OLLAMA_API_KEY": "k", **env})


async def run(fake, cfg, **kw):
    client = httpx.AsyncClient(base_url="http://mlflow", transport=httpx.MockTransport(fake.handler))
    async with client:
        return await reconcile(MlflowApi(client), cfg, **kw)


async def test_empty_server_gets_six_endpoints():
    fake = FakeMlflow()
    await run(fake, load_cfg())
    assert fake.summary() == EXPECTED
    assert all(e["usage_tracking"] for e in fake.endpoints.values())
    ollama = next(s for s in fake.secrets.values() if s["secret_name"] == "ollama-cloud")
    assert ollama["_value"] == {"api_key": "k"}
    assert ollama["auth_config"] == {"api_base": "https://ollama.com/v1"}


async def test_second_run_only_refreshes_keys():
    fake = FakeMlflow()
    await run(fake, load_cfg())
    fake.writes.clear()
    plan = await run(fake, load_cfg())
    assert fake.writes == ["secrets/update", "secrets/update"]
    assert all(a.startswith("update connection") for a in plan.actions)


async def test_missing_key_keeps_stored_one():
    fake = FakeMlflow()
    await run(fake, load_cfg())
    fake.writes.clear()
    plan = await run(fake, load_cfg(OLLAMA_API_KEY=""))
    assert "secrets/update" in fake.writes  # placeholder only
    assert any("OLLAMA_API_KEY not set" in w for w in plan.warnings)


async def test_missing_key_on_empty_server_fails():
    with pytest.raises(ReconcileError, match="OLLAMA_API_KEY"):
        await run(FakeMlflow(), load_cfg(OLLAMA_API_KEY=""))


async def test_drift_is_corrected_and_foreign_endpoints_untouched():
    fake = FakeMlflow()
    await run(fake, load_cfg())
    # Someone edits praxis-xl by hand and adds unrelated endpoints
    xl_md = next(m for m in fake.models.values() if m["name"] == "praxis-xl-model")
    xl_md["model_name"] = "something-else"
    fake.endpoints["e-jev"] = {
        "endpoint_id": "e-jev", "name": "jev-evaluator", "_md": [xl_md["model_definition_id"]],
        "experiment_id": "4", "usage_tracking": True,
    }
    fake.endpoints["e-old"] = {
        "endpoint_id": "e-old", "name": "praxis-trial-1", "_md": [xl_md["model_definition_id"]],
        "experiment_id": "5", "usage_tracking": True,
    }
    plan = await run(fake, load_cfg())
    assert fake.summary()["praxis-xl"] == ("glm-5.3", "ollama-cloud")
    assert "e-jev" in fake.endpoints and "e-old" in fake.endpoints
    assert any("praxis-trial-1" in w for w in plan.warnings)


async def test_prune_deletes_only_owned():
    import dataclasses

    fake = FakeMlflow()
    await run(fake, load_cfg())
    md = next(iter(fake.models))
    for eid, name in (("e-jev", "jev-evaluator"), ("e-old", "praxis-trial-1")):
        fake.endpoints[eid] = {"endpoint_id": eid, "name": name, "_md": [md],
                               "experiment_id": "9", "usage_tracking": True}
    await run(fake, dataclasses.replace(load_cfg(), prune=True))
    assert "e-jev" in fake.endpoints
    assert "e-old" not in fake.endpoints


async def test_dry_run_writes_nothing():
    fake = FakeMlflow()
    plan = await run(fake, load_cfg(), dry_run=True)
    assert fake.writes == []
    assert len([a for a in plan.actions if a.startswith("create endpoint")]) == 6


@pytest.mark.skipif(not os.environ.get("WUJI_TEST_MLFLOW_URL"), reason="needs a disposable MLflow")
async def test_against_real_mlflow():
    cfg = load_cfg(WUJI_MLFLOW_URL=os.environ["WUJI_TEST_MLFLOW_URL"])
    async with httpx.AsyncClient(base_url=cfg.mlflow_url, timeout=120) as c:
        api = MlflowApi(c)
        await reconcile(api, cfg)
        plan = await reconcile(api, cfg)
        assert all(a.startswith("update connection") for a in plan.actions)
        got = {
            e["name"]: (
                e["model_mappings"][0]["model_definition"]["model_name"],
                e["model_mappings"][0]["model_definition"]["secret_name"],
            )
            for e in await api.list_endpoints()
            if e["name"].startswith("praxis-")
        }
        assert got == EXPECTED
