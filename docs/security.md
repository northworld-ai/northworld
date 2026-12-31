# How Northworld stays safe

**Treat what you give an agent as public.** Agents can reach the internet, by design. Northworld controls what an agent holds, not where it can send it.

The [field guide](field-guide.pdf) ([HTML](field-guide.html)) explains the intent, the threat model and the boundaries, and says what each one is: enforced, or yours to set. This page is the reference behind it: what enforces each rule, what each part can reach, and who holds which secret.

The three rules, and what enforces each:

- **Nothing reaches in.** Both ports, web and git SSH, are bound to `127.0.0.1`, so nothing here is reachable from any network the machine is on, unless you widen the bind address. Agents publish nothing, and they get their work by connecting out to Multica.
- **Model calls go through one gateway.** Only MLflow holds provider keys, and only wuji calls it. Each agent has its own wuji token, and every call made through it is recorded in MLflow, tagged by agent. Nothing stops an agent calling a provider directly with a credential it holds: which credentials those are is in [where model credentials live](credentials.md).
- **Code returns as pull requests, and the gate is yours on most repositories.** Each agent is an ordinary Forgejo user in the `agents` team. The team can write to the organisation's repositories, and cannot create repositories or administer anything. Setup protects `main` on `northworld/starter` only: no direct push, one approval, and only you merge. In every other repository an agent can push to `main` until you protect it.

**What does leave:** model calls, through the gateway; code, as pull requests; and anything else an agent can send over the internet.

## What each part can reach

- **Agents** are on their own network. There they find two things:
  - **the agents' door**, a second front door that serves only `multica.` and `git.`, plus Forgejo's SSH;
  - **wuji**, for model calls: its gateway, and nothing else of it. wuji's token admin API (issuing and revoking the agents' tokens) is a listener of its own on the control network, which only wuji and the Rookery are on, so no address or port of wuji an agent can reach answers it.

  They can't reach the Rookery, MLflow or the home page: nothing on their network answers for those. They can't read the sign-in codes either: with no email, those are printed to `multica-api`'s logs, which only the host can read. Agents share that one network with each other, and nothing listens inside an agent unless the agent starts it. The network is a plain bridge, not an internal one: no rule stops an agent reaching a service on the host, your LAN or a VPN, if your routing and firewall allow it.

  Each agent's Multica daemon signs in as its **own runtime account** (`runtime-<name>`, a plain member of the Northworld workspace and nothing else), with a workspace-bound, expiring token the Rookery mints. Nothing an agent can read — env, files, volumes — can act as you, reach another workspace, mint Multica tokens, or drive another agent's runtime.
