# AgentHost

A small HTTP service that creates and manages sandboxed Docker containers for coding agents. Each container ("AgentHost") boots into a Multica runtime with Claude Code, Codex and OpenCode installed, and its own Forgejo user and SSH key. AgentHost manages container lifecycles only. It does not run tasks or do orchestration; Multica does.

To audit it, read `agenthost/app.py` (the service), `agenthost/web.py` (the browser UI), `agenthost/images/` (Dockerfile and `entrypoint.sh`) and `.env`.

## What an agent gets

One image, `agenthost/agent`, built locally from `agenthost/images/Dockerfile`:

- **Tools:** Claude Code, Codex, OpenCode (npm) and the `multica` CLI (latest GitHub release, checksum-verified). All are installed under `/opt/agenthost`, owned by the agent user, so their self-updaters work. Nothing is pinned. `POST /images/rebuild` pulls the latest.
- **The whole machine:** the agent runs as `node` with passwordless `sudo` and a writable root filesystem, so it can `apt install` anything. Everything it installs survives stop/start and AgentHost restarts. Root-filesystem changes are lost only when the container is recreated (after an image rebuild or a spec change); `/home/node` is a volume that lives exactly as long as the agent: it is deleted with it.

On every start, `entrypoint.sh`:

1. Generates `~/.ssh/id_ed25519` (once).
2. If Forgejo is configured: registers that key on the agent's own Forgejo user, trusts Forgejo's SSH host key, sets git `user.name`/`user.email` to that user, and rewrites `https://git.lab.kpom.one/…` to SSH so clones and pushes need no password. `FORGEJO_TOKEN` is in the environment for API calls (opening PRs).
3. If Multica is configured: `multica login --token`, then runs `multica daemon start --foreground` as the container's main process with daemon ID `agenthost-<name>`, so restarts reattach to the same runtime. The daemon detects `claude`, `codex` and `opencode` and registers them. If login fails, the container exits and the error is in its logs.

Without `MULTICA_TOKEN` the container just idles, so you can `docker exec` in.

**Forgejo users.** On create, AgentHost uses `FORGEJO_ADMIN_TOKEN` to create user `agenthost-<name>` (full name `AgentHost <name>`) and mints it an access token (scope `all`, bounded by what that user may do). The admin token never enters a container. The agent's token is stored like any other secret. Give the agent access by adding its user as a collaborator, or to a team. Deleting an agent keeps its Forgejo user (and its history); recreating an agent with the same name reuses the user. AgentHost refuses to touch an existing Forgejo user it didn't create.

**Model providers.** Each CLI reads its own variables, so an agent's provider is just its `env`/`secrets`. The web UI's **Provider** selector fills them in from one pasted key:

