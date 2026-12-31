# SPDX-License-Identifier: AGPL-3.0-only
"""Reconcile tests against an in-memory fake of MLflow's gateway API, with fake catalogs.

An optional integration test runs against a real MLflow server when
WUJI_TEST_MLFLOW_URL points at a disposable one (it creates endpoints there).
"""

import dataclasses
import logging
import os
from pathlib import Path

import httpx
import pytest
from fake_mlflow import FakeMlflow

from wuji import catalog as catalog_mod
from wuji import config as config_mod
from wuji.mlflow_api import MlflowApi
from wuji.reconcile import ReconcileError, endpoint_name, reconcile

ROOT = Path(__file__).resolve().parent.parent
OLLAMA = ["gpt-oss:20b", "gemma4:31b", "deepseek-v4.1-flash", "glm-5.3", "kimi-k3"]
ALIASES = {
    "praxis-xl": ("glm-5.3", "ollama-cloud"),
    "praxis-large": ("deepseek-v4.1-flash", "ollama-cloud"),
    "praxis-fast": ("gemma4:31b", "ollama-cloud"),
    "praxis-small": ("gpt-oss:20b", "ollama-cloud"),
    "praxis-claude-sonnet": ("claude-sonnet-5-5", "anthropic-placeholder"),
    "praxis-claude-opus": ("claude-opus-5-5", "anthropic-placeholder"),
}
CATALOG_ENDPOINTS = {
    "gpt-oss_20b": ("gpt-oss:20b", "ollama-cloud"),
    "gemma4_31b": ("gemma4:31b", "ollama-cloud"),
    "deepseek-v4.1-flash": ("deepseek-v4.1-flash", "ollama-cloud"),
    "glm-5.3": ("glm-5.3", "ollama-cloud"),
    "kimi-k3": ("kimi-k3", "ollama-cloud"),
}


def load_cfg(**env):
    cfg = config_mod.load(ROOT / "wuji.toml", env={"OLLAMA_API_KEY": "k", "WUJI_MLFLOW_URL": "http://mlflow.test", **env})
    aliases = {n: config_mod.Alias(n, model, None if conn == "ollama-cloud" else conn) for n, (model, conn) in ALIASES.items()}
    return dataclasses.replace(cfg, aliases=aliases)


def load_plain(**env):
    """The shipped connections with no aliases, as Northworld runs them."""
    return dataclasses.replace(load_cfg(**env), aliases={})


def catalogs(ollama=OLLAMA, anthropic=None):
    lists = {"ollama-cloud": ollama, "anthropic-placeholder": anthropic}

    async def fetch(conn):
        models = lists.get(conn.name)
        return list(models) if models is not None else None

    return fetch


async def run(fake, cfg, fetch=None, **kw):
    async with fake.client() as client:
        return await reconcile(MlflowApi(client), cfg, fetch_catalog=fetch or catalogs(), **kw)


def test_endpoint_names_follow_mlflow_rules():
    assert endpoint_name("gpt-oss:20b") == "gpt-oss_20b"
    assert endpoint_name("deepseek-v4.1-flash") == "deepseek-v4.1-flash"
    assert endpoint_name("vendor/model:tag") == "vendor_model_tag"


async def test_empty_server_gets_one_endpoint_per_model_plus_aliases():
    fake = FakeMlflow()
    plan = await run(fake, load_cfg())
    assert fake.summary() == {**CATALOG_ENDPOINTS, **ALIASES}
    assert all(e["usage_tracking"] for e in fake.endpoints.values())
    assert {m["name"] for m in fake.models.values()} == {f"wuji:{n}" for n in fake.summary()}
    ollama = next(s for s in fake.secrets.values() if s["secret_name"] == "ollama-cloud")
    assert ollama["_value"] == {"api_key": "k"}
    # Consumers use the provider's names; the index maps them to endpoints.
    assert plan.index.resolve("gpt-oss:20b").endpoint == "gpt-oss_20b"
    assert plan.index.resolve("praxis-xl").model == "glm-5.3"
    names = [e.name for e in plan.index.entries]
    assert names[:6] == list(ALIASES)  # aliases first, in config order
    assert set(names[6:]) == set(OLLAMA)


