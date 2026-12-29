# Northworld

This repository runs all of Northworld on one computer, such as a work laptop: Forgejo (git), Multica (the task board), the MLflow AI Gateway, wuji, the Rookery, and a home page that links to them and shows a live heartbeat of what is running. It is one `compose.yaml`, plus `.env.example` and a `Justfile` for convenience. Nothing is reachable from the network. You and the agents use the same addresses.

## What you need

- **Docker.** On a Mac or Windows laptop, [Docker Desktop](https://www.docker.com/products/docker-desktop/). On Linux, Docker Engine 26 or later with Compose v2.30 or later. Apple Silicon is fine.
  - Give Docker about 4 CPUs, 8 GB of memory and 15 GB of disk.
- **[just](https://just.systems)** (optional; `brew install just`). Every recipe is a plain `docker compose` command, listed below, so you can skip it. On Windows, run it from WSL.
- **A model key.** A Claude subscription login (`claude setup-token`) or an Ollama Cloud key, or both.
- **Internet access.** The first start downloads images and builds the Rookery and wuji from source (`ROOKERY_SOURCE`, `WUJI_SOURCE`). After that, agents use it for model calls and package installs.

## Install

1. **Get it.** `git clone https://git.lab.kpom.one/kpom/northworld.git && cd northworld`. Only `compose.yaml` is required; `.env.example` and `Justfile` make it easier.
2. **Create your settings.** Run `just env`, which copies `.env.example` to `.env`. Then fill in:
   - **your name, email and password.** You use them in Forgejo, and your email to sign in to Multica.
   - **a model key**, `CLAUDE_CODE_OAUTH_TOKEN` and/or `OLLAMA_API_KEY`.
   - **`NORTHWORLD_AGENTS`**, the agents to start with. The default is `richard`.
3. **Point the names at this machine.** Run `just hosts`. It adds five lines to `/etc/hosts` and asks for your password once (sudo).
   - If you use a real domain instead (`NORTHWORLD_DOMAIN=northworld.example.com`), give it a wildcard DNS record pointing at `127.0.0.1` and skip this step.
4. **Start.** Run `just install`. The first start takes about 5–10 minutes. `just ps` shows progress. During that time it:
   - generates every internal secret, and gives each service only its own;
   - creates **your** Forgejo account (an admin), and the organisation `northworld` with an `agents` team that can write to every repository in it;
   - signs in to Multica as you and creates the **Northworld** workspace, which you own. With no email configured, Multica prints each one-time sign-in code to its logs; `just install` reads the newest one and hands it to `multica-init` (`just bootstrap` is that step on its own);
   - creates the model routes in MLflow;
   - builds the agent image, then creates each agent in `NORTHWORLD_AGENTS`. For each agent, that means its container, its Forgejo user in the `agents` team, and a Multica agent of the same name (Claude Code with `praxis-claude-sonnet`, or OpenCode with `wuji/praxis-xl` if there's no Claude login). `just logs agents-init` shows how far it got.
5. **Open `http://northworld.internal`.** `just show` prints every address, your login, and the newest sign-in code.

Without just, the same steps are:

```sh
cp .env.example .env    # then edit it
docker compose run --rm --no-deps setup hosts | sudo tee -a /etc/hosts
docker compose up -d
# once multica-init asks for a sign-in code (its line appears in `docker compose logs multica-api`):
docker compose logs -t multica-api | grep "Verification code"     # the newest code and its time
docker compose run --rm --no-deps setup signin-code <that code>
docker compose run --rm --no-deps setup show
```

## Use it

1. **Forgejo** (`http://git.northworld.internal`): create a repository in the **northworld** organisation and push to it:
   ```sh
   git push http://git.northworld.internal/northworld/myrepo.git main
   ```
   Every agent can work in every repository of that organisation, and nowhere else. To keep a repository away from the agents, create it under your own name instead.
2. **Multica** (`http://multica.northworld.internal`): sign in with your email. The one-time code is in the backend's logs: `just show` prints the newest one with its time (each lasts 10 minutes; ask for a fresh one on the login page, then `just show` again). Inviting someone to the workspace works the same way: their invitation link appears in `docker compose logs multica-api`. Write an issue that names the repository's URL and assign it to Richard.
3. The agent's pull request appears in Forgejo. Review it and merge.

The agent uses exactly the URL you wrote. Inside Docker, `multica.` and `git.` lead to the same services as in your browser.

## Addresses

| | Address | Login |
|---|---|---|
| Home | `http://northworld.internal` | none |
| Multica | `http://multica.northworld.internal` | your email; the code: `just show` |
| Forgejo | `http://git.northworld.internal`; SSH: `ssh://git@git.northworld.internal:80/…` | you |
| Rookery | `http://rookery.northworld.internal` | the Rookery token (`just show`) |
| MLflow | `http://mlflow.northworld.internal` | you |

Everything is on port 80, bound to `127.0.0.1`. If port 80 is taken, set `NORTHWORLD_PORT` (e.g. `8080`); every address then carries that port. Rootless Docker on Linux can't open port 80 until you allow it once: `echo net.ipv4.ip_unprivileged_port_start=80 | sudo tee /etc/sysctl.d/90-northworld.conf && sudo sysctl --system`.

The home page also shows a **heartbeat**: a dot per service and per agent, plus the capacity in use, refreshing every 30 s. It comes from the Rookery (it has the Docker socket), so a missing Rookery is itself shown as a red line.

## How it stays safe

The guide's three rules, and what enforces each:

- **Nothing reaches in.** The one port is bound to `127.0.0.1`, so nothing here is reachable from any network the machine is on. Agents publish nothing, and they get their work by connecting out to Multica.
- **Model calls leave through one gateway.** Only MLflow holds provider keys, and only wuji calls it. Each agent has its own wuji token, and every call is recorded in MLflow, tagged by agent.
- **Code leaves through review.** Each agent is an ordinary Forgejo user in the `agents` team. The team can write to the organisation's repositories, and cannot create repositories or administer anything. You review and merge.

What each part can reach:

- **Agents** are on their own network. There they find two things:
  - **the agents' door**, a second front door that serves only `multica.` and `git.`, plus Forgejo's SSH;
  - **wuji**, for model calls.
  
  They can't reach the Rookery, MLflow or the home page: nothing on their network answers for those. They can't read the sign-in codes either: with no email, those are printed to `multica-api`'s logs, which only the host can read. Agents do share that one network with each other, as in the guide, and nothing listens inside an agent unless the agent starts it.
- **Your front door** is the only thing on the published port. It is never on the agents' network.
- **The Rookery** is the only container with the Docker socket and the Forgejo admin token. Its page asks for its own token. One exception: its `/heartbeat` — service and agent states and capacity, nothing sensitive — answers without the token, and your front door proxies it to the home page. It is not on the agents' network, so no agent can read it.
- **Secrets.** Each service mounts only its own share of the `secrets` volume:

  | Secret | Held by |
  |---|---|
  | Your password | Forgejo, to set it; the front door keeps only a bcrypt hash |
  | Rookery token | Rookery, and agents-init, to create the starting agents |
  | wuji admin token | Rookery and wuji |
  | Forgejo admin token (`write:admin`, `read:user`) | Rookery |
  | Forgejo team token (`write:organization`, `read:user`) | agents-init, to add agents to the team |
  | Multica token | Rookery and every agent (agents-init uses it too) |
  | Multica keys, database password | Multica (Postgres has only its password) |
  | MLflow's key-encryption passphrase | MLflow |
  | Model keys | your `.env`, then MLflow (Ollama) and the Rookery (the Claude login) |

**What this doesn't protect against:**
- On Docker Desktop, every container shares one Linux VM, so the VM is the outer wall. On Linux, rootless Docker makes root inside an agent an unprivileged user on the host.
- Anyone who can run `docker` on this machine can read every secret.
- The Claude login is shared by every agent.
- Agents can reach the internet, by design. Anything an agent holds can leave that way. The agent holds only its own revocable tokens, the shared Multica token and the Claude login.

## Day to day

| just | docker compose | |
|---|---|---|
| `just install` | `env`, `hosts`, `up -d`, `bootstrap` | first run: settings, names, start, Multica sign-in |
| `just up` | `docker compose up -d` | start, or apply changes to `.env` (new agents included) |
| `just bootstrap` | `logs`, `run --rm --no-deps setup signin-code <code>` | hand multica-init the newest sign-in code |
| `just show` | `setup show`; `logs -t multica-api \| grep Verification` | addresses, your login, and the newest sign-in code with its time |
| `just ps` | `docker compose ps -a` | what's running |
| `just logs rookery` | `docker compose logs -f rookery` | a service's logs (an agent's: `docker logs agenthost-richard`) |
| `just update` | `pull --ignore-buildable`, `build --pull`, `up -d` | everything at its latest version |
| `just down` | `docker compose down` | stop the services. Agents keep running; stop them in the Rookery |
| `just destroy` | | delete everything: repositories, issues, agents, secrets |

- **Agents you remove** from `NORTHWORLD_AGENTS` aren't deleted. Delete them in the Rookery and in Multica.
- **Changing `NORTHWORLD_DOMAIN`, `NORTHWORLD_PORT`, your user or the organisation after the first start** isn't handled for you. Forgejo has already written addresses into clone URLs, and the accounts already exist. Settle them before the first `just up`.
- **Setup runs on every start** and changes nothing that already exists. If a step fails, `just ps` shows which one, `just logs <it>` shows why, and `just up` tries again.

## Testing

`./test.sh` checks this repository without a Docker daemon:

- the compose file parses, with no settings and with `.env.example`;
- there is exactly one published port, on `127.0.0.1`;
- agents share their network with only their door and wuji;
- the Docker socket and the names are where this README says;
- the home page's heartbeat is wired: the page reads `/heartbeat`, and the front door proxies it to the Rookery;
- the embedded scripts lint and run.

It needs the `docker` CLI with Compose. It uses `shellcheck`, `just` and a `caddy` built with caddy-l4 when they're installed.
