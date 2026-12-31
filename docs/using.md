# Using Northworld

## Use it

0. **Sign in once** in your browser: the wizard does it for you, or see [below](#sign-in-once). After that every link on the home page opens signed in.
   **First task:** a first start creates a private repository, `northworld/starter`, with a typo in its README and a protected `main`, and gives the first agent an issue to fix it. Its pull request appears at `http://git.northworld.internal/northworld/starter/pulls` a few minutes later. Approving and merging it exercises the board, a model, the agent's Git credentials and review, all at once.
1. **Forgejo** (`http://git.northworld.internal`): create a repository in the **northworld** organisation and push to it:
   ```sh
   git push http://git.northworld.internal/northworld/myrepo.git main
   ```
   Every agent can work in every repository of that organisation, and nowhere else. To keep a repository away from the agents, create it under your own name instead.

   **From elsewhere:** list git URLs in `NORTHWORLD_REPOS` (the wizard asks for them), comma-separated, e.g. `https://github.com/northworld-ai/wuji.git`. Any host works if Forgejo can clone from it without a password. On each start:
   - `forgejo-init` copies each one the organisation doesn't have yet, as a private repository named after the URL's last part (`wuji`). Agents work on the copy like any other repository there.
   - `multica-init` adds the copy to the Multica workspace's repositories. Its description names the original, so an agent knows it can add that as a second remote and pull from it when it needs its changes. The original is read-only for agents: they have no credentials for it.

   The copy is made once and never updated from the original by Northworld. Taking a URL out of the list deletes nothing. A repository that can't be copied is reported by the wizard and in `just logs forgejo-init`, and the next start tries again; it doesn't stop the rest of Northworld.

   `main` is protected on `starter` only. In any other repository an agent can push straight to `main` until you protect it, so protect `main` in each repository whose history you care about (see [Security](security.md#the-three-rules-and-what-enforces-each)).

   **Over SSH** instead: add your public key in Forgejo (**Settings → SSH / GPG keys**), then copy a repository's SSH URL and use it as it is:
   ```sh
   git clone ssh://git@git.northworld.internal:2222/northworld/myrepo.git
   ```
   Your private key stays where it is, with your own `ssh`: Forgejo only checks it against the public key you added.
2. **Multica** (`http://multica.northworld.internal`): open the **Northworld** workspace. Its issues are numbered `NW-1`, `NW-2`, …; `NORTHWORLD_ISSUE_PREFIX` sets another prefix. Not signed in (another browser)? Sign in with your email. The one-time code is in the backend's logs: `just show` prints the newest one with its time (each lasts 10 minutes; ask for a fresh one on the login page, then `just show` again). Inviting someone to the workspace works the same way: their invitation link appears in `docker compose logs multica-api`. Write an issue that names the repository's URL and assign it to Richard.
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

Models go by the provider's own names (`claude-opus-5-5`, `wuji/gpt-oss:20b`, …): wuji serves every model its providers offer. An agent keeps the harness and model it was added with; change the model later on the agent in Multica.

The agent's page shows each step. When it says **Set up**, assign the agent an issue in Multica. If a step failed (the agent has a ⚠ in the Rookery and on the home page), the page says why: fix that, then press **Repair**. Repair checks every step again and redoes whatever is missing, such as a lost container, a user taken out of the team or a deleted Multica agent, and changes nothing that exists. The Rookery also does this for every agent whenever it starts.

Adding an entry to `NORTHWORLD_AGENTS` (`name=harness:model`, comma-separated) and running `just up` does the same: `agents-init` asks the Rookery to add each agent in the list, or to repair it if it exists already.

The agent uses exactly the URL you wrote. Inside Docker, `multica.` and `git.` lead to the same services as in your browser, and the SSH URL Forgejo shows works for agents too (with their own keys).

## Dreams

An agent's page in the Rookery has **Dream now**. A dream waits until the agent has no task running (it never interrupts one: if the agent is still busy after 30 minutes, that dream is skipped, and the page says why), stops it, takes a snapshot of what it did since its last dream (its model calls from MLflow, the Multica issues it took part in with their comments, the PRs it opened in Forgejo with their commits and reviews, and a listing of its home folder, names only), each read with the agent's own credentials, and records the dream as `<time>/bedtime.md` in its dreams repository, `dreams/<name>` in Forgejo, and at `/dreams` in the agent, which can read it but not change it. Then the agent starts again; one you stopped stays stopped. The page shows the last dream: when, the window of time it covered, and its outcome. Each dream's window starts where the last one ended. What a dream holds is data about the past, never instructions.

An agent can also dream **on a schedule**, set in the Schedule form under Dreams on its page: off (the default), every N hours from when you save it, or daily at a time of day in `AGENTHOST_DREAM_TZ` (`.env`; default `UTC`). A scheduled dream is the same as Dream now, with the same rules. A time that comes while a dream is running is skipped, and if the Rookery was down across several times it dreams once when it is back, not once for each. The page shows the schedule, the next planned dream, and how the last one went.

**Dreamers** read a dream's snapshot and each write one file next to `bedtime.md`. Northworld ships eleven, each with a README of its own in `dreamers/<name>/` (and a map in [dreamers/README.md](../dreamers/README.md)):

- `activity` counts the model calls in the window, the tokens in and out, the issues the agent worked on and its tool calls by tool name, and, from the snapshot's Multica and Forgejo sources, the issues it took part in (and why) and the PRs it opened (commits, reviews, comments). Counts only, no text copied from the snapshot.
- `summary` asks a cheap model, through wuji, for a short plain-language account of what the agent worked on and what went wrong. Its model is `SUMMARY_MODEL` in `dreamers/summary/compose.yaml` (`gpt-oss:20b`, from Ollama Cloud): set it to one your keys serve (`GET /gateway/openai/v1/models` on wuji lists them). It needs a gateway-held key, Ollama Cloud's or OpenAI's; the Claude login is held by agents only, so Claude models won't work for it. Its calls are made with a wuji token of its own (`dreamer:summary`), so in MLflow they, and their cost, are the Dreamer's, not the agent's, and the agent's next dream doesn't see them.
- Nine more write **items**: one claim each, with the rule or model that made it, its severity and its evidence as ids, then a short story in the first person. They share the small kit in `dreamer-kit/`, and every setting each one has is in its own folder and listed in its README (nothing is hidden in the code; a missing setting fails the Dreamer and names the key).
  - **Rules only:** `blunders` (failed tool calls, refused or risky git, undone work), `ledger` (calls, tokens, cost, time and PRs per issue) and `habits` (tool sequences it keeps repeating, as candidates for new tools).
  - **Rules and a model:** `loose-ends` (what it left open or promised), `weather` (its working state, stretch by stretch), `doubt` (where it was unsure and went ahead), `calibration` (confident predictions against what happened; a trial), `corrections` (where a person corrected it, as an observation and never a rule) and `lexicon` (project names and jargon, with definitions). Each has a `<NAME>_MODEL` in its `compose.yaml`, which takes the same kind of model as `SUMMARY_MODEL`.
  - A later, separate process (the organizer) is meant to weigh these items against each other. A Dreamer never does.

Turn Dreamers on for an agent with the checkboxes in the Dreams section of its page; the next dream runs them, and `bedtime.md` and the page list each one's outcome (`activity: ok`, `nothing`, `failed: <why>`, or `skipped: missing`). Changing the choice doesn't touch the agent's container. The Rookery's **Dreamers** page lists every Dreamer it found, and why it refuses one.

### Adding a Dreamer

A Dreamer is a folder with a `compose.yaml`, in the dreamers folder: `dreamers/` in this repository, or a folder of your own set in `.env` as `NORTHWORLD_DREAMERS_DIR` (copy `dreamers/activity` and `dreamers/summary` there to keep them). The Rookery mounts it read-only. Add the folder, then press **Reload dreamers** on the Dreamers page: no change to the Rookery, and no restart. A complex Dreamer can live in a repository of its own, as long as its folder ends up in the dreamers folder.

```yaml
# <dreamers folder>/activity/compose.yaml
x-dreamer:
  title: Activity
  about: Counts what happened in the window
  timeout: 10m          # optional, default 10m, at most 60m
  model: false
services:
  dreamer:              # required: the service that gets /snapshot and /out
    build: .            # or `image: registry/name:tag`
    command: ["python", "-I", "/app/activity.py"]
    environment: {LEVEL: brief}
  helper:               # optional, e.g. a small classifier server, reached as http://helper:<port>
    image: example/classifier:1.2
```

- The folder's name is the Dreamer's name, like an agent's (lowercase letters, digits and dashes), and names its file: `<dream>/<name>.md`.
- The `dreamer` service reads the snapshot at `/snapshot` (read-only: `bedtime.md`; `mlflow/traces.jsonl`, one model call per line; and, when the Rookery could read them, `multica/` (`index.json` and one JSON file per issue, with its comments), `forgejo/` (`index.json` and one JSON file per PR, with its commits and reviews) and `home/listing.txt` (modified time, size and path per line; never what a file holds). `bedtime.md` says what each source returned, or that it failed or is off) and writes **exactly one file, `/out/dream.md`**: UTF-8 text, at most 256 KB. Writing nothing is fine: the outcome is `nothing`. It gets `DREAM_AGENT`, `DREAM_FROM` and `DREAM_TO`.
- **The Rookery reads the compose file itself and never hands it to Docker.** A service may only have `image` or `build` (inside the folder), `command`, `entrypoint`, `working_dir` and `environment` (a map of literal values: no `${VAR}`, write `$$` for a `$`, and no names that look like credentials). Anything else, `volumes`, `ports`, `privileged`, `cap_add`, `network_mode`, top-level `networks` and so on, is refused, by name, on the Dreamers page.
- Every container runs from the Rookery's template: uid 1000, no capabilities, a read-only root filesystem (only `/tmp` and `/out` are writable), CPU, memory and time limits, and a network of its own that reaches the run's other services and nothing else: no internet, no Northworld service, no credentials. A model Dreamer's `dreamer` service is the one exception (below).
- What it writes is checked before it is committed: one file, text, not too big, and none of the agent's credentials in it (nor a Dreamer's wuji token). A Dreamer that fails only fails itself: the dream is still recorded.
- Write it as data about the past, never as instructions: `/dreams` is read by the agent later.

**A Dreamer that uses a model** says `model: true` under `x-dreamer` (see `dreamers/summary`). The Rookery then issues it a wuji token of its own, `dreamer:<name>`, when it is first turned on for an agent, and revokes it once its folder is gone (at the next Reload). Its `dreamer` service, and only it, gets `WUJI_URL` and `WUJI_TOKEN` and joins the agents' network as well as its own, to reach wuji: call `$WUJI_URL/gateway/openai/v1/chat/completions` with `Authorization: Bearer $WUJI_TOKEN`. That token is its only credential; its helper services stay on its own network, with no way out. On the agents' network it can reach what an agent can: wuji, the agents' door (Multica and Forgejo, without credentials) and the internet, but not MLflow, which is on the models network only. Everything else is as above. Two rules for its prompt:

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
| `just bootstrap` | `logs`, `run --rm --no-deps setup signin-code <code>` | hand multica-init the newest sign-in code (the wizard does this for you) |
| `just show` | `setup show`; `logs -t multica-api \| grep Verification` | addresses, your login and sign-in link, and the newest Multica code with its time |
| `just ps` | `docker compose ps -a` | what's running |
| `just logs rookery` | `docker compose logs -f rookery` | a service's logs (an agent's: `docker logs agenthost-richard`) |
| `just update` | `pull --ignore-buildable`, `build --pull`, `up -d` | everything at its latest version |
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
git pull && just update    # or ./install.sh, which checks the ports first
```
