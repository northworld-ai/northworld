# wuji

Forwarding proxy in front of an MLflow AI Gateway you run. Agents send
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
- **Serves every model the providers offer, with no per-model config.** It asks each
  provider in `wuji.toml` for its model list and keeps one MLflow endpoint per model (see
  "Models" below). A model is chosen only where it is used, by the provider's own name.
- **Lists the models**: `GET /gateway/openai/v1/models` and `GET /gateway/anthropic/v1/models`
  (MLflow's gateway has neither).
- **Labels every call** in MLflow's audit log (see below).
- **Checks a token on every call** (see "Tokens" below). Calls without a valid
  token get 401 and never reach MLflow.
- `GET /health` (`/health?deep=1` also checks MLflow). Needs no token.

Out of scope here: context rewriting.

## Tokens

The forgejo pattern: the rookery asks `wuji` for a token, using `wuji`'s admin token, and
hands that token to the agent. One token per agent. Tokens can be revoked one at a time.

The token admin API is not on the gateway the agents call: it is a listener of its own,
on `WUJI_ADMIN_HOST:WUJI_ADMIN_PORT` (`127.0.0.1:8081` unless set), sharing the one token
list, so a token issued there works on the gateway at once. The gateway has no `/tokens`
at all. Bind it only where agents can't connect: in Northworld it is `wuji-admin:8081`, a
name wuji has on the control network alone, which the rookery is on and no agent is.

```
# issue (the token is shown once, here only)
curl -s -X POST http://wuji-admin:8081/tokens -H "Authorization: Bearer $WUJI_ADMIN_TOKEN" \
     -H 'content-type: application/json' -d '{"name": "bernard-north"}'
# -> {"id": "8986ddd15ea46261", "name": "bernard-north", "created_at": "...", "token": "wuji_..."}

# list (no token values)
curl -s http://wuji-admin:8081/tokens -H "Authorization: Bearer $WUJI_ADMIN_TOKEN"

# revoke one
curl -s -X DELETE http://wuji-admin:8081/tokens/8986ddd15ea46261 -H "Authorization: Bearer $WUJI_ADMIN_TOKEN"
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
| opencode | `http://wuji:8080/gateway/openai/v1` | any model the provider offers, e.g. `glm-5.3`, `gpt-oss:20b` |
| Claude Code | `http://wuji:8080/gateway/anthropic` | any Claude model, e.g. `claude-sonnet-5-5` (or Claude Code's default) |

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
      "models": {"glm-5.3": {}, "gpt-oss:20b": {}}
    }
  },
  "model": "wuji/glm-5.3"
}
```

`apiKey` is the agent's wuji token. `models` can be filled from
`GET /gateway/openai/v1/models`, which is what the rookery's `entrypoint.sh` does.

Claude Code (keeps its own `CLAUDE_CODE_OAUTH_TOKEN`; no `x-api-key` setting needed):

```
ANTHROPIC_BASE_URL=http://wuji:8080/gateway/anthropic
# optional; Claude Code's own default model names work as they are
ANTHROPIC_MODEL=claude-sonnet-5-5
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

Filter in the MLflow UI (Experiments → `gateway/<endpoint>` → Traces → search box):

```
tags.`multica.agent` = 'bernard-north'
tags.`multica.run_id` = '<run id>'
tags.`multica.issue` = 'PRAX-6'
```

## Models

`wuji.toml` lists **connections** (one per provider: provider, address, key variable), not
models. For each connection `wuji` reads the provider's model list and keeps one MLflow
endpoint per model:

- **OpenAI-compatible providers** (Ollama Cloud): `GET {api_base}/models`.
- **Anthropic**: its models API needs a credential. With `CLAUDE_CODE_OAUTH_TOKEN` (the
  Claude subscription login, `catalog_key_env`) in `wuji`'s `.env`, `wuji` reads the list.
  Without it, `on_demand = true` creates a Claude model's endpoint the first time it is
  called (names matching `include = "^claude-"` only), and deletes it again if Anthropic
  answers 404 for that name.
- `include` / `exclude` (regexes) on a connection limit which models are served.

**Names.** A consumer sends the provider's model name: `glm-5.3`, `gpt-oss:20b`,
`claude-sonnet-5-5`. MLflow endpoint names allow only letters, digits, `_`, `-` and `.`, so
`gpt-oss:20b` lives at the endpoint `gpt-oss_20b`; `wuji` rewrites `model` in the request
before forwarding, so consumers never see that. Either name works.

