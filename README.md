# wuji

Forwarding proxy in front of the MLflow AI Gateway (`mlflow.lab.kpom.one`). Agents send
their model calls to `wuji`; `wuji` passes them to MLflow unchanged and makes sure each one
is recorded in MLflow with the agent and Multica run that made it.

```
agent (Claude Code / opencode) ──► wuji ──► MLflow AI Gateway ──► Anthropic / Ollama Cloud
                                     │            └─ writes a trace per call
                                     └─ tags that trace: multica.agent, multica.run_id, multica.issue
```

What `wuji` does:

- **Forwards** two routes, in the vendor's native format, unchanged:
  - `/gateway/anthropic/...` for Claude Code
  - `/gateway/openai/v1/...` for opencode (OpenAI-compatible passthrough)

  Everything else returns 404, including `/gateway/mlflow/v1`, which drops reasoning output.
- **Adds no provider keys.** MLflow holds them. On the Anthropic route `wuji` adds a dummy
  `x-api-key` when the caller sent none, so MLflow forwards Claude Code's own subscription
  login instead of swapping in its stored key.
- **Owns the gateway configuration.** On startup it makes MLflow match `wuji.toml`
  (connections, model definitions, endpoints). Only endpoints starting with `praxis-` are
  touched; anything else on the server (e.g. `jev-evaluator`) is left alone.
- **Labels every call** in MLflow's audit log (see below).
- `GET /health` (`/health?deep=1` also checks MLflow).

Out of scope here: tokens (PRAX-10) and context rewriting.

## Pointing an agent at wuji

| Runtime | Base URL | Model |
|---|---|---|
| opencode | `http://wuji:8080/gateway/openai/v1` | an endpoint name, e.g. `praxis-xl` |
| Claude Code | `http://wuji:8080/gateway/anthropic` | `praxis-claude-sonnet` / `praxis-claude-opus` |

opencode (`opencode.json`):

```json
{
  "provider": {
    "wuji": {
      "npm": "@ai-sdk/openai-compatible",
      "options": {
        "baseURL": "http://wuji:8080/gateway/openai/v1",
        "apiKey": "unused",
        "headers": {"X-Multica-Agent": "bernard-north", "X-Multica-Run-Id": "<run id>"}
      },
      "models": {"praxis-xl": {}}
    }
  },
  "model": "wuji/praxis-xl"
}
```

Claude Code (keeps its own `CLAUDE_CODE_OAUTH_TOKEN`; no `x-api-key` setting needed):

```
ANTHROPIC_BASE_URL=http://wuji:8080/gateway/anthropic
ANTHROPIC_MODEL=praxis-claude-sonnet
ANTHROPIC_DEFAULT_OPUS_MODEL=praxis-claude-opus
ANTHROPIC_DEFAULT_SONNET_MODEL=praxis-claude-sonnet
ANTHROPIC_DEFAULT_HAIKU_MODEL=praxis-claude-sonnet
ANTHROPIC_CUSTOM_HEADERS="X-Multica-Agent: bernard-north
X-Multica-Run-Id: <run id>
X-Multica-Issue: PRAX-6"
```

## Labels in the audit log

The runtime sends these request headers; `wuji` strips them before forwarding (MLflow passes
client headers on to the provider) and sets them as **tags** on the call's MLflow trace:

| Header | Trace tag |
|---|---|
| `X-Multica-Agent` | `multica.agent` |
| `X-Multica-Run-Id` | `multica.run_id` |
| `X-Multica-Issue` | `multica.issue` |
| (always) | `wuji.call_id`, `wuji.client` (user-agent product, e.g. `claude-cli`) |

How: MLflow 3.17's gateway does not copy request headers into its trace, except
`X-MLflow-Gateway-Caller`, which it stores as trace metadata `mlflow.gateway.caller`. `wuji`
sets that header to a unique `wuji/<call_id>` per call (opaque, because it also reaches the
provider), then, once the response has finished, finds the trace by that value and sets the
tags through MLflow's API (`PATCH /api/2.0/mlflow/traces/<id>/tags`). This normally lands
1–3 s after the call ends; if no trace shows up within ~30 s, `wuji` logs a warning and
the call is left untagged. Only calls that produce a trace are tagged
(`/v1/messages`, `chat/completions`, `responses`, `embeddings`).

Filter in the MLflow UI (Experiments → `gateway/praxis-…` → Traces → search box):

```
tags.`multica.agent` = 'bernard-north'
tags.`multica.run_id` = '<run id>'
tags.`multica.issue` = 'PRAX-6'
```

## Configuration

`wuji.toml` lists the connections and endpoints `wuji` owns. Environment:

| Variable | Default | |
|---|---|---|
| `OLLAMA_API_KEY` | — | Written into the `ollama-cloud` connection. If unset, the key already stored in MLflow is kept (required on an empty server). |
| `WUJI_MLFLOW_URL` | `[mlflow].url` | |
| `WUJI_CONFIG` | `wuji.toml` | |
| `WUJI_HOST` / `WUJI_PORT` | `0.0.0.0` / `8080` | |
| `WUJI_LOG_LEVEL` | `INFO` | |

```
wuji reconcile --dry-run   # show what would change in MLflow
wuji reconcile             # apply and exit
wuji serve                 # apply, then serve (default; what the container runs)
```

Stale `praxis-*` endpoints not in the config are reported, not deleted, unless
`prune = true`.

## Running

```
docker compose up -d --build
```

`compose.yml` publishes no ports: `wuji` is reachable only by containers on the same Docker
network as the agents (set `WUJI_AGENT_NETWORK` to the rookery's network name).

## Development

```
uv venv && uv pip install -e '.[dev]'
.venv/bin/pytest
# also against a disposable MLflow (creates endpoints there):
WUJI_TEST_MLFLOW_URL=http://127.0.0.1:5000 .venv/bin/pytest
```