async def test_second_run_writes_nothing_without_key_refresh():
    fake = FakeMlflow()
    await run(fake, load_cfg())
    fake.writes.clear()
    plan = await run(fake, load_cfg(), refresh_keys=False)
    assert fake.writes == [] and plan.actions == []
    plan = await run(fake, load_cfg())
    assert fake.writes == ["secrets/update", "secrets/update"]
    assert all(a.startswith("update connection") for a in plan.actions)


async def test_new_model_is_added_and_dropped_model_pruned():
    fake = FakeMlflow()
    await run(fake, load_cfg())
    plan = await run(fake, load_cfg(), catalogs(ollama=["glm-5.3", "gpt-oss:20b", "gemma4:31b",
                                                      "deepseek-v4.1-flash", "glm-5.4"]),
                     refresh_keys=False)
    s = fake.summary()
    assert s["glm-5.4"] == ("glm-5.4", "ollama-cloud")
    assert "kimi-k3" not in s
    assert "wuji:kimi-k3" not in {m["name"] for m in fake.models.values()}
    assert "delete endpoint kimi-k3 (ollama-cloud no longer offers 'kimi-k3')" in plan.actions
    assert plan.index.resolve("kimi-k3") is None and plan.index.resolve("glm-5.4")


async def test_without_prune_stale_endpoints_are_reported():
    fake = FakeMlflow()
    await run(fake, load_cfg())
    cfg = dataclasses.replace(load_cfg(), prune=False)
    plan = await run(fake, cfg, catalogs(ollama=OLLAMA[:4]))
    assert "kimi-k3" in fake.summary()
    assert any("kimi-k3 is stale" in w for w in plan.warnings)


async def test_unreadable_catalog_keeps_everything():
    fake = FakeMlflow()
    await run(fake, load_cfg())
    before = fake.summary()
    plan = await run(fake, load_cfg(), catalogs(ollama=None), refresh_keys=False)
    assert fake.summary() == before
    assert any("could not list its models" in w for w in plan.warnings)
    # Its endpoints are still served under the provider's names.
    assert plan.index.resolve("gpt-oss:20b").endpoint == "gpt-oss_20b"
    assert plan.index.resolve("praxis-xl") is not None


async def test_anthropic_catalog_when_readable():
    fake = FakeMlflow()
    plan = await run(fake, load_cfg(), catalogs(anthropic=["claude-sonnet-5-5", "claude-haiku-5-5"]))
    s = fake.summary()
    assert s["claude-haiku-5-5"] == ("claude-haiku-5-5", "anthropic-placeholder")
    assert s["claude-sonnet-5-5"] == ("claude-sonnet-5-5", "anthropic-placeholder")
    assert [e.name for e in plan.index.for_route(anthropic=True)] == [
        "praxis-claude-sonnet", "praxis-claude-opus", "claude-haiku-5-5", "claude-sonnet-5-5"]
    assert all(e.provider != "anthropic" for e in plan.index.for_route(anthropic=False))


async def test_foreign_endpoints_untouched():
    fake = FakeMlflow()
    await run(fake, load_cfg())
    fake.add_secret("typesafe-jev", "typesafe")
    fake.add_endpoint("jev-evaluator", "jev-evaluator-model", "jev-latest", "typesafe-jev")
    # someone hand-made an endpoint with a name a catalog model would get
    fake.add_endpoint("glm-5.4", "my-glm", "glm-5.4", "ollama-cloud")
    plan = await run(fake, load_cfg(), catalogs(ollama=OLLAMA + ["glm-5.4"]))
    s = fake.summary()
    assert s["jev-evaluator"] == ("jev-latest", "typesafe-jev")
    assert s["glm-5.4"] == ("glm-5.4", "ollama-cloud")
    assert {"jev-evaluator-model", "my-glm"} <= {m["name"] for m in fake.models.values()}
    assert any("glm-5.4 exists but was not created by wuji" in w for w in plan.warnings)
    assert not any("jev" in a or "glm-5.4" in a for a in plan.actions)