- **Your front door** is the only thing on the web port, and it speaks only HTTP. The git SSH port is Forgejo's SSH server, which lets in only registered keys. Neither is on the agents' network.
- **Signing you in** depends on one thing only: the `northworld_you` cookie (see [Sign in once](using.md#sign-in-once)). The front door hands it out for your password or the sign-in link, and its key is in the front door's share of the secrets alone, so an agent can't get it: not from the home page, the heartbeat or any log. It is `SameSite=Strict` and `HttpOnly`, so a website you visit can't send it along to act as you, and a page can't read it. The agents' door never signs anyone in, and it strips `X-WEBAUTH-USER`.
- **The Rookery** is the only container with the Docker socket and the Forgejo admin token, and the only one that reaches wuji's token admin API (on the control network, with the wuji admin token). It is also, with wuji and your door, the only one that reaches MLflow, which has no login: it reads an agent's own model calls there for the agent's dreams (see [Dreams](using.md#dreams)). Its page asks for its own token. One exception: its `/heartbeat` — service and agent states and capacity, nothing sensitive — answers without the token, and your front door proxies it to the home page. It is not on the agents' network, so no agent can read it. Its own rules are [below](#the-rookery).
- **Secrets.** Each service mounts only its own share of the `secrets` volume:

  | Secret | Held by |
  |---|---|
  | Your password | Forgejo, to set it; the front door keeps only a bcrypt hash |
  | Sign-in key (the `northworld_you` cookie) | the front door |
  | Rookery token | Rookery; agents-init, to add the starting agents; the front door, to sign you in |
  | wuji admin token | Rookery and wuji |
  | Forgejo admin token (`write:admin`, `read:user`) | Rookery |
  | Forgejo team token (`write:organization`, `read:user`) | Rookery, to add agents to the team |
  | Forgejo dreams token (`rookery-dreams`'s: `write:organization`, `write:repository`, `read:user`) | Rookery, to write each agent's dreams repository; never an agent container |
  | Rookery's Multica token | Rookery (it also creates the Multica agents and the runtime accounts) and agents-init (never an agent container) |
  | Each model Dreamer's wuji token (`dreamer:<name>`, e.g. `summary`'s) | the Rookery, which issues it when the Dreamer is first turned on and revokes it once the Dreamer is gone from the dreamers folder; that Dreamer's own `dreamer` container, while it runs. Never an agent container |
  | Each agent's Multica token (`runtime-<name>`, workspace-bound, expiring) | its own agent's daemon, in its home volume; the Rookery, which mints it and revokes it on delete |
  | Your browser's Multica token | multica-init, which mints it, and the front door |
  | Multica keys, database password | Multica (Postgres has only its password) |
  | MLflow's key-encryption passphrase | MLflow |
  | Model credentials | your `.env`; each then goes only to the service that holds it (next table) |

  <!-- providers:model-credentials:begin (generated by providers/render.py; edit providers/providers.toml) -->

  | Model credential | Held by |
  |---|---|
  | Claude Code login (`CLAUDE_CODE_OAUTH_TOKEN`) | your `.env`, then the Rookery, which gives it to every agent container whose harness uses it |
  | Ollama Cloud key (`OLLAMA_API_KEY`) | your `.env`, then wuji, which writes it into MLflow |
  | OpenAI API key (`OPENAI_API_KEY`) | your `.env`, then wuji, which writes it into MLflow |

  <!-- providers:model-credentials:end -->

## The Rookery

The Rookery's own guarantees are written once, in `rookery/agenthost/__init__.py`, and each names the function that enforces it: callers never pass Docker options, it touches only its own containers, secrets are never returned or logged, each agent's Forgejo user, SSH key, Multica account and wuji token are its own and are retired on delete, the dreams repository and `/dreams`, bedtime, and the Dreamers' template. To audit the Rookery, start there. The rest of its rules:

- **The container template.** uid 1000 with sudo *inside* the container, Docker's default capabilities minus `NET_RAW`, `MKNOD` and `AUDIT_WRITE`, default seccomp and AppArmor profiles, a pids limit, CPU and memory limits (swap equal to memory). Exactly two mounts: the named volume `agenthost-<name>-home` at `/home/node`, and the read-only copy of its dreams repository, `agenthost-<name>-dreams`, at `/dreams`. No bind mounts, no devices, no privileged mode, no host network, PID or IPC, no Docker socket. Containers join the agents' network only.
- **Credentials can't go in `env`.** `env` is shown on the agent page and returned by the API, so names that look secret (`*_KEY`, `*_TOKEN`, `*_SECRET`, `*PASSWORD*`) are refused there with a pointer to `secrets`, in the API as in the UI. So are the names the Rookery sets itself (`MULTICA_TOKEN`, `FORGEJO_*`, `WUJI_*`, …), and unknown fields in a request.
- **A name that collides** with a container the Rookery didn't make (no `agenthost.managed=true` label) answers `409`.
- **A Dreamer's build** runs with Docker's default build network, like the agent image's: it can reach the internet. Its containers can't.
- **One approved image**, built locally from `agenthost/images/`. No registry and no versions to manage. When `agenthost/images/` changes, the image is rebuilt on the next start, reusing cached layers, and each agent moves to it then.
- **Secrets** (yours, each agent's Forgejo, wuji and Multica tokens, the Rookery's Multica token, the Forgejo team and dreams tokens, the Claude login, the model Dreamers' wuji tokens) are in its state file and `dreamer-tokens.json` next to it (mode 0600), or in its environment. Values are also redacted from the logs endpoint and from error messages. Anyone with host or Docker access can still read them with `docker inspect`.
- **Limits:** per-agent CPU and memory caps, a maximum agent count, and host-wide totals across all agents, all set in `.env`.
- **Its API** takes one bearer token (`AGENTHOST_TOKEN`), compared in constant time. The OpenAPI and docs pages are turned off. One exception: `GET /heartbeat` answers without the token, for the home page (the front door proxies it). It reports states only: the compose services (name, state, health), agent names, statuses and capacity in use, and each provider's name, title, who holds its secret (`gateway` or `agent`) and whether it is on. Never env, secrets, error texts or logs.
- **Audit:** every change logs one JSON line to the Rookery's output (`just logs rookery`).

## What this doesn't protect against

- On Docker Desktop, every container shares one Linux VM, so the VM is the outer wall. On Linux, rootless Docker (or `userns-remap`) makes root inside an agent an unprivileged user on the host.
- Anyone who can run `docker` on this machine can read every secret.
- A backup (`just backup`) holds every secret, `.env` included. It is made readable by you alone; wherever you copy it, it is worth what `.env` and the secrets volume are.
- Anyone who uses your browser, signed in, is you everywhere. Sign out on the home page to stop that.
<!-- providers:against:begin -->
- The Claude Code login: MLflow cannot hold a subscription login, so every Claude Code agent's container holds this one. Its calls still go through wuji and are recorded, but nothing stops an agent calling Anthropic directly with it.
<!-- providers:against:end -->
- Agents can reach the internet, by design, and nothing outside the agents' network is blocked. Anything an agent holds, or can read, can leave that way. It holds its own revocable tokens (Forgejo, wuji, and its own Multica runtime account's — a plain member of this workspace, workspace-bound and expiring), plus any model credential agents hold (see [credentials](credentials.md)).
- Branch protection is on `starter` only. An agent can push straight to `main` of any other repository in the organisation.
- Only `just stop` stops the agents. `docker compose stop` or `down`, typed by hand, stops the services and leaves the agents running.

The [field guide](field-guide.pdf) covers these, and how to choose a setup around them.