**When it syncs.** On startup; every `sync_interval` seconds (default 600); and when a call
names a model MLflow does not know, `wuji` syncs once (at most once a minute) and retries the
call, so a model a provider has just added works on first use.

**What it owns.** Endpoints whose model definition `wuji` created (named `wuji:<endpoint>`),
plus the names under `[aliases]`. Anything else on the server (e.g. `jev-evaluator`, or a
hand-made endpoint that happens to share a model's name) is never changed. With
`prune = true`, the endpoint of a model a provider no longer lists is deleted with its model
definition; a provider whose list cannot be read that round keeps all its endpoints.

**Aliases** are optional extra names pinned to a model, for re-pointing a name without
touching its users:

```toml
[aliases]
fast = "gpt-oss:20b"                      # the connection whose list has the model
smart = { model = "claude-opus-5-5", connection = "anthropic-placeholder" }
```

The shipped `wuji.toml` defines none.

`GET /gateway/openai/v1/models` (OpenAI format) and `GET /gateway/anthropic/v1/models`
(Anthropic format) list what each route can serve: aliases first, then each provider's
models. They need a wuji token, like every other route.

## Configuration

`wuji.toml` holds the connections and optional aliases. In Northworld it is not in the image: `compose.yaml` mounts the repository's `wuji/wuji.toml` at `/app/wuji.toml` (the default `WUJI_CONFIG`), and `providers/providers.py check` holds its connections to the provider table.

A connection whose `api_key_env` variable is unset, empty or `not-set` is **skipped** when MLflow doesn't already have it: wuji logs one warning, creates no endpoints for it, and the other connections and startup carry on. A connection MLflow already has keeps its stored key and its endpoints, as before. So a provider is switched on by setting its key and off by never setting one; there is no other switch.

Environment:

| Variable | Default | |
|---|---|---|
| `WUJI_ADMIN_TOKEN` | — | Required. Secret the rookery uses to issue and revoke tokens. At least 32 characters: `openssl rand -hex 32`. |
| `WUJI_TOKEN_FILE` | `tokens.json` | Issued tokens, hashed. `/data/tokens.json` in the container. |
| `OLLAMA_API_KEY` | — | Written into the `ollama-cloud` connection. If unset (or `not-set`), the key already stored in MLflow is kept; with none stored the connection is skipped (see below). |
| `OPENAI_API_KEY` | — | Written into the `openai` connection, the same way. Its models are served on `/gateway/openai/v1/…`, including `/responses`, which is what Codex speaks. The key stays in MLflow; an agent never holds it. |
| `CLAUDE_CODE_OAUTH_TOKEN` | — | Optional. Only used to list Anthropic's models (see "Models"). Never written to MLflow. |
| `WUJI_SYNC_INTERVAL` | `[mlflow].sync_interval` (600) | Seconds between catalog syncs; `0` syncs only at startup and on unknown models. |
| `WUJI_MLFLOW_URL` | `[mlflow].url` | Required (or `[mlflow].url`): the MLflow server, e.g. `http://mlflow:5000` or `https://mlflow.example.com`. No default; without one `wuji` exits with an error before it makes any request. In the Northworld stack its compose sets `http://mlflow:5000`. |
| `WUJI_CONFIG` | `wuji.toml` | |
| `WUJI_HOST` / `WUJI_PORT` | `0.0.0.0` / `8080` | The gateway, which the agents call. |
| `WUJI_ADMIN_HOST` / `WUJI_ADMIN_PORT` | `127.0.0.1` / `8081` | The token admin API, and nothing else of wuji's: an address, or a name to bind to its addresses. Never where agents can connect. The port is not `WUJI_PORT`. |
| `WUJI_LOG_LEVEL` | `INFO` | |

```
wuji reconcile --dry-run   # show what would change in MLflow, and the models it would serve
wuji reconcile             # apply and exit
wuji serve                 # apply, then serve and keep syncing (default; what the container runs)
```

## Running

```
docker compose up -d --build
```

`.env` needs `WUJI_MLFLOW_URL` and `WUJI_ADMIN_TOKEN`, and at least one provider key such as `OLLAMA_API_KEY` or `OPENAI_API_KEY` (copy `.env.example`). `compose.yml` publishes no ports:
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

## License

[GNU AGPL-3.0](LICENSE).