async def test_drift_is_corrected():
    fake = FakeMlflow()
    await run(fake, load_cfg())
    md = next(m for m in fake.models.values() if m["name"] == "wuji:glm-5.3")
    md["model_name"] = "something-else"
    await run(fake, load_cfg())
    assert fake.summary()["glm-5.3"] == ("glm-5.3", "ollama-cloud")


async def test_alias_without_catalog_entry_is_left_alone():
    fake = FakeMlflow()
    await run(fake, load_cfg())
    plan = await run(fake, load_cfg(), catalogs(ollama=["gpt-oss:20b", "gemma4:31b", "glm-5.3"]))
    s = fake.summary()
    assert s["praxis-large"] == ("deepseek-v4.1-flash", "ollama-cloud")  # untouched
    assert "deepseek-v4.1-flash" not in s  # the catalog endpoint itself is pruned
    assert any("praxis-large" in w and "no connection lists" in w for w in plan.warnings)
    assert plan.index.resolve("praxis-large").model == "deepseek-v4.1-flash"


async def test_removed_alias_is_pruned():
    fake = FakeMlflow()
    await run(fake, load_cfg())
    cfg = load_cfg()
    cfg = dataclasses.replace(cfg, aliases={k: v for k, v in cfg.aliases.items() if k != "praxis-xl"})
    await run(fake, cfg)
    assert "praxis-xl" not in fake.summary()
    assert "glm-5.3" in fake.summary()


async def test_include_exclude_and_name_clashes(tmp_path):
    cfg_file = tmp_path / "wuji.toml"
    cfg_file.write_text(
        '[mlflow]\nurl = "http://mlflow"\nprune = true\n'
        '[connections.oc]\nprovider = "ollama"\napi_base = "https://ollama.com/v1"\n'
        'api_key_env = "K"\ninclude = "^(glm|gpt)"\nexclude = "flash"\n'
    )
    cfg = config_mod.load(cfg_file, env={"K": "k"})

    async def fetch(conn):
        return ["glm-5.3", "glm-5.3-flash", "kimi-k3", "gpt-oss:20b", "gpt-oss_20b"]

    fake = FakeMlflow()
    plan = await run(fake, cfg, fetch)
    assert fake.summary() == {"glm-5.3": ("glm-5.3", "oc"), "gpt-oss_20b": ("gpt-oss:20b", "oc")}
    assert any("gpt-oss_20b" in w and "already" in w for w in plan.warnings)


OPENAI = ["gpt-5", "gpt-5-mini", "o3", "o4-mini", "codex-mini-latest", "gpt-4o", "gpt-4o-mini-tts",
          "gpt-4o-transcribe", "gpt-4o-realtime-preview", "gpt-4o-audio-preview", "gpt-image-1",
          "gpt-4o-search-preview", "gpt-3.5-turbo-instruct", "text-embedding-3-large", "omni-moderation-latest",
          "whisper-1", "dall-e-3", "tts-1", "sora-2", "babbage-002"]
OPENAI_KEPT = ["codex-mini-latest", "gpt-4o", "gpt-5", "gpt-5-mini", "o3", "o4-mini"]


def with_openai(ollama=OLLAMA, openai=OPENAI):
    base = catalogs(ollama)

    async def fetch(conn):
        return list(openai) if conn.name == "openai" else await base(conn)

    return fetch


