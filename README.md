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
- **Checks a token on every call** (see "Tokens" below). Calls without a valid
  token get 401 and never reach MLflow.
- `GET /health` (`/health?deep=1` also checks MLflow). Needs no token.

Out of scope here: context rewriting.

## Tokens

The forgejo pattern: the rookery asks `wuji` for a token, using `wuji`'s admin token, and
hands that token to the agent. One token per agent. Tokens can be revoked one at a time.

```
# issue (the token is shown once, here only)
curl -s -X POST http://wuji:8080/tokens -H "Authorization: Bearer $WUJI_ADMIN_TOKEN" \
     -H 'content-type: application/json' -d '{"name": "bernard-north"}'
# -> {"id": "8986ddd15ea46261", "name": "bernard-north", "created_at": "...", "token": "wuji_..."}

# list (no token values)
curl -s http://wuji:8080/tokens -H "Authorization: Bearer $WUJI_ADMIN_TOKEN"

# revoke one
curl -s -X DELETE http://wuji:8080/tokens/8986ddd15ea46261 -H "Authorization: Bearer $WUJI_ADMIN_TOKEN"
```

The agent sends its token as `X-Wuji-Token: wuji_...` on every call. On the OpenAI route
it can also be the API key (`Authorization: Bearer wuji_...`), which is what opencode
sends. `wuji` strips the token before forwarding, so it never reaches MLflow or a provider.
Claude Code's own `Authorization` (its subscription login) is left alone, which is why
Claude Code uses the header.

The list is kept in `WUJI_TOKEN_FILE` (`/data/tokens.json` in the container, on the
`wuji-data` volume). Only a SHA-256 hash of each token is stored. Each call's trace in
MLflow also gets a `wuji.token` tag with the token's name, which unlike the
`X-Multica-*` labels the agent cannot set for itself.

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
        "apiKey": "wuji_...",
        "headers": {"X-Multica-Agent": "bernard-north", "X-Multica-Run-Id": "<run id>"}
      },
      "models": {"praxis-xl": {}}
    }
  },
  "model": "wuji/praxis-xl"
}
```

`apiKey` is the agent's wuji token.

Claude Code (keeps its own `CLAUDE_CODE_OAUTH_TOKEN`; no `x-api-key` setting needed):

```
ANTHROPIC_BASE_URL=http://wuji:8080/gateway/anthropic
ANTHROPIC_MODEL=praxis-claude-sonnet
ANTHROPIC_DEFAULT_OPUS_MODEL=praxis-claude-opus
ANTHROPIC_DEFAULT_SONNET_MODEL=praxis-claude-sonnet
ANTHROPIC_DEFAULT_HAIKU_MODEL=praxis-claude-sonnet
ANTHROPIC_CUSTOM_HEADERS="X-Wuji-Token: wuji_...
X-Multica-Agent: bernard-north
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
| (always) | `wuji.call_id`, `wuji.token` (name of the token used), `wuji.client` (user-agent product, e.g. `claude-cli`) |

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
| `WUJI_ADMIN_TOKEN` | — | Required. Secret the rookery uses to issue and revoke tokens. At least 32 characters: `openssl rand -hex 32`. |
| `WUJI_TOKEN_FILE` | `tokens.json` | Issued tokens, hashed. `/data/tokens.json` in the container. |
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

`.env` needs `WUJI_ADMIN_TOKEN` and `OLLAMA_API_KEY`. `compose.yml` publishes no ports:
`wuji` is reached by container name on two networks — `agents` (`WUJI_AGENT_NETWORK`,
default `agenthost`) for agent model calls, and `control` (`WUJI_CONTROL_NETWORK`,
default `agenthost-control`) for the rookery's token API. Both are external: start the
rookery's compose first — it creates `control`, and the rookery creates `agents` once it
is up.

If the rookery runs on the host instead of in a container, it cannot join `control`:
uncomment the loopback-only `ports:` entry and set `WUJI_URL=http://127.0.0.1:18080`.

## Development

```
uv venv && uv pip install -e '.[dev]'
.venv/bin/pytest
# also against a disposable MLflow (creates endpoints there):
WUJI_TEST_MLFLOW_URL=http://127.0.0.1:5000 .venv/bin/pytest
```
