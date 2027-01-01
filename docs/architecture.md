# The Rookery's four roles

The Rookery (`rookery/agenthost/`) runs each agent with four services. Each sits behind one module, its role: the **forge** (`forge.py`, Forgejo), the **board** (`board.py`, Multica), the **gateway** (`gateway.py`, wuji and MLflow) and the **fleet** (`fleet.py`, Docker). The rest of the code calls the roles and never a service by name:

- `setup.py` puts the setup steps in order;
- `app.py` is the API;
- `web.py` is the UI;
- `dreams/` does the dreams.

`rookery/tests/test_seams.py` checks this. Only `forge.py` names Forgejo in its code (its names, comments and docstrings), and only `board.py` names Multica. The exceptions are `config.py`, which reads `.env`, and the docs. What the code shows people still names the services: UI text, error texts, state keys such as `"forgejo"`, step names such as `multica_agent`, and names on the wire. The goldens hold those fixed.

Every role is required. `config.py` lists their settings in `REQUIRED`, and the Rookery won't start without them: it names each one that is missing. Northworld always sets them all. `MLFLOW_URL` is the one exception: without it, dreams are off.

## What every role offers

These are plain modules with the same small set of names. There are no base classes and no plugins. The fleet is the base layer: the others build on it, and it knows nothing of them.

| Name | What it is for |
|---|---|
| `enroll(n, a)` | its part of setup step 1: the agent's own credential with this service |
| `agent_env(n, a)` | its variables in the agent's container (`setup.container_env` joins them) |
| `summary(a)` | its words in step 1's detail on the agent page |
| `CREDENTIAL`, `retire(n, a)` | on delete: the key in the agent's record, what it is, and how it stops working |
| `archive(n)` | on delete, after that: make read-only what it keeps for history |
| `SOURCES` | its snapshot sources (`dreams/snapshot.py:Source`) |

The roles also supply steps 2 to 4: `forge.TEAM`, `board.AGENT` and `forge.DREAMS`. The order of everything lives in one place each:

- **Step 1** enrolls the agent with the forge, then the gateway, then the board, and then `fleet.run` starts its container.
- **The container's environment** is the board's variables, then the forge's, then the gateway's.
- **Delete** retires the credentials in the same order as step 1, then archives (`app.delete_agent`).
- **The snapshot** reads the gateway's model calls first, which tell the board's source which issues to read. Then come the forge's source and the home listing (`dreams/bedtime.py:SNAPSHOT_SOURCES`).

## Forge: Forgejo

**Must provide:**
- an identity per agent: a user, with a token its git uses;
- the agent's SSH key on that user;
- a team the user joins;
- a private dreams repository per agent that only the Rookery can write to, with a commit API and an archive download;
- PR reads, done as the agent, for the snapshot.

**Settings:** `FORGEJO_URL`, `FORGEJO_ADMIN_TOKEN`, `FORGEJO_TEAM` (and `FORGEJO_TEAM_TOKEN`), `FORGEJO_DREAMS_ORG`, `FORGEJO_DREAMS_TOKEN`, `FORGEJO_SSH_PORT`.

**Forgejo-specific today, and hard to replace:**
- **Agents are users an admin makes.** The Rookery creates each one, sets a one-time password, and mints its token signed in as that user. On delete it locks the user and keeps its history. GitHub has no users an admin can make: each agent would be a machine account made by hand, or a GitHub App, and "one identity per agent" would have to be designed again.
- **The admin registers keys on other users** (`/admin/users/{user}/keys`).
- **The forge's own APIs:** the dreams organisation belongs to a user of its own; Forgejo's multi-file commit (`POST …/contents`) and its archive download; the PR search (`/repos/issues/search?type=pulls&created=true`).
- **Outside the Rookery:** `images/entrypoint.sh` sets git up from the `FORGEJO_*` variables. The agents' door carries Forgejo's SSH. `bootstrap/forgejo-init.sh` and Forgejo's theme are also Forgejo's.

## Board: Multica

**Must provide:**
- a runtime account per agent: a member of the workspace, with an expiring token that only works in that workspace, which the agent's daemon registers with;
- agent registration: an agent that issues can be assigned to, made by that account on the runtime its container registers, with the runtime shared with you;
- claimed tasks: what the agent's daemon holds now, so bedtime stops it only when it's idle;
- issue reads, for the snapshot.

**Settings:** `MULTICA_SERVER_URL`, `MULTICA_TOKEN`, `MULTICA_WORKSPACE`, and the optional `MULTICA_API_URL`, `MULTICA_API_CONTAINER`, `MULTICA_PAT_DAYS`, `MULTICA_RUNTIME_WAIT` and `MULTICA_CODE_WAIT`.

**Multica-specific today, and hard to replace:**
- **Multica's daemon runs inside every agent's container.** The image ships it and `entrypoint.sh` starts it. Another board needs its own runner in the image.
- **Accounts are made through sign-in codes.** The Rookery reads them from the logs of Multica's API container, which only works when Multica has no email set up, and only through the Docker socket.
- **The provider table names Multica's runtime providers** (`multica_provider` in `providers.toml`).
- **Traces are tagged with Multica's names.** wuji tags each trace from the `X-Multica-*` headers the agent's runtimes send (the Rookery and `entrypoint.sh` set those headers up). The gateway's source and the activity Dreamer read the `multica.issue` tag.
- **Bedtime's freeze relies on Multica's behaviour:** its claimed-task states (`CLAIMED`), and that it hands a claimed task that never started to the daemon again.

## Gateway: wuji and MLflow

**Must provide:**
- tokens: wuji issues and revokes one for each agent and each model Dreamer, on an admin API agents can't reach;
- every model call goes through wuji, with that token;
- trace reads from MLflow: experiments, a trace search by the `wuji.token` tag, and fetching traces in batches.

**Settings:** `WUJI_URL`, `WUJI_ADMIN_TOKEN` (and `WUJI_ADMIN_URL`, `WUJI_AGENT_URL`), each agent-held secret the provider table names (`CLAUDE_CODE_OAUTH_TOKEN`), and `MLFLOW_URL`, which dreams need.

## Fleet: Docker

**Must provide:**
- containers: one per agent, from the fixed template in `run()`, which gets its environment from `setup.container_env`;
- volumes: the agent's home, its copy of the dreams repository, and its snapshot;
- one-shot containers: the SSH key pair, the home listing, and a volume job that fills a volume from a tar;
- the Dreamers' containers (`dreams/dreamers.py`).

**Settings:** the `AGENTHOST_*` limits, prefix and network.

Docker is the most deeply built in. The guarantees in `agenthost/__init__.py` are written as Docker options. Bedtime pauses an agent with Docker's freezer, and the heartbeat reads compose's labels.