@pytest.mark.parametrize("value", [None, "", "not-set"])
async def test_connection_without_a_key_is_skipped(value, caplog):
    """An unset key (or Northworld's `not-set`) leaves that provider off: no connection, no
    endpoints, no error, and the others carry on."""
    cfg = load_plain(**({} if value is None else {"OPENAI_API_KEY": value}), OLLAMA_API_KEY="")
    assert cfg.connections["openai"].api_key is None
    fake = FakeMlflow()
    plan = await run(fake, cfg, with_openai())
    assert plan.skipped == {"openai", "ollama-cloud"}
    assert [w for w in plan.warnings if "skipping it" in w and "OPENAI_API_KEY" in w] != []
    assert {s["secret_name"] for s in fake.secrets.values()} == {"anthropic-placeholder"}
    assert fake.summary() == {} and len(plan.index) == 0, "no endpoints at all, and no error"


async def test_only_the_provider_with_a_key_is_served():
    fake = FakeMlflow()
    plan = await run(fake, load_plain(OPENAI_API_KEY="sk-test", OLLAMA_API_KEY=""), with_openai())
    assert plan.skipped == {"ollama-cloud"}
    assert {e.connection for e in plan.index.entries} == {"openai"}
    assert sorted(fake.summary()) == OPENAI_KEPT
    openai = next(s for s in fake.secrets.values() if s["secret_name"] == "openai")
    assert openai["provider"] == "openai" and openai["_value"] == {"api_key": "sk-test"}
    assert plan.warnings == [w for w in plan.warnings if "ollama-cloud" in w], plan.warnings


async def test_openai_include_keeps_chat_and_responses_models():
    cfg = load_plain(OPENAI_API_KEY="sk-test")
    fake = FakeMlflow()
    await run(fake, cfg, with_openai())
    assert sorted(m for m, c in fake.summary().values() if c == "openai") == OPENAI_KEPT


async def test_openai_models_come_after_ollama_so_opencodes_default_is_unchanged():
    """The Rookery builds OpenCode's model list from this route and makes the first its default."""
    fake = FakeMlflow()
    plan = await run(fake, load_plain(OPENAI_API_KEY="sk-test"), with_openai())
    served = [e.name for e in plan.index.for_route(anthropic=False)]
    assert set(served[: len(OLLAMA)]) == set(OLLAMA)
    assert served.index("gpt-5") > max(served.index(m) for m in OLLAMA)
    plan_no_openai = await run(FakeMlflow(), load_plain(), with_openai())
    assert [e.name for e in plan_no_openai.index.for_route(anthropic=False)] == served[: len(OLLAMA)]


async def test_a_stored_connection_keeps_serving_when_its_key_goes_away():
    fake = FakeMlflow()
    await run(fake, load_plain(OPENAI_API_KEY="sk-test"), with_openai())
    plan = await run(fake, load_plain(OPENAI_API_KEY="not-set"), with_openai())
    assert "openai" not in plan.skipped
    assert any("OPENAI_API_KEY not set" in w and "keeping the key" in w for w in plan.warnings)
    assert sorted(m for m, c in fake.summary().values() if c == "openai") == OPENAI_KEPT
    openai = next(s for s in fake.secrets.values() if s["secret_name"] == "openai")
    assert openai["_value"] == {"api_key": "sk-test"}


async def test_an_alias_on_a_skipped_connection_is_left_out_not_fatal():
    cfg = load_cfg(OLLAMA_API_KEY="")
    aliases = {"fast": config_mod.Alias("fast", "gpt-oss:20b", "ollama-cloud")}
    plan = await run(FakeMlflow(), dataclasses.replace(cfg, aliases=aliases))
    assert any("alias fast" in w and "skipped" in w for w in plan.warnings)
    assert "fast" not in {e.name for e in plan.index.entries}


async def test_missing_key_keeps_stored_one():
    fake = FakeMlflow()
    await run(fake, load_cfg())
    plan = await run(fake, load_cfg(OLLAMA_API_KEY=""))
    assert any("OLLAMA_API_KEY not set" in w for w in plan.warnings)
    ollama = next(s for s in fake.secrets.values() if s["secret_name"] == "ollama-cloud")
    assert ollama["_value"] == {"api_key": "k"}


