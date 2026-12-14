"""Load wuji's configuration: the endpoints it owns in MLflow, plus runtime settings."""

from __future__ import annotations

import os
import tomllib
from dataclasses import dataclass, field
from pathlib import Path


class ConfigError(ValueError):
    pass


@dataclass(frozen=True)
class Connection:
    name: str
    provider: str
    api_base: str | None
    api_key: str | None  # resolved value; None when the env var is unset
    api_key_source: str  # for log messages only, never the value


@dataclass(frozen=True)
class Endpoint:
    name: str
    model: str
    connection: str


@dataclass(frozen=True)
class Config:
    mlflow_url: str
    owned_prefix: str
    prune: bool
    connections: dict[str, Connection] = field(default_factory=dict)
    endpoints: dict[str, Endpoint] = field(default_factory=dict)


def load(path: str | Path, env: dict[str, str] | None = None) -> Config:
    env = dict(os.environ) if env is None else env
    with open(path, "rb") as f:
        raw = tomllib.load(f)

    mlflow = raw.get("mlflow", {})
    url = env.get("WUJI_MLFLOW_URL") or mlflow.get("url")
    if not url:
        raise ConfigError("MLflow URL missing: set [mlflow].url or WUJI_MLFLOW_URL")
    prefix = mlflow.get("owned_prefix", "praxis-")
    if not prefix:
        raise ConfigError("[mlflow].owned_prefix must not be empty")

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
        connections[name] = Connection(
            name=name,
            provider=c["provider"],
            api_base=c.get("api_base"),
            api_key=value,
            api_key_source=source,
        )

    endpoints: dict[str, Endpoint] = {}
    for name, e in raw.get("endpoints", {}).items():
        if not name.startswith(prefix):
            raise ConfigError(f"endpoint {name!r} does not start with owned prefix {prefix!r}")
        for key in ("model", "connection"):
            if key not in e:
                raise ConfigError(f"endpoint {name!r}: {key} is required")
        if e["connection"] not in connections:
            raise ConfigError(f"endpoint {name!r}: unknown connection {e['connection']!r}")
        endpoints[name] = Endpoint(name=name, model=e["model"], connection=e["connection"])

    return Config(
        mlflow_url=url.rstrip("/"),
        owned_prefix=prefix,
        prune=bool(mlflow.get("prune", False)),
        connections=connections,
        endpoints=endpoints,
    )
