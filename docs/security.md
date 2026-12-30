# How Northworld stays safe

The guide's three rules, and what enforces each:

- **Nothing reaches in.** Both ports, web and git SSH, are bound to `127.0.0.1`, so nothing here is reachable from any network the machine is on. Agents publish nothing, and they get their work by connecting out to Multica.
- **Model calls leave through one gateway.** Only MLflow holds provider keys, and only wuji calls it. Each agent has its own wuji token, and every call is recorded in MLflow, tagged by agent.
- **Code leaves through review.** Each agent is an ordinary Forgejo user in the `agents` team. The team can write to the organisation's repositories, and cannot create repositories or administer anything. You review and merge.

## What each part can reach

- **Agents** are on their own network. There they find two things:
  - **the agents' door**, a second front door that serves only `multica.` and `git.`, plus Forgejo's SSH;
  - **wuji**, for model calls.

  They can't reach the Rookery, MLflow or the home page: nothing on their network answers for those. They can't read the sign-in codes either: with no email, those are printed to `multica-api`'s logs, which only the host can read. Agents do share that one network with each other, as in the guide, and nothing listens inside an agent unless the agent starts it.

  Each agent's Multica daemon signs in as its **own runtime account** (`runtime-<name>`, a plain member of the Northworld workspace and nothing else), with a workspace-bound, expiring token the Rookery mints. Nothing an agent can read — env, files, volumes — can act as you, reach another workspace, mint Multica tokens, or drive another agent's runtime.
- **Your front door** is the only thing on the web port, and it speaks only HTTP. The git SSH port is Forgejo's SSH server, which lets in only registered keys. Neither is on the agents' network.
- **Signing you in** depends on one thing only: the `northworld_you` cookie (see [Sign in once](using.md#sign-in-once)). The front door hands it out for your password or the sign-in link, and its key is in the front door's share of the secrets alone, so an agent can't get it: not from the home page, the heartbeat or any log. It is `SameSite=Strict` and `HttpOnly`, so a website you visit can't send it along to act as you, and a page can't read it. The agents' door never signs anyone in, and it strips `X-WEBAUTH-USER`.
- **The Rookery** is the only container with the Docker socket and the Forgejo admin token. Its page asks for its own token. One exception: its `/heartbeat` — service and agent states and capacity, nothing sensitive — answers without the token, and your front door proxies it to the home page. It is not on the agents' network, so no agent can read it.
- **Secrets.** Each service mounts only its own share of the `secrets` volume:

  | Secret | Held by |
  |---|---|
  | Your password | Forgejo, to set it; the front door keeps only a bcrypt hash |
  | Sign-in key (the `northworld_you` cookie) | the front door |
  | Rookery token | Rookery; agents-init, to add the starting agents; the front door, to sign you in |
  | wuji admin token | Rookery and wuji |
  | Forgejo admin token (`write:admin`, `read:user`) | Rookery |
  | Forgejo team token (`write:organization`, `read:user`) | Rookery, to add agents to the team |
  | Rookery's Multica token | Rookery (it also creates the Multica agents and the runtime accounts) and agents-init (never an agent container) |
  | Each agent's Multica token (`runtime-<name>`, workspace-bound, expiring) | its own agent's daemon, in its home volume; the Rookery, which mints it and revokes it on delete |
  | Your browser's Multica token | multica-init, which mints it, and the front door |
  | Multica keys, database password | Multica (Postgres has only its password) |
  | MLflow's key-encryption passphrase | MLflow |
  | Model keys | your `.env`, then MLflow (Ollama) and the Rookery (the Claude login) |

## What this doesn't protect against

- On Docker Desktop, every container shares one Linux VM, so the VM is the outer wall. On Linux, rootless Docker makes root inside an agent an unprivileged user on the host.
- Anyone who can run `docker` on this machine can read every secret.
- Anyone who uses your browser, signed in, is you everywhere. Sign out on the home page to stop that.
- The Claude login is shared by every agent.
- Agents can reach the internet, by design. Anything an agent holds can leave that way. The agent holds only its own revocable tokens (Forgejo, wuji, and its own Multica runtime account's — a plain member of this workspace, workspace-bound and expiring) and the Claude login.
