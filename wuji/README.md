# wuji

wuji is Northworld's model gateway: a forwarding proxy in front of the MLflow AI Gateway. Agents send their model calls to wuji with a token of their own; wuji passes them to MLflow unchanged, and makes sure each one is recorded in MLflow with the agent and Multica run that made it. It holds no provider key: MLflow does.

## Where its code is

| | |
|---|---|
| `src/wuji/__main__.py` | the command line: `serve` (the gateway and the token admin API) and `reconcile` |
| `src/wuji/proxy.py` | the gateway: the two routes it forwards, and the model lists |
| `src/wuji/tokens.py`, `admin.py` | the agents' tokens, and the token admin API |
| `src/wuji/tagging.py` | the labels on each call's trace |
| `src/wuji/catalog.py`, `reconcile.py`, `sync.py`, `mlflow_api.py` | the providers' models, kept in step with MLflow's endpoints |
| `src/wuji/config.py` | its settings and `wuji.toml` |
| `wuji.toml` | its connections, one per provider (Northworld mounts it) |
| `Dockerfile`, `pyproject.toml` | its image and package |
| `tests/` | its tests |

## More

- [wuji](../docs/wuji.md): its routes, tokens, pointing an agent at it, labels, models and configuration.
- [The Rookery](../docs/rookery.md#wuji-model-calls-through-mlflow): how each agent gets its token and is pointed at wuji.
- [Security](../docs/security.md) and [where model credentials live](../docs/credentials.md).
- [Development](../docs/development.md#testing): its tests.

## License

[GNU AGPL-3.0](../LICENSE).
