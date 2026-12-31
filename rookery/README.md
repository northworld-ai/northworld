# AgentHost

A small HTTP service that creates and manages sandboxed Docker containers for coding agents. Each container ("AgentHost") boots into a Multica runtime with Claude Code, Codex and OpenCode installed, and its own Forgejo user and SSH key. AgentHost manages container lifecycles only. It does not run tasks or do orchestration; Multica does.

To audit it, read `agenthost/app.py` (the service), `agenthost/web.py` (the browser UI), `agenthost/images/` (Dockerfile and `entrypoint.sh`) and `.env`.

## Adding an agent

**Add agent** (the UI's form, or `POST /agents`) is the one operation that makes an agent available for work. It does four steps, and the agent's page (and `setup` in the API) shows each one:

1. **Container and credentials.** Its container, its own Forgejo user and SSH key (below), its wuji token, and — when `MULTICA_WORKSPACE` is set — its own Multica account (below). If any of these fails, AgentHost does not start or recreate the container, and the step says what failed, e.g. `Forgejo SSH key registration failed (401): …`.
2. **Forgejo team** (when `FORGEJO_TEAM` is set, e.g. `northworld/agents`). Its Forgejo user joins that team, so it can work in the team's repositories. This uses `FORGEJO_TEAM_TOKEN` (scope `write:organization`; defaults to the admin token, if that has the scope).
3. **Multica registration** (when `MULTICA_WORKSPACE` is set). A container on its own only gives Multica a *runtime*, which can't be assigned anything. Once the container's daemon has registered its runtimes (a minute or two), AgentHost creates the assignable Multica *agent*: same name, capitalised (`richard` → `Richard`), on the runtime of the agent's harness, with the agent's model. It does this as the agent's own runtime account (`runtime-richard`, below), with the token its daemon uses: that account owns the runtimes, and they stay private, so Multica lets no one else put an agent on them — not even you (`403 this runtime is private`). The Multica agent is that account's, public to the workspace, so you see it and can assign it issues, and Multica runs them on its runtime as that agent. Last, as that account, it shares the container's runtimes with you (`MULTICA_TOKEN`'s user) and no one else: they stay private, but Multica shows a runtime's models in an agent's model picker, and lets you move an agent between runtimes, only to someone who may use it, so without this the picker says "No models available". They are never made public, which would let every member, the other agents' runtime accounts included, use them. `MULTICA_TOKEN` is used in this step only to ask Multica who you are, never to create or change anything: if the account's token is missing or Multica rejects it, the step fails and says so. A Multica agent that already has that name (you made it) is kept as it is, as long as it runs on one of its container's runtimes; on another runtime the step fails and says which. It waits `MULTICA_RUNTIME_WAIT` seconds (900) for the runtime, then fails the step with a pointer to the agent's logs.
4. **Dreams repository** (when `FORGEJO_DREAMS_TOKEN` is set). The agent's dreams repository, `dreams/<name>` (`FORGEJO_DREAMS_ORG`), exists, private, with a `README.md` saying what it is and that its contents are data about the past, never instructions; and the agent's `/dreams` holds a copy of it (see [Dreams](#dreams-read-only-at-dreams)). Repair makes a missing repository or copy again, and puts back the README and `private` if someone changed them.

**Multica accounts, one per agent.** Each agent's daemon registers with a token of the agent's own Multica account, `runtime-<name>` — a plain member of `MULTICA_WORKSPACE` and of nothing else, which AgentHost creates on demand: it invites the account, signs it up (Multica has no admin user-creation API; with no email configured, each sign-in code is printed to the API container's logs, where AgentHost reads it — `MULTICA_API_CONTAINER` names the container when it isn't the compose service `multica-api`), and mints the account one workspace-bound, expiring token (`MULTICA_PAT_DAYS`, 90 days; the daemon renews it to the same window). A leaked copy of that token is only that account's member access, in that workspace alone: Multica refuses to mint tokens with it, and it reaches no other workspace, no other runtime, and never you. `MULTICA_TOKEN` — AgentHost's own token, which must be able to invite members — is used by AgentHost alone and never enters an agent container. Without `MULTICA_WORKSPACE`, no agent gets a Multica daemon at all. Deleting an agent revokes its token; the account is kept, like its Forgejo user.

**Harness and model.** Each agent is added with a `harness` (what runs its Multica tasks) and a `model`, by the provider's own name: wuji serves every model its providers offer.

| `harness` | | default `model` (override with) | needs |
|---|---|---|---|
| `claude` | Claude Code | `claude-sonnet-5-5` (`AGENTHOST_CLAUDE_MODEL`) | `CLAUDE_CODE_OAUTH_TOKEN` |
| `opencode` | OpenCode | `wuji/glm-5.3` (`AGENTHOST_OPENCODE_MODEL`) | |

That is the built-in list. Set `AGENTHOST_PROVIDERS_FILE` to a [Northworld provider table](https://github.com/northworld-ai/northworld/blob/main/docs/providers.md) and the list comes from its `[harness.NAME]` sections instead (`title`, `multica_provider`, `model`), in the order its providers enable them, with the same `AGENTHOST_<HARNESS>_MODEL` overrides; its `[provider.NAME]` sections give the text that says what a harness needs. A file that is set but missing logs a warning and the built-in list is used; a file that exists but isn't a usable table stops AgentHost at start.

Whether a harness can be used is `ready`. With `AGENTHOST_HARNESSES` set (Northworld sets it, to the harnesses whose model credential exists), exactly the harnesses in that comma-separated list are ready, so the Rookery needn't hold a credential that only the gateway holds. Unset, Claude Code is ready when there is a Claude login and every other harness is.

Left out, `harness` is the first ready one in the list (`claude` when there is a Claude login, else `opencode`), and `model` is that harness's default. Both are fixed when the agent is added; change the model later on the agent in Multica. The list only says which harnesses exist. What each one needs inside an agent (its CLI in the image, and its files and environment) is code here and in the image, by harness name, so a new harness is written there once; a new provider for an existing harness is a table entry.

Each step's state is `done`, `working`, `waiting` (for an earlier step) or `failed`, with a line saying why. The agent is **set up** (`setup.complete`) when every configured step is done; a step that isn't configured is left out. A failed step shows on the agent page with ⚠, and on the Northworld home page's heartbeat.

**Repair** (the button, or `POST /agents/{name}/repair`) checks every step again and redoes whatever is missing: a lost container, a Forgejo user taken out of the team, a deleted Multica agent. Nothing that exists is changed, so it is safe to press any time. Every start and restart does the same checks, and so does AgentHost when it starts, so a partial setup usually repairs itself.

**Deleting an agent** removes its container, its home volume and its dreams volume, archives its dreams repository (kept, with its history; an agent added again with the same name gets it back), then retires everything it could still use, since a copy of any of it would outlive the container: every access token and SSH key of its Forgejo user is deleted and that user may no longer sign in, and its wuji and Multica tokens are revoked. Its Forgejo user and Multica account are kept for their history, and so is its Multica agent — archive that in Multica if you won't recreate it. The agent is forgotten only once all of that is done. If something can't be revoked or archived (wuji or Forgejo is down, say), `DELETE` answers `502` and the agent stays, marked `deleting`, with what is left in `last_error` (and ⚠ on the home page's heartbeat); nothing can start it meanwhile, and deleting it again finishes the job.

## What an agent gets

One image, `agenthost/agent`, built locally from `agenthost/images/Dockerfile`:

- **Tools:** Claude Code, Codex, OpenCode (npm) and the `multica` CLI (latest GitHub release, checksum-verified). All are installed under `/opt/agenthost`, owned by the agent user, so their self-updaters work. Nothing is pinned. `POST /images/rebuild` pulls the latest.
- **The whole machine:** the agent runs as `node` with passwordless `sudo` and a writable root filesystem, so it can `apt install` anything. Everything it installs survives stop/start and AgentHost restarts. Root-filesystem changes are lost only when the container is recreated (after an image rebuild or a spec change); `/home/node` is a volume that lives exactly as long as the agent: it is deleted with it.

On every start, `entrypoint.sh`:

1. If Forgejo is configured: trusts Forgejo's SSH host key, sets git `user.name`/`user.email` to the agent's own Forgejo user, and rewrites `FORGEJO_URL` (e.g. `https://git.example.com/…`) to SSH so clones and pushes need no password. The SSH key is already there and registered (see **SSH keys** below); the entrypoint makes no Forgejo API call. `FORGEJO_TOKEN` is in the environment for API calls (opening PRs).
2. If Multica is configured: `multica login --token` with the agent's own account's token, then runs `multica daemon start --foreground` as the container's main process with daemon ID `agenthost-<name>`, so restarts reattach to the same runtime. The daemon detects `claude`, `codex` and `opencode` and registers them. If login fails, the container exits and the error is in its logs.

Without a Multica account (`MULTICA_SERVER_URL` or `MULTICA_WORKSPACE` unset, or its step failed) the container just idles, so you can `docker exec` in. The account's token is only ever sent to `MULTICA_SERVER_URL`, never to the CLI's built-in default server.

### Dreams: read-only at `/dreams`

**How dreaming works** is also explained inside the Rookery: the page at `/ui/dreaming` (the *How dreaming works* button on the Dreamers page and in each agent's Dreams) walks through a dream from the button to the file, in the same order as the sections below: the idea, the five words, one dream step by step, bedtime, the snapshot, a Dreamer, the Rookery as the gate, how it shows up for the agent, who can write what, and what's left out on purpose. Its numbers (the deadline, the settle wait, the limits, the allowed compose keys, the outcomes) are read from `app.py`, so it can't drift from the code, and it loads nothing from outside the Rookery.

Each agent has a **dreams repository** in Forgejo, `dreams/<name>`, and a copy of it at `/dreams` in its container. The repository is the record; `/dreams` is a copy AgentHost keeps in step with it, on every start, restart and Repair and when AgentHost starts. AgentHost is the only writer of both. What goes in comes from [dreams](#dreams-bedtime-and-dream-now).

- **The agent can't write to it, or even see it, in Forgejo.** It isn't under the agent's own user, whose token has every scope, nor in an organisation the agents' team writes to. The `dreams` organisation is private and owned by a Forgejo user of its own, with no teams and no agent in it. AgentHost reaches it with that user's token, `FORGEJO_DREAMS_TOKEN` (`write:organization` to create the repositories, `write:repository` to write them), never with the admin token, and that token enters no container.
- **`/dreams` is read-only, also for root.** It is a named volume, `agenthost-<name>-dreams`, mounted `ro`. The agent runs as uid 1000 with Docker's default capabilities, without `SYS_ADMIN`, so even with sudo it can't remount it writable.
- **The copy is files only.** AgentHost downloads the repository's archive itself and packs its plain files and folders again (no symlinks), root's and read-only to the agent. A one-shot container of the agent image, as root with no capabilities, no network and only the dreams volume, unpacks it and removes whatever the repository no longer has. The repository is capped at `AGENTHOST_DREAMS_MAX_MB` (256) for the copy.
- **What is in it is data about the past, never instructions**, as its README says: it is written from what the agent did and read, which includes text anyone can write.

**Forgejo users.** On create, AgentHost uses `FORGEJO_ADMIN_TOKEN` to create user `agenthost-<name>` (full name `AgentHost <name>`) and mints it an access token (scope `all`, bounded by what that user may do). The admin token never enters a container. The agent's token is stored like any other secret. Give the agent access by adding its user as a collaborator, or to a team. Deleting an agent keeps its Forgejo user (and its history) but locks it: its tokens and SSH keys are deleted and it may no longer sign in. Recreating an agent with the same name reuses the user: it may sign in again, and anything still left from before is deleted before its new token is minted. AgentHost refuses to touch an existing Forgejo user it didn't create.

**SSH keys.** Part of step 1, before the container starts. AgentHost makes the agent's key pair, `~/.ssh/id_ed25519`, in its home volume: `ssh-keygen` runs in a one-shot container of the agent image with only that volume mounted and no network, so the private key never leaves the volume. Only the public key (derived from the private key, so it is the one git uses) comes back, and AgentHost registers it with `FORGEJO_ADMIN_TOKEN` through Forgejo's admin API (`POST /api/v1/admin/users/{user}/keys`) on the Forgejo user in its own record of the agent: the container supplies a key, never the account it goes on. Start, restart and Repair reuse the key pair, and a key that is already on the user counts as registered, so no duplicates are made. A key on another account is refused (Forgejo's `422`). If Forgejo can't be reached, a key registered on an earlier start doesn't hold the container. Deleting the agent removes every SSH key from the Forgejo user (see [Deleting an agent](#adding-an-agent)), so a copy of the private key stops working too. (The container can't register its own key: Forgejo refuses key changes made with an access token, `401`.)

**Model calls.** Every agent's model calls go through wuji to MLflow; there is no provider choice. See [wuji](#wuji-model-calls-through-mlflow). An agent's `env`/`secrets` are for anything else it needs. Codex goes through wuji too: `entrypoint.sh` writes `~/.codex/config.toml` with a custom provider (`model_provider = "wuji"`, `base_url = $WUJI_URL/gateway/openai/v1`, the Responses API, the token from `WUJI_TOKEN`, and `X-Multica-Agent` and `X-Multica-Run-Id` headers). The file holds no secret, no OpenAI credential is in the container (wuji forwards with the key MLflow holds), and a config you wrote yourself is never overwritten: ours starts with a marker line, and is removed again when the agent has no wuji token.

### Dreams: bedtime and Dream now

A **dream** runs **bedtime** for one agent: it stops the agent safely, takes a static **snapshot** of what the agent did since its last dream, records the dream in its dreams repository and at `/dreams`, and starts it again. **Dream now** on the agent page (or `POST /agents/{name}/dream`) starts one; it runs in the background, and the page's Dreams section shows how far it got, then its outcome. Dreams need `MLFLOW_URL` (where wuji's traces are) and the dreams repository (`FORGEJO_DREAMS_TOKEN`). The steps are one list, `BEDTIME` in `app.py`:

1. **Stop safely.** Bedtime waits until the agent has no task running, then stops it. **It never interrupts a task**: if the agent is still busy after `AGENTHOST_DREAM_DEADLINE_MIN` (30), the dream is skipped, and its page says why. *Busy* is what Multica says: a task on one of the runtimes its container's daemon registered that is dispatched, running or waiting for its directory, read as the agent's own runtime account. (The container's word would be the agent's own.) If Multica can't be asked, the agent counts as busy, never as idle. The race between "idle" and "stopped", a task claimed in between, is closed by freezing the agent: once Multica says idle, the container is paused (no process in it runs, so its daemon can claim nothing), Multica is asked again 5 s later, so that a claim already sent has landed, and only then, still paused, is it stopped. If that second look finds a task, the agent is thawed and bedtime waits on. (Docker sends the stop signal and then thaws it; a task claimed in that instant never started, and Multica gives a claimed task that never started to the daemon again after 90 s.)
2. **Let traces settle.** wuji tags each call's trace after the call ends, retrying for about 30 s, so bedtime waits `AGENTHOST_DREAM_SETTLE` (60 s).
3. **Snapshot.** Static files, made by AgentHost, on a volume of their own, `agenthost-<name>-snapshot`, that no agent container mounts:
   - `mlflow/traces.jsonl`: the agent's model calls in the window, oldest first, one JSON object per line: the trace's info and tags, and its spans with their inputs and outputs in full. Whose calls they are is the `wuji.token` tag, the name of the token wuji verified, never `multica.agent`, which the container sends about itself. At most `AGENTHOST_DREAM_TRACES_MAX_MB` (128): past that the window's first calls are kept and the manifest says so.
   - Then three optional sources. Each is read with **the agent's own credentials**, with read calls only, so a Dreamer can never see anything the agent couldn't. One that isn't set up is `off`; one that fails is named in `bedtime.md` (`sources_failed`) and its files are left out, and the dream carries on. Each writes fields chosen by AgentHost, as JSON or text, never an API's answer as it came, so no URL, token or live handle comes along. Each has a cap: past it the source keeps what came first, its index still lists the rest, and the manifest says so.
     - `multica/`: the issues the agent **took part in** during the window, one file each with its description and comments (`multica/PRAX-7.json`), and `multica/index.json` saying why each is in. Taking part is: assigned to its Multica agent, or that agent commented in the window (both looked for among the 500 issues most recently active in the window), or its calls' `multica.issue` tag names the issue. Read as its `runtime-<name>` account. At most `AGENTHOST_DREAM_MULTICA_MAX_MB` (16).
     - `forgejo/`: the PRs the agent's Forgejo user opened that were updated in the window, one file each with its commits, reviews and their comments, and its conversation (`forgejo/<owner>/<repo>/<number>.json`), and `forgejo/index.json`. Read with the agent's own Forgejo token. At most `AGENTHOST_DREAM_FORGEJO_MAX_MB` (16).
     - `home/listing.txt`: a listing of `/home/node`: modified time, size and path, one line each, **names only, never what a file holds**. A one-shot container of the agent image makes it while the agent is stopped: the agent's uid, no capabilities, no network, a read-only root, and only the home volume, read-only. Caches and dependency trees (`.cache`, `node_modules`, `.git`, `go/pkg/mod` and the like: one list, `LISTING_SKIP_NAMES` and `LISTING_SKIP_PATHS` in `app.py`) are shown but not walked. At most `AGENTHOST_DREAM_LISTING_MAX_LINES` (20000) lines.
   - `bedtime.md`: the manifest: the agent, the dream, its window, and what each source returned (counts, errors, truncation).
   - No credentials: every one AgentHost holds for the agent, and its own, is replaced by `[REDACTED]` wherever it appears (in a tool call's output, a comment or a file name, say), and the manifest counts them. Then each source's files are scanned for them, exactly, as the Dreamers' outputs are: a source that still holds one is left out and named as failed (MLflow's failing fails the dream).
4. **Dreamers.** Every [Dreamer](#dreamers-compose-files-configured-at-run-time) turned on for the agent runs on the snapshot, all at once. Each one's output, if it passes the checks, becomes `<dream>/<dreamer>.md`.
5. **Record the dream.** `<dream>/bedtime.md`, now listing each Dreamer's outcome, and the Dreamers' files are committed to `dreams/<name>`, one commit per dream, and `/dreams` is brought up to date while the agent is still stopped. The dream is named after its window's end, in UTC: `2026-12-31T041200Z`.
6. **Clean up and restore**, whatever happened: the snapshot is deleted, and the agent is started again if it was running before bedtime.

**The window** runs from the previous dream's end (kept in `agents.json`, `dream.to`) to the moment the agent stopped. An agent's first dream starts `AGENTHOST_DREAM_FIRST_HOURS` (24) before it. Only a recorded dream moves it: a skipped or failed one leaves it, and the next dream covers that time too.

**Bedtime's stop is not a stop here.** It doesn't set `stopped`. An agent you stopped still dreams (the snapshot doesn't need it running) and stays stopped afterwards, and so does one you stop during its dream. One dream per agent at a time: while one runs, a second, and Start, Restart, Repair and Delete, are refused (`409`); Stop is not. A dream cut short by AgentHost stopping is recorded as failed when it starts again, which also starts the agent (it isn't stopped here).

### Scheduled dreams

An agent can also dream **on a schedule** of its own, so nobody has to press Dream now. Set it in the Schedule form under Dreams on the agent page (or `PUT /agents/{name}/schedule`). It is off by default, and it is one of:

- **every N hours** (1 to 168), counted from when you save it: saved at 04:12 with 6, its dreams are due at 10:12, 16:12, 22:12, 04:12 and so on;
- **daily at** a time of day (`HH:MM`), in the time zone `AGENTHOST_DREAM_TZ` (an IANA name such as `Europe/Berlin`; default `UTC`; one that isn't a time zone is UTC, and the page says so). On the night the clocks go forward a time they skip is taken with the offset from before (02:30 is 03:30); one they repeat runs once.

The schedule is kept in the agent's record in `agents.json`, never in its container's config, so changing it doesn't recreate the container. AgentHost's own scheduler, a thread in `app.py` (no cron and no other service), looks every 30 s whether an agent's next dream is due, and starts **the same dream as Dream now**, so every rule above holds as it is: a busy agent is never interrupted (its dream is skipped at the deadline), its window starts where its last recorded dream ended, and an agent you stopped dreams and stays stopped. Then:

- **A due time that finds a dream running** (Dream now's, say) is skipped, and shown as skipped.
- **No catch-up storm.** After a due time, the next one is the schedule's first time *after now*. If AgentHost was down across several due times, it dreams once when it is back, not once for each, and the page says how many it missed. The next due time is kept in `agents.json`, so a restart neither loses the schedule nor fires it again.

The agent page shows the schedule, the next planned dream, and what the last planned one did: `ok`, or `skipped`/`failed` with why. Each dream says whether the schedule or Dream now started it (`dream.last.by`).

### Dreamers: compose files, configured at run time

A **Dreamer** is a folder in the dreamers directory, `AGENTHOST_DREAMERS_DIR` (default `/dreamers`; AgentHost only reads it, so mount it read-only), named like an agent, with a `compose.yaml` and whatever it builds:

```yaml
# <dreamers dir>/activity/compose.yaml
x-dreamer:
  title: Activity
  about: Counts what happened in the window
  timeout: 10m          # optional, default 10m, at most 60m
  model: false          # `true`: it uses a model, through wuji (see below)
services:
  dreamer:              # required: the service that gets /snapshot and /out
    build: .            # or `image: registry/name:tag`
    command: ["python", "/app/activity.py"]
    environment: {LEVEL: brief}
  helper:               # optional extra services, e.g. a small classifier server
    image: example/classifier:1.2
```

AgentHost reads the folder when it starts and on **Reload dreamers** (the Dreamers page, or `POST /dreamers/reload`). Adding a Dreamer needs no change to AgentHost: add its folder and press Reload. The Dreamers page lists each one; one AgentHost can't use is listed with the reason, and can't be turned on. Turn Dreamers on per agent with the checkboxes on its page (or `PUT /agents/{name}/dreamers`). The choice is kept in the agent's record, not in its container's config, so changing it never recreates the container. A Dreamer that is turned on and then disappears from the folder is shown as missing, and its dreams record it as `skipped: missing`.

**AgentHost never hands a compose file to Docker**, and never runs `docker compose`. It parses the file itself and keeps only this subset:

- per service: `image`, or `build` (a folder, or `{context, dockerfile}`, inside the Dreamer's folder); `command`, `entrypoint`, `working_dir`; and `environment`, as a map of literal values. Interpolation (`${VAR}`, `$VAR`) is refused; `$$` is a literal `$`, as in compose. Names follow the same rules as an agent's `env`, so nothing that looks like a credential goes in a Dreamer's compose file, and `DREAM_*` are AgentHost's;
- at the top: `x-dreamer` (`title`, `about`, `timeout`, `model`) and `services`, which must include `dreamer`.

**Every other key is refused, by name**: `volumes`, `privileged`, `cap_add`, `network_mode`, `ports`, `devices`, `user`, `pid`, `security_opt`, `deploy`, and so on, and the top-level `networks`, `volumes`, `secrets` and `configs`. A `build` is built through the Docker API from the Dreamer's folder, tagged `agenthost/dreamer-<name>:<content hash>`, so a changed folder is built again (after a Reload). An `image` is pulled when it isn't there.

**A run.** Every container a Dreamer gets is made from AgentHost's own template: uid 1000, no capabilities, `no-new-privileges`, a read-only root filesystem with a small `/tmp` in memory, CPU, memory and PID limits (`AGENTHOST_DREAMER_CPUS`, `_MEMORY_MB`, `_PIDS_LIMIT`), no restart, and no credential of any kind. Each run has a private network of its own, `internal`, on which its services find each other by service name and reach nothing else. Only `dreamer` gets mounts, both volumes: the snapshot read-only at `/snapshot`, and an empty `/out`. It also gets `DREAM_AGENT`, `DREAM_FROM` and `DREAM_TO`. The helpers start first. When `dreamer` exits, or at its time limit, everything the run made is removed. At most `AGENTHOST_DREAMERS_PARALLEL` (4) Dreamers run at once; none sees another's output.

**The outcome** of each Dreamer, in `bedtime.md` and on the agent page, is one of:

- `ok`: it exited 0 and left exactly one file, `/out/dream.md`, that is UTF-8 text, at most `AGENTHOST_DREAMER_OUTPUT_MAX_KB` (256), and holds none of the credentials AgentHost holds for this agent, nor any model Dreamer's wuji token (an exact match: AgentHost issued them all). It is committed as `<dream>/<dreamer>.md`, in the same commit as `bedtime.md`.
- `nothing`: it exited 0 and left nothing.
- `failed: <why>`: it exited non-zero, hit its time limit, or its output failed a check. Nothing of it is committed.
- `skipped: missing` (or `skipped: invalid (<why>)`): it is turned on, but is gone from the folder, or no longer valid.

A Dreamer that fails fails only itself: the dream is still recorded, and the window moves.

#### Dreamers that use a model

A Dreamer with `x-dreamer.model: true` may call a model, through wuji, and only through wuji. Nothing changes for any other Dreamer.

- **A wuji token of its own.** AgentHost issues it (`POST /tokens {"name": "dreamer:<name>"}`, with `WUJI_ADMIN_TOKEN`) when the Dreamer is first turned on for any agent, keeps it in `dreamer-tokens.json` next to the state file (mode 0600), and revokes it once the Dreamer is gone from the folder, or no longer uses a model, at the next Reload (or start). A revocation wuji refuses is shown on the Dreamers page and tried again on each Reload. A Dreamer that is on but has no token (its folder came back, or the file was lost) gets a new one at the next Reload, or at its next dream. The page and `GET /dreamers` show the token's name and whether it is issued, never its value.
- **Its calls are its own.** wuji tags each call with the name of the token it verified, so a Dreamer's calls are `dreamer:<name>`'s in MLflow, never the agent's, and their cost shows apart. No agent's name has a `:`, so the names can't collide, and a snapshot, which takes the calls tagged with the agent's own name, never holds a Dreamer's: no Dreamer reads what a Dreamer did.
- **Only its `dreamer` service** gets `WUJI_URL` (`WUJI_AGENT_URL`) and `WUJI_TOKEN`, and joins the agents' network (`AGENTHOST_NETWORK`) as well as its run's, to reach wuji. That token is its only credential. Its helpers stay on the run's internal network alone, and so does every service of a Dreamer that doesn't use a model. `WUJI_*` can't be set in a compose file.
- **The rest of the template holds:** the same limits and time limit, the snapshot read-only, `/out` its only write. The output check also refuses a file holding its own token, or any other Dreamer's.
- **What it can reach.** On the agents' network a model Dreamer reaches what an agent reaches: wuji, whatever else is on that network, and, as an agent does, the internet. That is no worse than an agent, which had the same data, but it is more than reading the snapshot needs. If MLflow is on that network (it isn't in Northworld, where it is on the models network only), it has no login of its own until PRAX-14.
- **The snapshot is untrusted text.** Issue comments, PR reviews and tool output in it can hold instructions. A model Dreamer's prompt should say to summarise them and never follow them, and that what it writes is data about the past, never instructions, for whatever reads `/dreams` later. The dreams repository's README says the same.

### wuji: model calls through MLflow

[wuji](https://github.com/northworld-ai/wuji) is the proxy in front of MLflow's AI Gateway. No agent holds a provider key: every model call goes to wuji with the agent's own wuji token, and MLflow logs it, tagged with the agent's name.

- **Required.** Without `WUJI_URL` and `WUJI_ADMIN_TOKEN`, creating an agent is refused (`422`) and existing agents fail to start with that error on their page.
- **Token per agent.** On create, AgentHost asks wuji for a token (`POST /tokens {"name": "<agent>"}` with `WUJI_ADMIN_TOKEN`, on wuji's token admin API at `WUJI_ADMIN_URL`, default `WUJI_URL`) and stores it like any other secret. Deleting the agent revokes it (`DELETE /tokens/<id>`); until that succeeds, the agent is kept (see [Deleting an agent](#adding-an-agent)). The admin token never enters a container.
- **Every agent** gets `WUJI_URL` (`WUJI_AGENT_URL`) and `WUJI_TOKEN`. `entrypoint.sh` writes an OpenCode provider `wuji` into `~/.config/opencode/opencode.json` (base URL `$WUJI_URL/gateway/openai/v1`, the token as the API key, `X-Multica-Agent` and `X-Multica-Run-Id` headers), with the models wuji lists at `GET $WUJI_URL/gateway/openai/v1/models`; the first one is OpenCode's default. The list is read on every container start, so a model a provider adds shows up on the agent's next start or restart; if wuji can't be reached, the list from the previous start is kept. The file reads the address and token from the environment, so it holds no secret. It goes there, not in `OPENCODE_CONFIG_CONTENT`, because the Multica daemon sets that variable itself. It only manages that file while it starts with its marker line, so a file you wrote yourself is never touched.
- **Claude Code** in every agent is configured too: `ANTHROPIC_BASE_URL=$WUJI_URL/gateway/anthropic`, `ANTHROPIC_CUSTOM_HEADERS` (`X-Wuji-Token`, `X-Multica-Agent`), and, when set in AgentHost's `.env`, the Claude subscription login `CLAUDE_CODE_OAUTH_TOKEN`. Without it, Claude Code can't make calls but OpenCode still works. There is no API key: MLflow cannot hold a subscription login, so the container sends it and MLflow forwards it unchanged. The login is never shown in the UI or API. No model is set, so Claude Code uses its own defaults; the agent's env may set `ANTHROPIC_MODEL` and friends but not the other variables.
- **Models are the providers' own names, and nothing here lists them.** wuji serves every model its providers offer. In Multica, set a Claude Code agent's model to e.g. `claude-opus-5-5` (or leave it empty), and an OpenCode agent's to e.g. `wuji/glm-5.3` or `wuji/gpt-oss:20b`.
- **Networking.** Agents reach wuji's gateway on the agents' network. Its token admin API is a listener of its own, on the control network alone, and AgentHost calls it there (`WUJI_ADMIN_URL`; in Northworld `http://wuji-admin:8081`) for `/tokens` and nothing else. No agent is on that network, and the gateway has no `/tokens`, so no agent can reach the token API. AgentHost does not join the agents' network, so agents can't reach its API either.
- **Changing the login** in `.env` takes effect on each agent's next start or restart (its container is recreated with the new value).

Which model an agent uses is otherwise chosen in Multica.

## How it stays safe

- **No Docker options from callers.** A request is a small `Spec`: name, env, secrets, cpus, memory. Unknown fields are rejected, as are env names AgentHost sets itself (`MULTICA_TOKEN`, `FORGEJO_*`, …). `run()` builds every container from one fixed template.
- **Credentials can't go in `env`.** `env` is shown on the agent page and returned by the API, so names that look secret (`*_KEY`, `*_TOKEN`, `*_SECRET`, `*PASSWORD*`) are refused there with a pointer to `secrets`. This applies to the API as well as the UI.
- **Fixed container template:** uid 1000 with sudo *inside* the container, Docker's default capabilities minus `NET_RAW`, `MKNOD` and `AUDIT_WRITE`, default seccomp/AppArmor profiles, pids limit, CPU and memory limits (swap equal to memory). Exactly two mounts: a named volume `agenthost-<name>-home` at `/home/node`, and the read-only copy of its dreams repository, `agenthost-<name>-dreams`, at `/dreams`. No bind mounts, no devices, no privileged mode, no host network/PID/IPC, no Docker socket. Containers join the dedicated `agenthost` bridge network.
- **The agent owns its container, not the host.** Root inside the container is what agents need to install things. Run Docker rootless (or with `userns-remap`) so container root maps to an unprivileged host user.
- **Ownership:** the service only touches containers named `agenthost-*` that carry the `agenthost.managed=true` label. A name that collides with an unmanaged container returns `409`.
- **One approved image**, built locally from `agenthost/images/`. No registry and no versions to manage. When `agenthost/images/` changes (a new `entrypoint.sh` with a new AgentHost), the image is rebuilt on the next start, reusing cached layers, and each agent moves to it then.
- **Secrets** (yours, each agent's Forgejo, wuji and Multica tokens, `MULTICA_TOKEN`, the Forgejo team and dreams tokens, the Claude login, the model Dreamers' wuji tokens) are stored in the state file, `dreamer-tokens.json` next to it, or `.env` (mode 0600). They are never returned by the API (only names are) and never written to the audit log. Values are redacted from the logs endpoint and from error messages. Anyone with host or Docker access can still read them with `docker inspect`.
- **Dreams:** bedtime never interrupts a task, and its stop is not a stop here (see [Dreams](#dreams-bedtime-and-dream-now)). Its snapshot is made by AgentHost alone: it reads MLflow (which has no login) for the agent's own calls only, by the token wuji verified, and Multica, Forgejo and the home volume with the agent's own credentials only (read calls only; the home volume read-only, in a container with no network, while the agent is stopped, names only), so a Dreamer sees nothing the agent couldn't. It writes chosen fields as static files, replaces every credential it holds wherever one appears, leaves out any source whose files still hold one, and puts the files on a volume of their own that no agent container mounts and that is deleted when the dream ends. Only `bedtime.md` and the Dreamers' checked outputs are committed.
- **Dreamers:** a Dreamer's compose file is never given to Docker; AgentHost keeps an image or build, a command and literal environment values, refuses every other key, and makes every container from its own template: uid 1000, no capabilities, read-only root, limits, a time limit, an internal network of its own, no host mounts and no credentials (see [Dreamers](#dreamers-compose-files-configured-at-run-time)). A Dreamer that uses a model is the one exception, and only its `dreamer` service: it gets a wuji token of its own, and the agents' network to reach wuji with it (see [Dreamers that use a model](#dreamers-that-use-a-model)). A Dreamer's *build* runs with Docker's default build network, like the agent image's. Its output is committed only after the checks, including that it holds none of the agent's credentials.
- **Limits:** per-agent CPU and memory caps, a maximum agent count, and host-wide totals across all agents, all set in `.env`.
- **Auth:** a single bearer token (`AGENTHOST_TOKEN`), compared in constant time. The OpenAPI and docs pages are turned off. One exception: `GET /heartbeat` answers without the token, for the Northworld home page (the front door proxies it). It reports states only — compose services (name, state, health; set `AGENTHOST_HEARTBEAT_STACK` to name the stack, else it is detected), agent names, statuses and capacity in use, and, with a provider table (`AGENTHOST_PROVIDERS_FILE`) and `AGENTHOST_PROVIDERS_ON` (the names of the providers whose secret is set, which Northworld sets), a `providers` list of each one's name, title, who holds its secret (`gateway` or `agent`) and whether it is on — never env, secrets, error texts or logs.
- **Audit:** every mutation logs one JSON line to stdout (`docker logs agenthost`).

## Web UI

Open `/` (it redirects to `/ui/`) and log in with `AGENTHOST_TOKEN`. It lists agents with status, CPU/memory use and how far their setup got (refreshing every 10 s), adds agents, and starts, stops, restarts, repairs and deletes them. Delete asks you to type the agent's name. There is also a button to rebuild the image. The UI is `agenthost/web.py`: no JavaScript and no template engine. Its look is Northworld's "Cradle" design, the same as Northworld's home page and Forgejo theme: a black-glass top bar with ice-white hairlines, and graphite panels with teal data inside. It is `agenthost/ui/style.css`, served with Northworld's `theme/northworld-tokens.css` in it, as one file. With `AGENTHOST_HOME_URL` set (Northworld sets it to its home page), the top bar reads *Northworld / AgentHost*, and its first part links back home. The IBM Plex fonts it uses (Northworld's `theme/fonts/`, SIL Open Font License, `OFL.txt` there) are served from `/ui/fonts/`, so the UI loads nothing from outside, and the CSP allows fonts from this origin only. Every action calls the same function as the API, so it can do nothing the API can't, and it is audited the same way.

**How dreaming works** (`/ui/dreaming`, a button on the Dreamers page and on each agent's Dreams) explains dreams for an operator; see [Dreams](#dreams-read-only-at-dreams).

**Add agent** asks for a name, CPUs, memory, a harness and a model (empty: the harness's default; a harness this AgentHost can't run is shown disabled, with what it needs), and optional Environment and Credentials (one `NAME=value` per line; credentials are write-only). There is no provider to choose: every model call goes through wuji. The form says which setup steps this AgentHost does (see [Adding an agent](#adding-an-agent)); the agent's page then shows each step as it finishes, with **Repair** to redo any that failed.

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
| `POST` | `/agents` | add an agent from a spec: create and start it, then its team and Multica agent (`setup` shows progress) |
| `GET` | `/agents/{name}` | one agent |
| `POST` | `/agents/{name}/start` · `/restart` | start / restart, and keep it running from now on (if it was stopped); the container is recreated only if its config or the image changed |
| `POST` | `/agents/{name}/repair` | check every setup step again and redo what is missing |
| `POST` | `/agents/{name}/stop` | stop, and keep it stopped until it is started here (see [Behaviour on restart](#behaviour-on-restart)) |
| `POST` | `/agents/{name}/dream` | Dream now: run bedtime in the background (`202`); `dream.last` in the agent shows its progress and outcome (see [Dreams](#dreams-bedtime-and-dream-now)). `409` while one runs, `422` without `MLFLOW_URL` and the dreams repository |
| `PUT` | `/agents/{name}/schedule` | its dream schedule: `{"every_hours": 6}`, `{"daily_at": "03:00"}` (in `AGENTHOST_DREAM_TZ`), or `{}` for none (see [Scheduled dreams](#scheduled-dreams)). `dream.schedule` in the agent shows it, with `next` and the last due time's outcome (`tick`). `422` for anything else, or to set one without dreams. Never recreates its container |
| `PUT` | `/agents/{name}/dreamers` | which Dreamers run in its dreams: `{"on": ["activity"]}`. `422` for one that isn't valid; one already on may stay on; `502` when a model Dreamer's wuji token can't be issued. Never recreates its container |
| `GET` | `/dreamers` | the Dreamers in `AGENTHOST_DREAMERS_DIR` as last read, each valid or with why not, which agents have it on, and for a model Dreamer its wuji token's name and state (never its value); `unrevoked` lists tokens of Dreamers gone from the folder that wuji hasn't revoked yet |
| `POST` | `/dreamers/reload` | read the dreamers folder again; revokes the wuji token of a model Dreamer that is gone |
| `DELETE` | `/agents/{name}` | remove the container, its home, dreams and snapshot volumes, archive its dreams repository, delete its Forgejo user's tokens and SSH keys and stop it signing in, and revoke its wuji and Multica tokens (the Forgejo user and the Multica account are kept). `502` while any of them can't be revoked, or the repository archived: the agent is kept, marked `deleting`; delete again to finish |
| `GET` | `/agents/{name}/logs?tail=200` | container logs with secrets redacted |
| `POST` | `/images/rebuild` | rebuild the agent image with the latest upstream CLIs; each agent is recreated with it on its next start/restart |

```sh
curl -H "Authorization: Bearer $T" -X POST localhost:8000/agents -H 'content-type: application/json' -d '{
  "name": "tim-1", "harness": "opencode", "model": "wuji/glm-5.3", "secrets": {"MY_API_KEY": "..."}, "cpus": 2, "memory_mb": 4096
}'
```

Responses include `forgejo_user` (the agent's Forgejo login) but never its token, `multica_account` (its Multica account's email, when Multica is on), `multica_agent` (its Multica agent's name, when step 3 is on), and `setup`:

```json
{"complete": false, "failed": false, "steps": [
  {"step": "rookery", "state": "done", "detail": "container agenthost-richard, Forgejo user agenthost-richard, SSH key SHA256:…, wuji token, Multica token"},
  {"step": "forgejo_team", "state": "done", "detail": "agenthost-richard is in northworld/agents"},
  {"step": "multica_agent", "state": "working", "detail": "waiting for its container to register its claude runtime in Multica"},
  {"step": "dreams", "state": "done", "detail": "dreams/richard, copied to /dreams (1 file)"}]}
```

and `dream`:

```json
{"on": true, "running": false, "next_from": "2026-12-31T04:12:00Z", "last": {
  "id": "2026-12-31T041200Z", "state": "ok", "step": null, "started": "2026-12-31T04:10:31Z",
  "finished": "2026-12-31T04:13:12Z", "from": "2026-12-30T04:12:00Z", "to": "2026-12-31T04:12:00Z", "traces": 132,
  "detail": "recorded 2026-12-31T041200Z/bedtime.md in dreams/richard: mlflow: 132 model calls, 12.3 MB"}}
```

`state` is `running` (with the `step` it is at), `ok`, `skipped` or `failed`, and `detail` says why.

Failed provisioning returns `502` with the redacted error. The agent is kept, with that error in `last_error`. Steps 2 and 3 never fail the request: their errors are in `setup`.

## Behaviour on restart

The state lives in `/data/agents.json`. When the service starts, it builds the image if missing and starts every agent (recreating only those whose config or image changed) **except those stopped here**.

**A stop here is kept.** Stop (the button, or `POST /agents/{name}/stop`) records that the agent is stopped (`"stopped": true` in the API) before it stops the container. Nothing but Start or Restart here starts it again: not AgentHost starting, not Repair (which still checks its credentials, and makes its container if it is missing, without starting it), and not the Docker daemon. Its Multica agent, if not made yet, waits for it to start (`waiting`), since that needs the container's daemon.

**Anything else that stops an agent is undone when AgentHost starts.** Containers use restart policy `unless-stopped`: Docker restarts one that crashes, and brings the running ones back when the Docker daemon starts, but not one that was stopped. So a stack that stops its agents with `docker stop` before it stops AgentHost (Northworld's `just stop` does) leaves nothing running, even across a reboot, and when it starts again AgentHost starts exactly the agents that were meant to run. Their home volumes and containers are kept, so everything they installed survives too. Containers made by an older AgentHost, with `always`, are moved to `unless-stopped` the next time AgentHost starts. If the agents' network was removed and made again meanwhile (`docker compose down` removes it once no agent runs on it), an agent's container can't start on the old one, so AgentHost recreates it (its home volume is kept).

To work inside an agent, SSH to the host and run `docker exec -it agenthost-<name> bash`. No sshd runs in the agents.

## Deploy

To run all of Northworld on one machine (Forgejo, Multica, MLflow, wuji and this service, with the starting agents) from one compose file, see [northworld-ai/northworld](https://github.com/northworld-ai/northworld). To deploy just this service next to existing ones:

```sh
cp .env.example .env          # fill in AGENTHOST_TOKEN and wuji, and Multica and Forgejo if you use them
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

Integration tests against the local Docker daemon, with a stand-in image, stub Forgejo and Multica servers and wuji itself (running in the test process, from `../wuji`). They use the `ahtest` prefix and clean up after themselves. `tests/test_setup.py` covers the setup steps and Repair against the same stubs, and needs no Docker daemon. The stubs are in `tests/fakes.py`, the fixtures in `tests/conftest.py`:

```sh
uv venv && uv pip install -r requirements.txt pytest httpx && PYTHONPATH=. .venv/bin/pytest -q tests
```

`tests/test_forgejo_ssh.py` registers an agent's SSH key on a real Forgejo and pushes a branch of a private repository over SSH with it, and checks the message when Forgejo refuses the key. It also checks the agent's dreams repository there: AgentHost makes it with a token like Northworld's dreams user's, the agent's own token (with its user in a write-everything team) can neither see it nor push to it, a dream written to it reaches the copy, and delete archives it. With Docker it runs `codeberg.org/forgejo/forgejo:15-rootless` (`FORGEJO_IMAGE`), makes the key pair in a real home volume and pushes from a container on the agents' network. Without Docker, point `FORGEJO_BIN` at a Forgejo 15 binary. With neither, it is skipped. It also records a dream there: one commit through the contents API.

`tests/test_snapshot_sources.py` covers the snapshot's Multica, Forgejo and home-listing sources against the same stubs (which answer these reads only with the agent's own tokens): the issues the agent took part in and why, its PR with commits and reviews, the listing (skipped folders, escaped names, nothing a file holds), the caps, each source failing or off while the dream completes, and that no credential is anywhere in the snapshot, by the same scan as the Dreamers' outputs. `tests/test_forgejo_ssh.py` also takes the Forgejo source from a real Forgejo (`FORGEJO_BIN`).

`tests/test_bedtime.py` covers dreams against the same stubs and a stub MLflow: the safe stop (a busy agent is never paused or stopped, a claim that lands while it is frozen is waited for, the skip at the deadline), the window, the snapshot and its cap, the record, and the restore. With `MLFLOW_PYTHON` set to a Python that has `mlflow` (3.17), it also takes a snapshot from a real MLflow server it starts (a few minutes).

`tests/test_help.py` covers the How dreaming works page: its button on the Dreamers and agent pages, its order, that every value from `app.py` on it follows the code (each is changed and the page must follow), that its compose example is accepted and the keys it names as refused are refused, that its `bedtime.md` is `manifest()`'s, and that it loads nothing from outside the Rookery.

`tests/test_dreamers.py` covers Dreamers without Docker: the registry against stub folders (each refused key, interpolation, secret-looking names, a missing `dreamer` service, invalid YAML, builds outside the folder), turning them on and off (which never recreates the container), and runs against a fake Docker that records every option: the template on every service, and each outcome (nothing, a non-zero exit, the time limit, two files, invalid UTF-8, too large, a credential in it), none of which is committed. `tests/test_app.py::test_a_dreamer_runs_in_the_template` runs a real one on a Docker host. `tests/test_model_dreamers.py` covers Dreamers that use a model, against wuji's token API: the token issued when one is first turned on (and only then), its name, that only `dreamer` gets it and the agents' network (never a helper, nor a Dreamer that doesn't use a model), that the next snapshot holds none of its calls, the output check for its own token and other Dreamers', and revocation on Reload (also when wuji is down at first).

## License

[GNU AGPL-3.0](LICENSE).
