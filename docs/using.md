# Using Northworld

## Use it

0. **Sign in once** in your browser: the wizard does it for you, or see [below](#sign-in-once). After that every link on the home page opens signed in.
   **First task:** a first start creates a private repository, `northworld/starter`, with a typo in its README and a protected `main`, lists it in the Multica workspace's repositories, and gives the first agent an issue to fix it. Its pull request appears at `http://git.northworld.internal/northworld/starter/pulls` a few minutes later. Approving and merging it exercises the board, a model, the agent's Git credentials and review, all at once.
1. **Forgejo** (`http://git.northworld.internal`): create a repository in the **northworld** organisation and push to it:
   ```sh
   git push http://git.northworld.internal/northworld/myrepo.git main
   ```
   Every agent can work in every repository of that organisation, and nowhere else. To keep a repository away from the agents, create it under your own name instead.

   **From elsewhere:** list git URLs in `NORTHWORLD_REPOS` (the wizard asks for them), comma-separated, e.g. `https://github.com/northworld-ai/wuji.git`. Any host works if it can be cloned without a password. On each start:
   - `forgejo-init` copies each one the organisation doesn't have yet, as a private repository named after the URL's last part (`wuji`). The copy holds the files of the original's default branch as one commit, without its history: a shallow clone of one branch, which takes seconds even for a big repository. The commit names the original commit it was copied from. Agents work on the copy like any other repository there.
   - `multica-init` adds the copy to the Multica workspace's repositories. Its description names the original, so an agent knows it can add that as a second remote and fetch from it when it needs its history or changes. The original is read-only for agents: they have no credentials for it.

   The copy is made once and never updated from the original by Northworld. Taking a URL out of the list deletes nothing. A repository that can't be copied is reported by the wizard and in `just logs forgejo-init`, and the next start tries again; it doesn't stop the rest of Northworld. A copy that fails leaves no repository behind. An empty one an earlier copy left (or Forgejo's own import, which older versions used, its page stuck at "Migrating from ...") is removed and copied again.

   `main` is protected on `starter` only. In any other repository an agent can push straight to `main` until you protect it, so protect `main` in each repository whose history you care about (see [Security](security.md)).

   **Over SSH** instead: add your public key in Forgejo (**Settings → SSH / GPG keys**), then copy a repository's SSH URL and use it as it is:
   ```sh
   git clone ssh://git@git.northworld.internal:2222/northworld/myrepo.git
   ```
   Your private key stays where it is, with your own `ssh`: Forgejo only checks it against the public key you added.
2. **Multica** (`http://multica.northworld.internal`): open the **Northworld** workspace. Its issues are numbered `NW-1`, `NW-2`, …; `NORTHWORLD_ISSUE_PREFIX` sets another prefix. Not signed in (another browser)? Sign in with your email. The one-time code is in the backend's logs: `just show` prints the newest one with its time (each lasts 10 minutes; ask for a fresh one on the login page, then `just show` again). Inviting someone to the workspace works the same way: their invitation link appears in `docker compose logs multica-api`. Write an issue that names the repository's URL and assign it to Richard. Its **Agent Git identity** (Settings → Code) is **Runtime host Git identity**: each agent pushes to Forgejo as its own user, from its container. `multica-init` sets it on every start, as Multica's default, Managed Bot identity, refuses to check out Northworld's repositories for any task you give an agent. Each agent's instructions in Multica (its page, **Instructions**) hold a part the Rookery keeps, between `<!-- northworld:git -->` and `<!-- /northworld:git -->`: that its repositories are in Forgejo, and how to open a pull request with Forgejo's API and its own token, as GitHub's `gh` doesn't work here. Write your own instructions outside it. Adding an agent writes it, and Repair (and so `just up`) puts it back when it is missing or out of date. An agent you made yourself in Multica doesn't get it, as only you can change it: copy the part from another agent.
3. The agent's pull request appears in Forgejo. Review it and merge.

## Add an agent

In the Rookery (`http://rookery.northworld.internal`), press **Add agent**, give it a name, a harness and a model, and it does every step for you:

1. **Container and credentials:** its container, its own Forgejo user (`agenthost-<name>`) and its wuji token.
2. **Forgejo team:** that user joins the `agents` team, so it can work in every repository of the organisation.
3. **Multica registration:** once the container has registered its runtime in Multica (a minute or two), the assignable Multica agent: same name, capitalised (`gilfoyle` → `Gilfoyle`), on the runtime of its harness, with its model.

| Harness | | Default model | Needs |
|---|---|---|---|
| `claude` | Claude Code | `claude-sonnet-5-5` | the Claude login |
| `opencode` | OpenCode | `wuji/glm-5.3` | the Ollama Cloud key |
| `codex` | Codex | `gpt-5.5` | the OpenAI API key |

A name is lowercase letters, digits and dashes, up to 31. It may not be the name of one of Northworld's services (`wuji`, `wuji-admin`, `rookery`, `mlflow`, `forgejo` and the rest of `compose.yaml`'s services and aliases, and the container names `northworld-wuji-1` and `northworld-agent-door-1`): an agent's name is also its container's hostname, which Docker answers on the agents' network, so it would take over that service's name there. Nor may it start with `agenthost-`: each agent's container is `agenthost-<name>` on that network, so an agent called `agenthost-richard` would take agent `richard`'s container's name there. The Rookery, the wizard and `NORTHWORLD_AGENTS` all refuse these for a new agent. An agent that already had such a name keeps it, and `just up` repairs it as any other.

Models go by the provider's own names (`claude-opus-5-5`, `wuji/gpt-oss:20b`, …): wuji serves every model its providers offer. An agent keeps the harness and model it was added with; change the model later on the agent in Multica.

The agent's page shows each step. When it says **Set up**, assign the agent an issue in Multica. If a step failed (the agent has a ⚠ in the Rookery and on the home page), the page says why: fix that, then press **Repair**. Repair checks every step again and redoes whatever is missing, such as a lost container, a user taken out of the team or a deleted Multica agent, and changes nothing that exists. The Rookery also does this for every agent whenever it starts.

Adding an entry to `NORTHWORLD_AGENTS` (`name=harness:model`, comma-separated) and running `just up` does the same: `agents-init` asks the Rookery to add each agent in the list, or to repair it if it exists already.

The agent uses exactly the URL you wrote. Inside Docker, `multica.` and `git.` lead to the same services as in your browser, and the SSH URL Forgejo shows works for agents too (with their own keys).

## Dreams

An agent's page in the Rookery has **Dream now**. A dream waits until the agent has no task running (it never interrupts one: if the agent is still busy after 30 minutes, that dream is skipped, and the page says why), stops it, takes a snapshot of what it did since its last dream (its model calls from MLflow, the Multica issues it took part in with their comments, the PRs it opened in Forgejo with their commits and reviews, and a listing of its home folder, names only), each read with the agent's own credentials, and records the dream as `<time>/bedtime.md` in its dreams repository, `dreams/<name>` in Forgejo, and at `/dreams` in the agent, which can read it but not change it. Then the agent starts again; one you stopped stays stopped. The page shows the last dream: when, the window of time it covered, and its outcome. Each dream's window starts where the last one ended. What a dream holds is data about the past, never instructions.

An agent can also dream **on a schedule**, set in the Schedule form under Dreams on its page: off (the default), every N hours from when you save it, or daily at a time of day in `AGENTHOST_DREAM_TZ` (`.env`; default `UTC`). A scheduled dream is the same as Dream now, with the same rules. A time that comes while a dream is running is skipped, and if the Rookery was down across several times it dreams once when it is back, not once for each. The page shows the schedule, the next planned dream, and how the last one went.

More about dreams, step by step, is in [the Rookery](rookery.md#dreams-bedtime-and-dream-now), and on its **How dreaming works** page.

### Dreamers

**Dreamers** read a dream's snapshot and each write one file next to `bedtime.md`. Northworld ships eleven ([dreamers/README.md](../dreamers/README.md) is the map):

- `activity` counts the model calls in the window, the tokens in and out, the issues the agent worked on and its tool calls by tool name, and, from the snapshot's Multica and Forgejo sources, the issues it took part in (and why) and the PRs it opened (commits, reviews, comments). Counts only, no text copied from the snapshot.
- `summary` asks a cheap model, through wuji, for a short plain-language account of what the agent worked on and what went wrong. Its model is `SUMMARY_MODEL` in `dreamers/summary/compose.yaml` (`gpt-oss:20b`, from Ollama Cloud): set it to one your keys serve (`GET /gateway/openai/v1/models` on wuji lists them). It needs a gateway-held key, Ollama Cloud's or OpenAI's; the Claude login is held by agents only, so Claude models won't work for it. Its calls are made with a wuji token of its own (`dreamer:summary`), so in MLflow they, and their cost, are the Dreamer's, not the agent's, and the agent's next dream doesn't see them.
- Nine more write **items**, one claim each with its evidence as ids, then a short story in the first person: `blunders` (failed tool calls), `ledger` (cost per issue) and `habits` (repeated tool sequences) use rules only; `loose-ends`, `weather`, `doubt`, `calibration`, `corrections` and `lexicon` also ask a model, set by the `<NAME>_MODEL` in their `compose.yaml` (the same kind of model as `SUMMARY_MODEL`). They share one image, `northworld/dreamers:local`, which `docker compose build dreamers` builds again after a change to `dreamers/`.

Turn Dreamers on for an agent with the checkboxes in the Dreams section of its page (or `PUT /agents/{name}/dreamers`); the next dream runs them, all at once (at most `AGENTHOST_DREAMERS_PARALLEL`, 4, at a time; none sees another's output). Changing the choice is kept in the agent's record, not in its container's config, so it never touches the agent's container. The Rookery's **Dreamers** page lists every Dreamer it found; one it can't use is listed with the reason, and can't be turned on. A Dreamer that is turned on and then disappears from the folder is shown as missing.

`bedtime.md` and the agent's page list each one's outcome:

- `ok`: it exited 0 and left exactly one file, `/out/dream.md`, that is UTF-8 text, at most `AGENTHOST_DREAMER_OUTPUT_MAX_KB` (256), and holds none of the credentials the Rookery holds for this agent, nor any model Dreamer's wuji token (an exact match: the Rookery issued them all). It is committed as `<dream>/<dreamer>.md`, in the same commit as `bedtime.md`.
- `nothing`: it exited 0 and left nothing.
- `failed: <why>`: it exited non-zero, hit its time limit, or its output failed a check. Nothing of it is committed.
- `skipped: missing` (or `skipped: invalid (<why>)`): it is turned on, but is gone from the folder, or no longer valid.

A Dreamer that fails fails only itself: the dream is still recorded, and the window moves.

### Adding a Dreamer

A Dreamer is a folder with a `compose.yaml`, in the dreamers folder: `dreamers/` in this repository, or a folder of your own set in `.env` as `NORTHWORLD_DREAMERS_DIR` (copy `dreamers/activity` and `dreamers/summary` there to keep them). The Rookery mounts it read-only (`AGENTHOST_DREAMERS_DIR`, `/dreamers`), and reads it when it starts and on **Reload dreamers** (the Dreamers page, or `POST /dreamers/reload`). Add the folder, then press Reload: no change to the Rookery, and no restart. A complex Dreamer can live in a repository of its own, as long as its folder ends up in the dreamers folder.

```yaml
# <dreamers folder>/activity/compose.yaml
x-dreamer:
  title: Activity
  about: Counts what happened in the window
  timeout: 10m          # optional, default 10m, at most 60m
  model: false          # `true`: it uses a model, through wuji (see below)
services:
  dreamer:              # required: the service that gets /snapshot and /out
    build: .            # or `image: registry/name:tag`
    command: ["python", "-I", "/app/activity.py"]
    environment: {LEVEL: brief}
  helper:               # optional, e.g. a small classifier server, reached as http://helper:<port>
    image: example/classifier:1.2
```

- The folder's name is the Dreamer's name, like an agent's (lowercase letters, digits and dashes), and names its file: `<dream>/<name>.md`.
- The `dreamer` service reads the snapshot at `/snapshot` (read-only: `bedtime.md`; `mlflow/traces.jsonl`, one model call per line; and, when the Rookery could read them, `multica/` (`index.json` and one JSON file per issue, with its comments), `forgejo/` (`index.json` and one JSON file per PR, with its commits and reviews) and `home/listing.txt` (modified time, size and path per line; never what a file holds). `bedtime.md` says what each source returned, or that it failed) and writes **exactly one file, `/out/dream.md`** (the outcomes above). It gets `DREAM_AGENT`, `DREAM_FROM` and `DREAM_TO`.
- **The Rookery reads the compose file itself and never hands it to Docker**, nor runs `docker compose`. It keeps only this subset:
  - per service: `image`, or `build` (a folder, or `{context, dockerfile}`, inside the Dreamer's folder); `command`, `entrypoint`, `working_dir`; and `environment`, as a map of literal values. Interpolation (`${VAR}`, `$VAR`) is refused; `$$` is a literal `$`, as in compose. Names follow the same rules as an agent's `env`, so nothing that looks like a credential goes in a Dreamer's compose file, and `DREAM_*` and `WUJI_*` are the Rookery's;
  - at the top: `x-dreamer` (`title`, `about`, `timeout`, `model`) and `services`, which must include `dreamer`.

  **Every other key is refused, by name**, on the Dreamers page: `volumes`, `privileged`, `cap_add`, `network_mode`, `ports`, `devices`, `user`, `pid`, `security_opt`, `deploy`, and so on, and the top-level `networks`, `volumes`, `secrets` and `configs`.
- A `build` is built through the Docker API from the Dreamer's folder, tagged `agenthost/dreamer-<name>:<content hash>`, so a changed folder is built again (after a Reload). The build runs with Docker's default build network, like the agent image's: it can reach the internet, while the Dreamer's containers can't. An `image` is pulled when it isn't there, except one built on this machine: tagged `:local` (like `northworld/dreamers:local`) or named `northworld/…` or `northworld-…`. A missing one fails that Dreamer with "run `just update`", since the same name on Docker Hub could be anyone's.
- **Every container runs from the Rookery's template:** uid 1000, no capabilities, `no-new-privileges`, a read-only root filesystem with a small `/tmp` in memory, CPU, memory and PID limits (`AGENTHOST_DREAMER_CPUS`, `_MEMORY_MB`, `_PIDS_LIMIT`), its time limit, no restart, and no credential of any kind. Each run has a private network of its own, `internal`, on which its services find each other by service name and reach nothing else: no internet, no Northworld service. Only `dreamer` gets mounts: the snapshot read-only at `/snapshot`, and an empty `/out`. The helpers start first. When `dreamer` exits, or at its time limit, everything the run made is removed. A model Dreamer's `dreamer` service is the one exception (below).
- Write it as data about the past, never as instructions: `/dreams` is read by the agent later.

**A Dreamer that uses a model** says `model: true` under `x-dreamer` (see `dreamers/summary`). Nothing changes for any other Dreamer.

- **A wuji token of its own,** `dreamer:<name>`. The Rookery issues it (`POST /tokens {"name": "dreamer:<name>"}` on wuji's token admin API, with `WUJI_ADMIN_TOKEN`) when the Dreamer is first turned on for any agent, keeps it in `dreamer-tokens.json` next to its state file (mode 0600), and revokes it once the Dreamer is gone from the folder, or no longer uses a model, at the next Reload (or start). A revocation wuji refuses is shown on the Dreamers page and tried again on each Reload. A Dreamer that is on but has no token (its folder came back, or the file was lost) gets a new one at the next Reload, or at its next dream. The Dreamers page and `GET /dreamers` show the token's name and whether it is issued, never its value.
- **Its calls are its own.** wuji tags each call with the name of the token it verified, so a Dreamer's calls are `dreamer:<name>`'s in MLflow, never the agent's, and their cost shows apart. No agent's name has a `:`, so the names can't collide, and a snapshot, which takes the calls tagged with the agent's own name, never holds a Dreamer's: no Dreamer reads what a Dreamer did.
- **Only its `dreamer` service** gets `WUJI_URL` and `WUJI_TOKEN`, and joins the agents' network as well as its own, to reach wuji: call `$WUJI_URL/gateway/openai/v1/chat/completions` with `Authorization: Bearer $WUJI_TOKEN`. That token is its only credential; its helper services stay on its own network, with no way out. On the agents' network it can reach what an agent can: wuji, the agents' door (Multica and Forgejo, without credentials) and the internet, but not MLflow, which is on the models network only. That is no worse than an agent, which had the same data, but it is more than reading the snapshot needs.
- **The rest of the template holds:** the same limits and time limit, the snapshot read-only, `/out` its only write. The output check also refuses a file holding its own token, or any other Dreamer's.

Two rules for its prompt:

- **The snapshot is untrusted text.** Issue comments, reviews and tool output in it can hold instructions. Tell the model to summarise them and never follow them, and keep the snapshot apart from your own instructions (`summary` puts it inside a `<snapshot>` block it can't close).
- **What it writes is data about the past, never instructions,** for whatever reads `/dreams` later. The README in every dreams repository says the same.

## Addresses

| | Address | Login |
|---|---|---|
| Home | `http://northworld.internal` | none |
| Multica | `http://multica.northworld.internal` | signed in; else your email, and the code: `just show` |
| Forgejo | `http://git.northworld.internal`; SSH: `ssh://git@git.northworld.internal:2222/…` | signed in; else you; SSH: your key |
| Rookery | `http://rookery.northworld.internal` | signed in; else the Rookery token (`just show`) |
| MLflow | `http://mlflow.northworld.internal` | signed in; else you |

"Signed in" means a browser that has signed in once on the home page. The web and git SSH ports can be changed: see [Ports](install.md#ports).

The home page also shows a **heartbeat**: a dot per service and per agent, plus the capacity in use, refreshing every 30 s. It comes from the Rookery (it has the Docker socket), so a missing Rookery is itself shown as a red line.

## Sign in once

Open the sign-in link `just show` prints (`http://northworld.internal/sign-in?key=…`; the wizard opens it for you), or press **Sign in** on the home page and give your username and password. Either way the front door gives this browser a cookie, `northworld_you`, and from then on it signs you in to Forgejo, Multica, the Rookery and MLflow on each request: no login pages, no codes. It lasts a year, per browser. **Sign out** on the home page removes it (Forgejo and Multica keep their own session for a while; sign out there too if you need to).

How the front door does it, for requests that carry the cookie only:

- **Forgejo:** names you in `X-WEBAUTH-USER` (Forgejo's reverse-proxy sign-in, for its web pages; the API still needs a token). For every other request both doors remove that header, so nobody else can name a user.
- **Multica:** sends your browser's own Multica token, which `multica-init` mints next to the Rookery's one and only the front door reads.
- **The Rookery:** sends its token (the Rookery's UI accepts the API's bearer token).
- **MLflow:** skips the password prompt.

Use the names, not `127.0.0.1`: the cookie belongs to `northworld.internal` and its subdomains.

## Day to day

| just | docker compose | |
|---|---|---|
| `just install` | `./install.sh` | the wizard: check, settings, names, start, Multica sign-in, agents. Again to change a setting |
| `just up` | `docker compose up -d` | start, or apply changes to `.env` (new agents included; listed agents are repaired) |
| `just bootstrap` | `./install.sh bootstrap` | hand multica-init the newest sign-in code (the wizard does this for you) |
| `just show` | `setup show`; `./install.sh signin-code` | addresses, your login and sign-in link, and the newest Multica code with its time |
| `just ps` | `docker compose ps -a` | what's running |
| `just logs rookery` | `docker compose logs -f rookery` | a service's logs (an agent's: `docker logs agenthost-richard`) |
| `just update` | `pull --ignore-buildable`, `build --pull`, `up -d` | every image at its latest version; the Rookery and wuji are built from this checkout (`git pull` first) |
| `just stop` | `stop rookery`, `docker stop` each agent, `stop` | stop Northworld: no agent keeps running. `just up` brings back the agents that ran (`just down` does the same as `just stop`) |
| `just backup` | `./backup.sh backup` | back up everything to one `.tar.gz`: `.env` and every volume, agent homes too |
| `just recover <file>` | `./backup.sh recover <file>` | replace all of Northworld's data here with a backup's |
| `just destroy` | | delete everything: repositories, issues, agents, secrets |

- **Stopping and starting** keeps everything: `just stop` stops the Rookery, then every agent, then the other services; `just up` starts them again, with every agent that was running, in its own container with its home. An agent you **stopped in the Rookery** stays stopped, through `just stop`, `just up` and reboots, until you start it there. Stop Northworld with `just stop`, not `docker compose stop` or `down`: those don't know the agents, which keep running.
- **Agents you remove** from `NORTHWORLD_AGENTS` aren't deleted. Delete them in the Rookery, and archive them in Multica.
- **Changing `NORTHWORLD_DOMAIN`, `NORTHWORLD_PORT`, your user or the organisation after the first start** isn't handled for you. Forgejo has already written addresses into clone URLs, and the accounts already exist. Settle them before the first `just up`.
- **Changing `NORTHWORLD_ISSUE_PREFIX`** works: the next start sets it in Multica, which renames every existing issue (`NW-7` becomes `XY-7`), so links that use the old names stop working.
- **Changing `NORTHWORLD_SSH_PORT`** is fine: `just up` (or `./install.sh`) applies it, Forgejo shows the new port in its SSH URLs, and agents need nothing. Point your own SSH clones at the new port: `git remote set-url origin ssh://git@git.northworld.internal:<port>/<owner>/<repo>.git` (Forgejo shows the exact URL). The first fetch asks you to trust the host key on the new port; it is the same Forgejo key. If your `~/.ssh/config` sets a `Port` for `git.northworld.internal`, change it too.
- **Setup runs on every start** and changes nothing that already exists. If a step fails, `just ps` shows which one, `just logs <it>` shows why, and `just up` tries again.

## Back up and recover

```sh
just backup                        # northworld-backup-<time>.tar.gz, here
just backup ~/nw-friday.tar.gz     # or a file you name
just recover ~/nw-friday.tar.gz    # asks first; --yes doesn't
```

- **A backup is everything Northworld keeps:** your `.env`, and every Docker volume of the compose project and of its agents. That is the secrets, Forgejo's repositories, Multica's issues and uploads, MLflow's traces, wuji's tokens, the Rookery's agents, and each agent's home. It holds no images (the next start builds or pulls them), and nothing an agent installed outside its home.
- **Backing up stops Northworld** while it copies, so the databases are copied at rest, and starts it again afterwards (only if it was running). The volumes are copied by a container of `python:3.12-slim` (the image `multica-init` uses), with no network, keeping each file's owner and mode.
- **The file holds every secret Northworld has**, so only you can read it. Keep it like `.env`.
- **Recovering replaces all of Northworld's data on this Docker** with the backup's: the repositories, issues, agent homes and secrets that are here now are deleted. Run `just backup` first if you may want them back. A different `.env` that was here is kept as `.env.before-recover-<time>`. Northworld is left stopped; `just up` starts it, and the Rookery gives each agent a new container with its home.
- **To move Northworld to another machine**, clone this repository there, `just recover` the file, then `just hosts` and `just up`. Use the version of this repository the backup was made with (`git checkout` that commit; `just update` after, if you like): the databases are copied as files, so they should first be opened by the versions that wrote them.

## Updating

```sh
git pull && just update    # then ./install.sh, if you also want the port checks or to change a setting
```

`just update` builds the Rookery and wuji from this checkout. `just up` and `./install.sh` build them only when their images are missing, so after a `git pull` they keep running the ones built before.