| Provider | `secrets` | `env` | Configures |
|---|---|---|---|
| wuji (MLflow), *Claude Code* | – (set by AgentHost, see [wuji](#wuji-model-calls-through-mlflow)) | – | Claude Code |
| wuji (MLflow), *OpenCode* | – (set by AgentHost) | – | OpenCode |
| Claude, *Subscription token* | `CLAUDE_CODE_OAUTH_TOKEN` (`sk-ant-oat…`, from `claude setup-token`) | – | Claude Code |
| Claude, *API key* | `ANTHROPIC_API_KEY` (`sk-ant-api…`) | – | Claude Code |
| Ollama Cloud | `OLLAMA_API_KEY` and `ANTHROPIC_AUTH_TOKEN`, both the key from ollama.com → Settings → Keys | `ANTHROPIC_BASE_URL=https://ollama.com`; with a default model also `ANTHROPIC_MODEL` and `ANTHROPIC_DEFAULT_{OPUS,SONNET,HAIKU}_MODEL` | Claude Code, Codex, OpenCode |
| Manual | whatever you enter | whatever you enter | – |

How Ollama Cloud reaches each CLI (checked against docs.ollama.com and models.dev, and against the CLIs in the image in Dec 2026: Claude Code 2.1.346, Codex 0.177.4, OpenCode 1.19.6):

- **Claude Code** talks to Ollama's Anthropic-compatible API: `ANTHROPIC_BASE_URL=https://ollama.com` (no `/v1`; Claude Code appends `/v1/messages`) with the key as the bearer token `ANTHROPIC_AUTH_TOKEN`. Ollama has no Claude models, so set a default model (or a model on the agent in Multica); the `DEFAULT_*` variables also cover Claude Code's background calls, which would otherwise ask for a Haiku model.
- **OpenCode** has a built-in `ollama-cloud` provider (from models.dev) that reads `OLLAMA_API_KEY`. Pick models as `ollama-cloud/<model>` in Multica.
- **Codex** needs a provider in `~/.codex/config.toml` (Multica copies it into each task). While `OLLAMA_API_KEY` is set, `entrypoint.sh` writes one: provider `ollama-cloud`, `base_url = "https://ollama.com/v1"`, `env_key = "OLLAMA_API_KEY"`, `wire_api = "responses"`, and `model` = the default model. It only manages that file while the file starts with its marker line, so a config you write yourself is left alone, and it removes its own file when the key goes away.

### wuji: model calls through MLflow

[wuji](https://git.lab.kpom.one/kpom/wuji) is the proxy in front of MLflow's AI Gateway. An agent created with `"wuji": "claude"` or `"wuji": "opencode"` (the **wuji (MLflow)** provider in the UI) holds no provider key: every model call goes to wuji with the agent's own wuji token, and MLflow logs it, tagged with the agent's name.

- **Token per agent.** On create, AgentHost asks wuji for a token (`POST /tokens {"name": "<agent>"}` with `WUJI_ADMIN_TOKEN`) and stores it like any other secret. Deleting the agent revokes it (`DELETE /tokens/<id>`); a failed revoke is audited and does not block the delete. The admin token never enters a container.
- **Every wuji agent** gets `WUJI_URL` (`WUJI_AGENT_URL`), `WUJI_TOKEN` and `WUJI_OPENCODE_MODELS`. `entrypoint.sh` writes an OpenCode provider `wuji` into `~/.config/opencode/opencode.json` (base URL `$WUJI_URL/gateway/openai/v1`, the token as the API key, `X-Multica-Agent` and `X-Multica-Run-Id` headers). The file reads both values from the environment, so it holds no secret. It goes there, not in `OPENCODE_CONFIG_CONTENT`, because the Multica daemon sets that variable itself. Same ownership rule as the Codex file: a file you wrote yourself is never touched.
- **Claude Code agents** (`"claude"`) also get `ANTHROPIC_BASE_URL=$WUJI_URL/gateway/anthropic`, `ANTHROPIC_CUSTOM_HEADERS` (`X-Wuji-Token`, `X-Multica-Agent`), default models `praxis-claude-sonnet`/`praxis-claude-opus`, and the Claude subscription login `CLAUDE_CODE_OAUTH_TOKEN` from AgentHost's `.env`. There is no API key: MLflow cannot hold a subscription login, so the container sends it and MLflow forwards it unchanged. The login is never shown in the UI or API. The agent's env may override the model variables but not the others.
- **Model names are MLflow endpoint names.** In Multica, set a Claude Code agent's model to `praxis-claude-sonnet` / `praxis-claude-opus` (or leave it empty), and an OpenCode agent's to `wuji/praxis-xl` etc. A vendor name like `claude-opus-5-5` has no endpoint and fails.
- **Networking.** Agents reach wuji on the agents' network. AgentHost reaches wuji's token API on a private network, `agenthost-wuji` (`WUJI_CONTROL_NETWORK`), which wuji's compose joins; AgentHost does not join the agents' network, so agents can't reach its API.
- **Changing the login** in `.env` takes effect on each agent's next start or restart (its container is recreated with the new value).

Which model an agent uses is otherwise chosen in Multica. The agent page shows which provider an agent uses, worked out from its variable names, so it works for agents created through the API too.

## How it stays safe

- **No Docker options from callers.** A request is a small `Spec`: name, env, secrets, cpus, memory. Unknown fields are rejected, as are env names AgentHost sets itself (`MULTICA_TOKEN`, `FORGEJO_*`, …). `run()` builds every container from one fixed template.
- **Credentials can't go in `env`.** `env` is shown on the agent page and returned by the API, so names that look secret (`*_KEY`, `*_TOKEN`, `*_SECRET`, `*PASSWORD*`) are refused there with a pointer to `secrets`. This applies to the API as well as the UI.
- **Fixed container template:** uid 1000 with sudo *inside* the container, Docker's default capabilities minus `NET_RAW`, `MKNOD` and `AUDIT_WRITE`, default seccomp/AppArmor profiles, pids limit, CPU and memory limits (swap equal to memory). Exactly one mount: a named volume `agenthost-<name>-home` at `/home/node`. No bind mounts, no devices, no privileged mode, no host network/PID/IPC, no Docker socket. Containers join the dedicated `agenthost` bridge network.
- **The agent owns its container, not the host.** Root inside the container is what agents need to install things. Run Docker rootless (or with `userns-remap`) so container root maps to an unprivileged host user.
- **Ownership:** the service only touches containers named `agenthost-*` that carry the `agenthost.managed=true` label. A name that collides with an unmanaged container returns `409`.
- **One approved image**, built locally from `agenthost/images/`. No registry and no versions to manage.
- **Secrets** (yours, each agent's Forgejo and wuji tokens, `MULTICA_TOKEN`, the Claude login) are stored in the state file or `.env` (mode 0600). They are never returned by the API (only names are) and never written to the audit log. Values are redacted from the logs endpoint and from error messages. Anyone with host or Docker access can still read them with `docker inspect`.
- **Limits:** per-agent CPU and memory caps, a maximum agent count, and host-wide totals across all agents, all set in `.env`.
- **Auth:** a single bearer token (`AGENTHOST_TOKEN`), compared in constant time. The OpenAPI and docs pages are turned off.
- **Audit:** every mutation logs one JSON line to stdout (`docker logs agenthost`).

## Web UI

Open `/` (it redirects to `/ui/`) and log in with `AGENTHOST_TOKEN`. It lists agents with status and CPU/memory use (refreshing every 10 s), creates agents, and starts, stops, restarts and deletes them. Delete asks you to type the agent's name. There is also a button to rebuild the image. The UI is `agenthost/web.py`: no JavaScript and no template engine. Every action calls the same function as the API, so it can do nothing the API can't, and it is audited the same way.

**New agent** asks for a name, CPUs, memory and a **Provider** (see [Model providers](#what-an-agent-gets) for what each one sets):

- **Claude:** choose *Subscription token* (default) or *API key* and paste it. The prefix is checked (`sk-ant-oat…` / `sk-ant-api…`): pasting an API key as a subscription token, or the other way round, is refused with a message naming the right auth type.
- **Ollama Cloud:** paste the API key; optionally a default model (e.g. `glm-5.3`).
- **Manual:** the free-form Environment and Credentials fields, one `NAME=value` per line.

The provider is picked with a radio group and CSS. Only the chosen provider's fields are submitted to the API, so leftovers in another panel (say an `ANTHROPIC_BASE_URL` typed into Manual) can't leak into a Claude agent. Key fields are password fields; whitespace and line breaks around or inside a pasted key are removed. The agent page shows which provider was used.

- **Session:** logging in sets a signed cookie that expires after 8 h (`HttpOnly; SameSite=Strict; Path=/ui`, plus `Secure` when the request came over HTTPS). The cookie is derived from `AGENTHOST_TOKEN`, so rotating the token logs everyone out. A UI session is not an API credential.
- **Serve it over HTTPS** behind the reverse proxy. Plain HTTP works (e.g. on the LAN), but then the token and session cookie cross the network in clear text. Behind a proxy, set `FORWARDED_ALLOW_IPS` (read by uvicorn) to the proxy's address so `X-Forwarded-Proto: https` is trusted and the cookie gets `Secure`.
- POSTs from another origin are refused. Pages are sent with a strict CSP, `X-Frame-Options: DENY` and `no-store`.
- Credentials are never shown again after saving (only their names), and they are not put back into the form when it is redisplayed with an error. That includes an Environment line whose name looks secret: it is refused and dropped from the redisplayed form.

## API

All endpoints need `Authorization: Bearer $AGENTHOST_TOKEN`.

| Method | Path | |
|---|---|---|
| `GET` | `/agents` | list with status and CPU/memory usage |
| `POST` | `/agents` | create and start from a spec |
| `GET` | `/agents/{name}` | one agent |
| `POST` | `/agents/{name}/start` · `/restart` | start / restart; the container is recreated only if its config or the image changed |
| `POST` | `/agents/{name}/stop` | stop |
| `DELETE` | `/agents/{name}` | remove the container and its home volume (the Forgejo user is kept) |
| `GET` | `/agents/{name}/logs?tail=200` | container logs with secrets redacted |
| `POST` | `/images/rebuild` | rebuild the agent image with the latest upstream CLIs; each agent is recreated with it on its next start/restart |

```sh
curl -H "Authorization: Bearer $T" -X POST localhost:8000/agents -H 'content-type: application/json' -d '{
  "name": "tim-1", "secrets": {"CLAUDE_CODE_OAUTH_TOKEN": "..."}, "cpus": 2, "memory_mb": 4096
}'
```

Responses include `forgejo_user` (the agent's Forgejo login) but never its token.

Failed provisioning returns `502` with the redacted Docker error. The agent is kept, with that error in `last_error`.

## Behaviour on restart

The state lives in `/data/agents.json`. When the service starts, it builds the image if missing and starts **every** agent (recreating only those whose config or image changed). Agents created by an older version lose their `runtime`/`provider_url`/`model` fields, get a Forgejo user if Forgejo is configured, and move to the new image; the old per-runtime images (`agenthost/claude-code`, …) can be removed with `docker image rm`. Containers also use `restart: always`, so they come back with the Docker daemon even before AgentHost is up.

To work inside an agent, SSH to the host and run `docker exec -it agenthost-<name> bash`. No sshd runs in the agents.

## Deploy

```sh
cp .env.example .env          # set AGENTHOST_TOKEN (openssl rand -hex 32), limits, MULTICA_TOKEN, FORGEJO_ADMIN_TOKEN
docker compose up -d --build  # first start builds the agent image (a few minutes)
```

After editing `.env`, run `docker compose up -d` again. `docker compose restart` keeps the old environment, so changed limits would not take effect. The effective limits are logged at startup (`docker compose logs agenthost | grep limits:`).

On rootless Docker, set `DOCKER_SOCKET=/run/user/<uid>/docker.sock` and make sure cgroup v2 `cpu`/`memory` delegation is enabled. Without it, Docker can't enforce CPU and memory limits.

## Tests

Integration tests against the local Docker daemon, with a stand-in image and a stub Forgejo. They use the `ahtest` prefix and clean up after themselves:

```sh
uv venv && uv pip install -r requirements.txt pytest httpx && PYTHONPATH=. .venv/bin/pytest -q tests
```
