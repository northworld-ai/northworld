"""Load wuji's configuration: the provider connections it manages in MLflow, plus runtime settings.

There is no list of models. wuji asks each connection's provider for its model catalog and
keeps one MLflow endpoint per model (see reconcile.py). `[aliases]` optionally pins an extra
name to a model.
"""

from __future__ import annotations

import os
import re
import tomllib
from dataclasses import dataclass, field
from pathlib import Path
from urllib.parse import urlsplit


class ConfigError(ValueError):
    pass


# What MLflow 3.17 accepts as an endpoint name.
ENDPOINT_NAME = re.compile(r"^[A-Za-z0-9_.-]+$")
CATALOG_KINDS = ("openai", "anthropic", "none")
DEFAULT_SYNC_INTERVAL = 600.0


@dataclass(frozen=True)
class Connection:
    name: str
    provider: str
    api_base: str | None
    api_key: str | None  # resolved value; None when the env var is unset
    api_key_source: str  # for log messages only, never the value
    # How to list the provider's models: "openai" (GET {api_base}/models), "anthropic"
    # (Anthropic's models API) or "none".
    catalog: str = "openai"
    catalog_key: str | None = None  # credential used only to list models
    include: re.Pattern | None = None
    exclude: re.Pattern | None = None
    # When the catalog cannot be listed, create an endpoint the first time a model
    # matching `include` is called, and drop it again if the provider rejects the name.
    on_demand: bool = False

    def wants(self, model: str) -> bool:
        if self.include is not None and not self.include.search(model):
            return False
        return not (self.exclude is not None and self.exclude.search(model))


@dataclass(frozen=True)
class Alias:
    """An extra, stable name for a model, e.g. `praxis-xl` -> `glm-5.3`."""

    name: str
    model: str
    connection: str | None  # None: whichever connection's catalog offers the model


@dataclass(frozen=True)
class Config:
    mlflow_url: str
    prune: bool
    sync_interval: float = DEFAULT_SYNC_INTERVAL
    connections: dict[str, Connection] = field(default_factory=dict)
    aliases: dict[str, Alias] = field(default_factory=dict)


def _regex(conn: str, key: str, value) -> re.Pattern | None:
    if value is None:
        return None
    if not isinstance(value, str):
        raise ConfigError(f"connection {conn!r}: {key} must be a regular expression string")
    try:
        return re.compile(value)
    except re.error as e:
        raise ConfigError(f"connection {conn!r}: {key} is not a valid regex: {e}") from e


def load(path: str | Path, env: dict[str, str] | None = None) -> Config:
    env = dict(os.environ) if env is None else env
    with open(path, "rb") as f:
        raw = tomllib.load(f)

    if "endpoints" in raw:
        raise ConfigError(
            "[endpoints.*] is no longer supported: wuji now creates an endpoint for every model "
            "a connection's provider offers. Remove the [endpoints] tables; to keep a stable "
            "name, add it under [aliases] (e.g. praxis-xl = \"glm-5.3\")"
        )

    mlflow = raw.get("mlflow", {})
    if "owned_prefix" in mlflow:
        raise ConfigError(
            "[mlflow].owned_prefix is no longer used: wuji owns the endpoints whose model "
            "definition it created (named wuji:<endpoint>). Remove the setting"
        )
    # No default: wuji sends provider keys and agents' calls to this address, so it
    # is only ever one the operator chose.
    url = (env.get("WUJI_MLFLOW_URL") or mlflow.get("url") or "").strip()
    if not url:
        raise ConfigError(
            "no MLflow server configured: set WUJI_MLFLOW_URL (in .env, e.g. "
            "WUJI_MLFLOW_URL=http://mlflow:5000) or [mlflow].url in wuji.toml"
        )
    if urlsplit(url).scheme not in ("http", "https") or not urlsplit(url).hostname:
        raise ConfigError(f"MLflow URL must be an http:// or https:// address, got {url!r}")
    interval = env.get("WUJI_SYNC_INTERVAL") or mlflow.get("sync_interval", DEFAULT_SYNC_INTERVAL)
    try:
        interval = float(interval)
    except (TypeError, ValueError) as e:
        raise ConfigError(f"sync_interval must be a number of seconds, got {interval!r}") from e
    if interval < 0:
        raise ConfigError("sync_interval must not be negative (0 turns periodic sync off)")

    connections: dict[str, Connection] = {}
    for name, c in raw.get("connections", {}).items():
        if "provider" not in c:
            raise ConfigError(f"connection {name!r}: provider is required")
        if ("api_key" in c) == ("api_key_env" in c):
            raise ConfigError(f"connection {name!r}: set exactly one of api_key, api_key_env")
        if "api_key_env" in c:
            value = env.get(c["api_key_env"]) or None
            source = f"${c['api_key_env']}"
        else:
            value = c["api_key"]
            source = "literal in config"
        default_catalog = "anthropic" if c["provider"] == "anthropic" else "openai"
        catalog = c.get("catalog", default_catalog)
        if catalog not in CATALOG_KINDS:
            raise ConfigError(f"connection {name!r}: catalog must be one of {', '.join(CATALOG_KINDS)}")
        if "catalog_key_env" in c:
            catalog_key = env.get(c["catalog_key_env"]) or None
        elif catalog == "openai" and "api_key_env" in c:
            catalog_key = value  # the connection's own key; a literal api_key is a placeholder
        else:
            catalog_key = None
        include = _regex(name, "include", c.get("include"))
        on_demand = bool(c.get("on_demand", False))
        if on_demand and include is None:
            raise ConfigError(
                f"connection {name!r}: on_demand needs an include pattern, so only names that "
                "look like this provider's models create endpoints"
            )
        connections[name] = Connection(
            name=name,
            provider=c["provider"],
            api_base=c.get("api_base"),
            api_key=value,
            api_key_source=source,
            catalog=catalog,
            catalog_key=catalog_key,
            include=include,
            exclude=_regex(name, "exclude", c.get("exclude")),
            on_demand=on_demand,
        )

    aliases: dict[str, Alias] = {}
    for name, a in raw.get("aliases", {}).items():
        if not ENDPOINT_NAME.match(name):
            raise ConfigError(
                f"alias {name!r}: only letters, digits, '_', '-' and '.' are allowed (MLflow's rule)"
            )
        if isinstance(a, str):
            model, conn = a, None
        elif isinstance(a, dict) and isinstance(a.get("model"), str):
            model, conn = a["model"], a.get("connection")
        else:
            raise ConfigError(f'alias {name!r}: use "model" or {{model = "...", connection = "..."}}')
        if conn is not None and conn not in connections:
            raise ConfigError(f"alias {name!r}: unknown connection {conn!r}")
        aliases[name] = Alias(name=name, model=model, connection=conn)

    return Config(
        mlflow_url=url.rstrip("/"),
        prune=bool(mlflow.get("prune", False)),
        sync_interval=interval,
        connections=connections,
        aliases=aliases,
    )
