# AgentHost

A small HTTP service that creates and manages sandboxed Docker containers for coding agents (Claude Code, Codex, OpenCode). It manages container lifecycles only. It does not run tasks or do orchestration.

To audit it, read `agenthost/app.py` (one file), `agenthost/images/Dockerfile` and `.env`.

## How it stays safe

- **No Docker options from callers.** A request is a small `Spec`: name, runtime, provider URL, model, env, secrets, cpus, memory. Unknown fields are rejected. `run()` builds every container from one fixed template.
- **Fixed container template:** non-root (uid 1000), read-only root filesystem, `cap_drop: ALL`, `no-new-privileges`, tmpfs `/tmp`, pids limit, CPU and memory limits (swap equal to memory). Exactly one mount: a named volume `agenthost-<name>-home` at `/home/node`. No bind mounts, no privileged mode, no host network, no Docker socket. Containers join the dedicated `agenthost` bridge network.
- **Ownership:** the service only touches containers named `agenthost-*` that carry the `agenthost.managed=true` label. A name that collides with an unmanaged container returns `409`.
- **Approved images only:** one image per runtime, built locally from `agenthost/images/Dockerfile` with the upstream npm package (`@anthropic-ai/claude-code`, `@openai/codex`, `opencode-ai`). No registry and no versions to manage.
- **Secrets** are stored in the state file (mode 0600). They are never returned by the API (only their names are) and never written to the audit log. Values are redacted from the logs endpoint and from error messages. Anyone with host or Docker access can still read them with `docker inspect`.
- **Limits:** per-agent CPU and memory caps, a maximum agent count, and host-wide totals across all agents, all set in `.env`.
- **Auth:** a single bearer token (`AGENTHOST_TOKEN`), compared in constant time. The OpenAPI and docs pages are turned off.
- **Audit:** every mutation logs one JSON line to stdout (`docker logs agenthost`).

## API

All endpoints need `Authorization: Bearer $AGENTHOST_TOKEN`.

| Method | Path | |
|---|---|---|
| `GET` | `/agents` | list with status and CPU/memory usage |
| `POST` | `/agents` | create and start from a spec |
| `GET` | `/agents/{name}` | one agent |
| `POST` | `/agents/{name}/start` · `/restart` | recreate the container from the stored spec (home volume kept) |
| `POST` | `/agents/{name}/stop` | stop |
| `DELETE` | `/agents/{name}?purge=true` | remove (`purge` also deletes the home volume) |
| `GET` | `/agents/{name}/logs?tail=200` | container logs with secrets redacted |
| `POST` | `/images/rebuild` | rebuild runtime images with the latest upstream CLIs; agents pick them up on restart |

```sh
curl -H "Authorization: Bearer $T" -X POST localhost:8000/agents -H 'content-type: application/json' -d '{
  "name": "tim-1", "runtime": "claude-code",
  "provider_url": "http://ollama.lan:11434", "model": "qwen3-coder:30b",
  "secrets": {"ANTHROPIC_API_KEY": "..."}, "cpus": 2, "memory_mb": 4096
}'
```

`provider_url` and `model` are always set as `AGENTHOST_PROVIDER_URL` and `AGENTHOST_MODEL`. They are also mapped onto the variables each runtime reads natively (`ANTHROPIC_BASE_URL` / `ANTHROPIC_MODEL` for Claude Code, `OPENAI_BASE_URL` for Codex). Anything else a runtime needs goes in `env` / `secrets`.

Failed provisioning returns `502` with the redacted Docker error. The agent is kept, with that error in `last_error`.

## Behaviour on restart

The state lives in `/data/agents.json`. When the service starts, it builds any missing images and (re)starts **every** agent from its stored spec. Containers also use `restart: always`, so they come back with the Docker daemon even before AgentHost is up.

To work inside an agent, SSH to the host and run `docker exec -it agenthost-<name> bash`. No sshd runs in the agents.

## Deploy

```sh
cp .env.example .env          # set AGENTHOST_TOKEN (openssl rand -hex 32) and limits
docker compose up -d --build  # first start builds the three runtime images (a few minutes)
```

On rootless Docker, set `DOCKER_SOCKET=/run/user/<uid>/docker.sock` and make sure cgroup v2 `cpu`/`memory` delegation is enabled. Without it, Docker can't enforce CPU and memory limits.

## Tests

Integration tests against the local Docker daemon. They use the `ahtest` prefix and clean up after themselves:

```sh
uv venv && uv pip install -r requirements.txt pytest httpx && .venv/bin/pytest -q tests
```