async def test_dry_run_writes_nothing():
    fake = FakeMlflow()
    plan = await run(fake, load_cfg(), dry_run=True)
    assert fake.writes == []
    assert len([a for a in plan.actions if a.startswith("create endpoint")]) == 11
    assert "create endpoint gpt-oss_20b (for gpt-oss:20b)" in plan.actions


@pytest.mark.parametrize("toml, match", [
    ('[connections.c]\nprovider = "anthropic"\napi_key = "x"\non_demand = true\n', "include"),
    ('[connections.c]\nprovider = "ollama"\napi_key = "x"\ncatalog = "magic"\n', "catalog"),
    ('[connections.c]\nprovider = "ollama"\napi_key = "x"\ninclude = "("\n', "regex"),
    ('[aliases]\n"bad:name" = "m"\n', "only letters"),
    ('[aliases]\nx = {model = "m", connection = "nope"}\n', "unknown connection"),
])
def test_config_errors(tmp_path, toml, match):
    f = tmp_path / "wuji.toml"
    f.write_text('[mlflow]\nurl = "http://m"\n' + toml.replace("[mlflow]\n", ""))
    with pytest.raises(config_mod.ConfigError, match=match):
        config_mod.load(f, env={})


@pytest.mark.parametrize("url", [None, "", "  "])
def test_shipped_config_needs_an_mlflow_url(url):
    env = {"OLLAMA_API_KEY": "k"} | ({} if url is None else {"WUJI_MLFLOW_URL": url})
    with pytest.raises(config_mod.ConfigError, match="WUJI_MLFLOW_URL"):
        config_mod.load(ROOT / "wuji.toml", env=env)


@pytest.mark.parametrize("url", ["mlflow:5000", "ftp://mlflow", "http://"])
def test_mlflow_url_must_be_http(url):
    with pytest.raises(config_mod.ConfigError, match="http"):
        load_cfg(WUJI_MLFLOW_URL=url)


def test_mlflow_url_from_env_or_file(tmp_path):
    assert load_cfg(WUJI_MLFLOW_URL="http://mlflow:5000/").mlflow_url == "http://mlflow:5000"
    f = tmp_path / "wuji.toml"
    f.write_text('[mlflow]\nurl = "https://mlflow.example.com"\n')
    assert config_mod.load(f, env={}).mlflow_url == "https://mlflow.example.com"
    assert config_mod.load(f, env={"WUJI_MLFLOW_URL": "http://mlflow:5000"}).mlflow_url == "http://mlflow:5000"


@pytest.mark.parametrize("command", ["serve", "reconcile"])
def test_no_mlflow_url_exits_before_any_request(monkeypatch, caplog, command):
    from wuji import __main__ as entry

    def no_network(*a, **kw):
        raise AssertionError("wuji made a request with no MLflow configured")

    monkeypatch.delenv("WUJI_MLFLOW_URL", raising=False)
    monkeypatch.setenv("WUJI_ADMIN_TOKEN", "x" * 32)
    monkeypatch.setattr(httpx, "AsyncClient", no_network)
    assert entry.main([command, "--config", str(ROOT / "wuji.toml")]) == 2
    assert "no MLflow server configured" in caplog.text


def test_shipped_config_has_no_per_model_entries():
    cfg = load_cfg()
    assert cfg.prune and set(cfg.connections) == {"ollama-cloud", "openai", "anthropic-placeholder"}
    anthropic = cfg.connections["anthropic-placeholder"]
    assert anthropic.catalog == "anthropic" and anthropic.catalog_key is None and anthropic.on_demand
    assert cfg.connections["ollama-cloud"].catalog == "openai"
    openai = cfg.connections["openai"]
    assert (openai.provider, openai.api_base, openai.api_key_source) == ("openai", "https://api.openai.com/v1", "$OPENAI_API_KEY")
    assert openai.api_key is None and openai.catalog == "openai"
    assert load_cfg(CLAUDE_CODE_OAUTH_TOKEN="sk-ant-oat01-x").connections[
        "anthropic-placeholder"].catalog_key == "sk-ant-oat01-x"


