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

**Model calls.** Every agent's model calls go through wuji to MLflow; there is no provider choice. See [wuji](#wuji-model-calls-through-mlflow). An agent's `env`/`secrets` are for anything else it needs (e.g. `OPENAI_API_KEY` for Codex, which does not go through wuji yet).

### wuji: model calls through MLflow

[wuji](https://git.lab.kpom.one/kpom/wuji) is the proxy in front of MLflow's AI Gateway. No agent holds a provider key: every model call goes to wuji with the agent's own wuji token, and MLflow logs it, tagged with the agent's name.

- **Required.** Without `WUJI_URL` and `WUJI_ADMIN_TOKEN`, creating an agent is refused (`422`) and existing agents fail to start with that error on their page.
- **Token per agent.** On create (or the first start of an agent created by an older version), AgentHost asks wuji for a token (`POST /tokens {"name": "<agent>"}` with `WUJI_ADMIN_TOKEN`) and stores it like any other secret. Deleting the agent revokes it (`DELETE /tokens/<id>`); a failed revoke is audited and does not block the delete. The admin token never enters a container.
- **Every agent** gets `WUJI_URL` (`WUJI_AGENT_URL`) and `WUJI_TOKEN`. `entrypoint.sh` writes an OpenCode provider `wuji` into `~/.config/opencode/opencode.json` (base URL `$WUJI_URL/gateway/openai/v1`, the token as the API key, `X-Multica-Agent` and `X-Multica-Run-Id` headers), with the models wuji lists at `GET $WUJI_URL/gateway/openai/v1/models`; the first one is OpenCode's default. The list is read on every container start, so a model a provider adds shows up on the agent's next start or restart; if wuji can't be reached, the list from the previous start is kept. The file reads the address and token from the environment, so it holds no secret. It goes there, not in `OPENCODE_CONFIG_CONTENT`, because the Multica daemon sets that variable itself. It only manages that file while it starts with its marker line, so a file you wrote yourself is never touched.
- **Claude Code** in every agent is configured too: `ANTHROPIC_BASE_URL=$WUJI_URL/gateway/anthropic`, `ANTHROPIC_CUSTOM_HEADERS` (`X-Wuji-Token`, `X-Multica-Agent`), and, when set in AgentHost's `.env`, the Claude subscription login `CLAUDE_CODE_OAUTH_TOKEN`. Without it, Claude Code can't make calls but OpenCode still works. There is no API key: MLflow cannot hold a subscription login, so the container sends it and MLflow forwards it unchanged. The login is never shown in the UI or API. No model is set, so Claude Code uses its own defaults; the agent's env may set `ANTHROPIC_MODEL` and friends but not the other variables.
- **Models are the providers' own names, and nothing here lists them.** wuji serves every model its providers offer. In Multica, set a Claude Code agent's model to e.g. `claude-opus-5-5` (or leave it empty), and an OpenCode agent's to e.g. `wuji/glm-5.3` or `wuji/gpt-oss:20b`. The older names (`praxis-xl`, `praxis-claude-opus`, …) still work while wuji keeps them as aliases.
- **Networking.** Agents reach wuji on the agents' network. AgentHost reaches wuji's token API on the control plane, `agenthost-control` (`WUJI_CONTROL_NETWORK`), which wuji's compose also joins; AgentHost does not join the agents' network, so agents can't reach its API.
- **Changing the login** in `.env` takes effect on each agent's next start or restart (its container is recreated with the new value).

Which model an agent uses is otherwise chosen in Multica.

## How it stays safe

- **No Docker options from callers.** A request is a small `Spec`: name, env, secrets, cpus, memory. Unknown fields are rejected, as are env names AgentHost sets itself (`MULTICA_TOKEN`, `FORGEJO_*`, …). `run()` builds every container from one fixed template.
- **Credentials can't go in `env`.** `env` is shown on the agent page and returned by the API, so names that look secret (`*_KEY`, `*_TOKEN`, `*_SECRET`, `*PASSWORD*`) are refused there with a pointer to `secrets`. This applies to the API as well as the UI.
- **Fixed container template:** uid 1000 with sudo *inside* the container, Docker's default capabilities minus `NET_RAW`, `MKNOD` and `AUDIT_WRITE`, default seccomp/AppArmor profiles, pids limit, CPU and memory limits (swap equal to memory). Exactly one mount: a named volume `agenthost-<name>-home` at `/home/node`. No bind mounts, no devices, no privileged mode, no host network/PID/IPC, no Docker socket. Containers join the dedicated `agenthost` bridge network.
- **The agent owns its container, not the host.** Root inside the container is what agents need to install things. Run Docker rootless (or with `userns-remap`) so container root maps to an unprivileged host user.
- **Ownership:** the service only touches containers named `agenthost-*` that carry the `agenthost.managed=true` label. A name that collides with an unmanaged container returns `409`.
- **One approved image**, built locally from `agenthost/images/`. No registry and no versions to manage.
- **Secrets** (yours, each agent's Forgejo and wuji tokens, `MULTICA_TOKEN`, the Claude login) are stored in the state file or `.env` (mode 0600). They are never returned by the API (only names are) and never written to the audit log. Values are redacted from the logs endpoint and from error messages. Anyone with host or Docker access can still read them with `docker inspect`.
- **Limits:** per-agent CPU and memory caps, a maximum agent count, and host-wide totals across all agents, all set in `.env`.
- **Auth:** a single bearer token (`AGENTHOST_TOKEN`), compared in constant time. The OpenAPI and docs pages are turned off. One exception: `GET /heartbeat` answers without the token, for the Northworld home page (the front door proxies it). It reports states only — compose services (name, state, health; set `AGENTHOST_HEARTBEAT_STACK` to name the stack, else it is detected), agent names, statuses and capacity in use — never env, secrets, error texts or logs.
- **Audit:** every mutation logs one JSON line to stdout (`docker logs agenthost`).

## Web UI

Open `/` (it redirects to `/ui/`) and log in with `AGENTHOST_TOKEN`. It lists agents with status and CPU/memory use (refreshing every 10 s), creates agents, and starts, stops, restarts and deletes them. Delete asks you to type the agent's name. There is also a button to rebuild the image. The UI is `agenthost/web.py`: no JavaScript and no template engine. Every action calls the same function as the API, so it can do nothing the API can't, and it is audited the same way.

**New agent** asks for a name, CPUs, memory, and optional Environment and Credentials (one `NAME=value` per line; credentials are write-only). There is no provider to choose: every agent uses wuji.

- **Session:** logging in sets a signed cookie that expires after 8 h (`HttpOnly; SameSite=Strict; Path=/ui`, plus `Secure` when the request came over HTTPS). The cookie is derived from `AGENTHOST_TOKEN`, so rotating the token logs everyone out. A UI session is not an API credential.
- **Signed in by a proxy:** a request carrying the API's own header, `Authorization: Bearer $AGENTHOST_TOKEN`, is logged in to the UI as well, with no cookie and no Log out button. This is how Northworld's front door signs you in when your browser has signed in on its home page. Browsers never send this header by themselves, and another site can't make them (that would need CORS, which AgentHost doesn't offer).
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

To run all of Northworld on one machine (Forgejo, Multica, MLflow, wuji and this service, with the starting agents) from one compose file, see [kpom/northworld](https://git.lab.kpom.one/kpom/northworld). To deploy just this service next to existing ones:

```sh
cp .env.example .env          # set AGENTHOST_TOKEN (openssl rand -hex 32), limits, MULTICA_TOKEN, FORGEJO_ADMIN_TOKEN
docker compose up -d --build  # first start builds the agent image (a few minutes)
```

wuji deploys from its own repo and joins both networks. Start it **after** this compose,
which creates the `agenthost-control` network (the rookery creates the agents' network):

```sh
cd ../wuji && docker compose up -d --build
```

After editing `.env`, run `docker compose up -d` again. `docker compose restart` keeps the old environment, so changed limits would not take effect. The effective limits are logged at startup (`docker compose logs agenthost | grep limits:`).

On rootless Docker, set `DOCKER_SOCKET=/run/user/<uid>/docker.sock` and make sure cgroup v2 `cpu`/`memory` delegation is enabled. Without it, Docker can't enforce CPU and memory limits.

## Tests

Integration tests against the local Docker daemon, with a stand-in image and a stub Forgejo. They use the `ahtest` prefix and clean up after themselves:

```sh
uv venv && uv pip install -r requirements.txt pytest httpx && PYTHONPATH=. .venv/bin/pytest -q tests
```
