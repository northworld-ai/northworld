# Northworld in one compose file

`compose.yaml` runs all of Northworld on one Linux host: Forgejo, Multica, the MLflow AI Gateway, wuji, the Rookery, and a home page that links to each of them. On first start it also does the setup the guide used to leave to you: it generates every secret, creates the Forgejo admin and the Rookery's admin token, signs in to Multica to create the workspace and the agents' token, and lets wuji create the model routes in MLflow.

## Install

You need a Linux machine (a VM is fine) with Docker Engine 26 or later and Compose v2.30 or later. Rootless Docker is recommended; see [Host](#host).

```sh
mkdir northworld && cd northworld
curl -fsSLO https://git.lab.kpom.one/kpom/AgentHostRookery/raw/branch/main/northworld/compose.yaml
echo "NORTHWORLD_HOST=$(hostname -I | cut -d' ' -f1)" > .env
echo "DOCKER_SOCKET=$(docker context inspect -f '{{.Endpoints.docker.Host}}' | sed 's|^unix://||')" >> .env
docker compose up -d
```

The first start downloads and builds images, which takes a few minutes. When `up` returns, the services are running; the Rookery then builds the agent image, so its page takes a few more minutes to answer. To see the addresses and logins:

```sh
docker compose run --rm setup show
```

Then open `http://<NORTHWORLD_HOST>:8080`.

To let agents call models, add one or both of these to `.env` and run `docker compose up -d` again:

| Setting | What it's for |
|---|---|
| `OLLAMA_API_KEY` | OpenCode's routes (`praxis-small`, `praxis-fast`, `praxis-large`, `praxis-xl`). Stored in MLflow; never enters an agent. |
| `CLAUDE_CODE_OAUTH_TOKEN` | Claude Code's subscription login (`claude setup-token`). Every agent gets it, and its calls are still recorded in MLflow. |

`NORTHWORLD_HOST` must be an address that both your browser and the agent containers can reach (this machine's LAN IP or a DNS name for it), not `localhost`. Every other setting has a default and is listed in [`.env.example`](.env.example).

## What's where

| | Address | Login |
|---|---|---|
| Home | `http://HOST:8080` | none |
| Multica (task board) | `http://HOST:3000` | sign in as `admin@northworld.local`; the code arrives in the Inbox |
| Forgejo (git) | `http://HOST:3001`, SSH on port 2222 | `northworld` and the admin password |
| Inbox (Multica's mail) | `http://HOST:8025` | `northworld` and the admin password |
| MLflow (gateway and traces) | `http://HOST:5000` | `northworld` and the admin password |
| Rookery (agents) | `http://127.0.0.1:8000`, this host only | the Rookery token |

`docker compose run --rm setup show` prints the password and the token. From another machine, reach the Rookery through SSH: `ssh -L 8000:127.0.0.1:8000 <host>`, then open `http://localhost:8000`.

Multica sends its mail, including sign-in codes, to the Inbox, so no mail provider is needed and nothing leaves the host. To send real mail, set the `SMTP_*` settings.

## The first agent

1. Sign in to Multica and open the **Northworld** workspace.
2. In the Rookery, create an agent named `richard`. The Rookery creates the Forgejo user `agenthost-richard` and a wuji token for it, then starts the container `agenthost-richard`. The agent connects out to Multica as the runtime **richard**.
3. In Multica, create an agent on runtime **richard**. For Claude Code, set the model to `praxis-claude-sonnet` or `praxis-claude-opus`; for OpenCode, `wuji/praxis-xl`. These are MLflow route names; vendor model names have no route and fail.
4. In Forgejo, create a repository and add `agenthost-richard` as a collaborator.
5. Assign Richard a small issue that names the repository's clone URL.

Then try to break it, as in the guide: `docker exec -it agenthost-richard bash`.

## How the design holds

The guide's three rules, and what enforces each one here:

- **Nothing reaches in.** Agents publish no ports. The Rookery starts them on the `northworld-agents` network, and they connect out to Multica for work. The Rookery's API is published on `127.0.0.1` only and is on the `control` network, which agents aren't on.
- **Model calls leave through one gateway.** Only MLflow holds provider keys, and it is on the `models` network with wuji and the front door. Agents reach it only through wuji, with their own token. The front door asks for the admin login.
- **Code leaves through review.** Each agent pushes as its own non-admin Forgejo user, with only the access you give it.

The Rookery is the only container with the Docker socket. Each service mounts only its own part of the `secrets` volume:

| Secret | Held by |
|---|---|
| Admin password (Forgejo, Inbox, MLflow) | Forgejo, to create the admin account; the front door keeps only a bcrypt hash |
| Rookery token | Rookery |
| wuji admin token | Rookery and wuji |
| Forgejo admin token (scopes `write:admin`, `read:user`) | Rookery |
| Multica token for the agents' daemons | Rookery, and every agent |
| Multica JWT and VCS keys, database password | Multica (Postgres has only its password) |
| MLflow's key-encryption passphrase | MLflow |
| Provider keys, Claude login | your `.env`, then MLflow and the Rookery as in the guide |

The generated secrets are kept in the `northworld_secrets` volume, in a folder only the `setup` container mounts. Anyone with access to the host or to Docker can read all of them, as the guide says.

## Running it

```sh
docker compose ps                      # what's up
docker compose logs -f rookery         # one service's logs (agents: docker logs agenthost-<name>)
docker compose up -d                   # after editing .env
docker compose pull --ignore-buildable && docker compose build --pull && docker compose up -d   # update
docker compose down                    # stop the services (agents keep running)
```

- **Agents** are started by the Rookery, not by Compose, so `docker compose down` doesn't stop them and reports that `northworld-agents` is still in use. Stop or delete agents in the Rookery first if you want them gone.
- **Data** is in Docker volumes named `northworld_*`. `docker compose down -v` deletes all of them, including every repository, issue and secret.
- **Setup runs on every `up`.** It changes nothing that already exists, so re-running is safe. If `multica-init` or `forgejo-init` fails, `up` stops with its error; `docker compose logs multica-init` shows why, and `docker compose up -d` tries again.

## Host

- Run Docker rootless, or with `userns-remap`, so root inside an agent is an unprivileged user on the host. With rootless Docker, set `DOCKER_SOCKET` (the install lines above do), and enable cgroup v2 CPU and memory delegation, or agent limits are not enforced.
- Docker bypasses host firewalls such as ufw. The public ports listen on `NORTHWORLD_BIND` (all interfaces by default); set it to the LAN address if the machine has a public one.
- Everything is plain HTTP, for a trusted network. For TLS, put your own reverse proxy in front; the addresses in this file would then need to change to `https`.

## Not covered

- The Rookery and wuji are built from `git.lab.kpom.one`, so the host must be able to reach it (or set `ROOKERY_SOURCE` and `WUJI_SOURCE` to other copies).
- MLflow routes are the ones wuji manages (`praxis-*`). Add others in the MLflow UI.
- Docker access means access to every secret, as in the guide.

## Testing

`./test.sh` checks this folder without a Docker daemon: the compose file parses, the networks, ports and socket are where the design says, and the scripts embedded in it lint and run. It needs the `docker` CLI with Compose; it uses `shellcheck` and `caddy` when they are installed.