@pytest.mark.parametrize("value", [None, "", "not-set"])
def test_catalog_key_without_a_value_is_no_key(value):
    """A catalog_key_env that is unset, empty or Northworld's `not-set` gives no catalog key, the
    same as for api_key_env: the catalog is read without one (Anthropic's then can't be read)."""
    cfg = load_plain(**({} if value is None else {"CLAUDE_CODE_OAUTH_TOKEN": value}))
    anthropic = cfg.connections["anthropic-placeholder"]
    assert anthropic.catalog_key is None
    assert not catalog_mod.available(anthropic)


@pytest.mark.parametrize("value", [None, "", "not-set"])
async def test_openai_catalog_with_no_catalog_key_is_read_without_one(tmp_path, value):
    """The same for an OpenAI-style catalog: it is still listed, with no authorization header."""
    f = tmp_path / "wuji.toml"
    f.write_text('[mlflow]\nurl = "http://m"\n[connections.c]\nprovider = "ollama"\n'
                 'api_base = "https://ollama.test/v1"\napi_key_env = "KEY"\ncatalog_key_env = "LIST_KEY"\n')
    env = {"KEY": "k"} | ({} if value is None else {"LIST_KEY": value})
    conn = config_mod.load(f, env=env).connections["c"]
    assert conn.catalog_key is None
    seen = []

    def handler(request):
        seen.append(request)
        return httpx.Response(200, json={"data": [{"id": "glm-5.3"}]})

    async with httpx.AsyncClient(transport=httpx.MockTransport(handler)) as c:
        assert await catalog_mod.fetch(conn, c) == ["glm-5.3"]
    assert "authorization" not in seen[0].headers


async def test_reconcile_names_the_mlflow_version(caplog):
    """_reconcile_with_retry says which MLflow it talked to; a client passed in
    (tests) is used, not replaced."""
    from wuji.__main__ import _reconcile_with_retry

    caplog.set_level(logging.INFO, logger="wuji")
    fake = FakeMlflow()
    async with fake.client() as c:
        await _reconcile_with_retry(load_cfg(), client=c)
    assert "version 3.17.0" in caplog.text
    # No /version at all (an older MLflow): it says unknown, and reconciles anyway.
    class NoVersion(FakeMlflow):
        def handler(self, request):
            if request.url.path == "/version":
                return httpx.Response(404, json={"error": "no version here"})
            return super().handler(request)

    caplog.clear()
    async with NoVersion().client() as c:
        plan = await _reconcile_with_retry(load_cfg(), client=c)
    assert "version unknown" in caplog.text
    assert plan.index  # the reconcile still did its work


@pytest.mark.skipif(not os.environ.get("WUJI_TEST_MLFLOW_URL"), reason="needs a disposable MLflow")
async def test_against_real_mlflow():
    cfg = load_cfg(WUJI_MLFLOW_URL=os.environ["WUJI_TEST_MLFLOW_URL"])
    async with httpx.AsyncClient(base_url=cfg.mlflow_url, timeout=120) as c:
        api = MlflowApi(c)
        await reconcile(api, cfg, fetch_catalog=catalogs())
        plan = await reconcile(api, cfg, fetch_catalog=catalogs())
        assert all(a.startswith("update connection") for a in plan.actions)
        got = {
            e["name"]: (
                e["model_mappings"][0]["model_definition"]["model_name"],
                e["model_mappings"][0]["model_definition"]["secret_name"],
            )
            for e in await api.list_endpoints()
        }
        assert {**CATALOG_ENDPOINTS, **ALIASES}.items() <= got.items()
        # A model the provider dropped goes, with its model definition.
        await reconcile(api, cfg, fetch_catalog=catalogs(ollama=OLLAMA[:4]))
        assert "kimi-k3" not in {e["name"] for e in await api.list_endpoints()}
        assert "wuji:kimi-k3" not in {d["name"] for d in await api.list_model_definitions()}
