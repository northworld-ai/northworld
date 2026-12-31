# Working on Northworld

## What's where

This repository is a `compose.yaml` that wires the services together, the scripts, proxy configs and home page they run, an install wizard (`install.sh`), backing up and recovering (`backup.sh`), and `.env.example` and a `Justfile` for convenience.

`compose.yaml` says which services run and how they connect: images, networks, the two ports, volumes, start order and settings. What the services run are ordinary files, which `compose.yaml` mounts read-only (its `configs:`). Compose doesn't rewrite them, so what you open is what runs. Each one reads its settings from its service's environment. They are mounted from this folder as they are, so keep them readable by everyone, as git leaves them (`forgejo-init` doesn't run as root).

| File | Run by | What it does |
|---|---|---|
| `bootstrap/setup.sh` | `setup` | creates the secrets and gives each service its share; `show`, `hosts`, `signin-link` and `signin-code` for you |
| `bootstrap/forgejo-init.sh` | `forgejo-init` | your Forgejo account, the agents' organisation and team, the starter repository, a copy of each repository in `NORTHWORLD_REPOS`, the dreams user and its private `dreams` organisation, and the Rookery's tokens |
| `bootstrap/multica-init.py` | `multica-init` | signs in to Multica, creates the workspace, mints the Rookery's and your browser's tokens, and sets the workspace's issue prefix and repository list |
| `bootstrap/agents-init.py` | `agents-init` | creates the agents in `NORTHWORLD_AGENTS` in the Rookery, Forgejo and Multica |
| `providers/providers.toml` | `setup`, `rookery` | the provider table: every way of getting a model, and where its secret lives (see [providers.md](providers.md)). Its one loader and checks are `providers/table.py`, with a command line in `providers/providers.py` |
| `providers/rules.py` | `rookery` (its image) | Northworld's name rules: what an agent, a model, a variable and a provider's secret may be called, and the names an agent may not take. `install.sh` and `agents-init.py` keep copies, which `./test.sh` checks |
| `wuji/wuji.toml` | `wuji` | wuji's connections in MLflow, one per provider the table's `wuji_connection` names; `providers.py check` holds the two to each other |
| `doors/front-door.Caddyfile` | `front-door` | your door: every web name, and signing you in |
| `doors/agent-door.Caddyfile` | `agent-door` | the agents' door: Multica and Forgejo only (web and git over SSH), and never signed in |
| `home/index.html` | `front-door` | the home page, a Caddy template the front door fills in with your domain, port, organisation and logins |
| `theme/northworld-tokens.css` | `front-door`, `forgejo` | the look as design tokens (CSS variables): the home page links it and Forgejo's theme imports it (see [design.md](design.md)) |
| `theme/fonts/` | `front-door`, `forgejo` | IBM Plex Sans and Mono (SIL Open Font License, `OFL.txt`), served next to the tokens |
| `theme/forgejo-theme.css`, `forgejo-logo.svg`, `forgejo-favicon.svg` | `forgejo` | the **northworld** theme (Forgejo's dark theme on Northworld's tokens), logo and icon, installed as Forgejo custom assets |
| `theme/forgejo-extra-links.tmpl` | `forgejo` | the link from Forgejo's top bar back to the home page |
| `theme/mlflow-theme.css` | `front-door` | MLflow's look (its dark mode on the tokens), served on MLflow's name at `/northworld/`, next to the tokens and fonts |
| `theme/mlflow-head.html` | `mlflow` (its image) | the two lines the image adds to MLflow's page: dark mode on, and a link to `mlflow-theme.css` |
| `dreamers/<name>/` | the Rookery, at bedtime | a Dreamer: reads a dream's snapshot and writes one file ([dreamers/README.md](../dreamers/README.md)); most share `dreamers/dreamlib.py` and the image the `dreamers` service builds |
| `theme/multica/` | you, in Multica | the **Northworld** theme for Multica (a Multica theme package; `just multica-theme` zips it to import) |

The Rookery (`rookery/`) talks to its four services through one module each, its role: the forge (Forgejo), the board (Multica), the gateway (wuji and MLflow) and the fleet (Docker). [architecture.md](architecture.md) says what each role must provide, and what in it is Forgejo's or Multica's alone.

Each part's reference is a page of its own: [the Rookery](rookery.md) and [wuji](wuji.md) (`wuji/`, the model gateway). Their READMEs say where their code is.

To run a bootstrap step by hand, set the variables its service sets in `compose.yaml`. The paths and addresses a script uses are at its top, each with a variable that changes it (`NW_SECRETS_DIR` for `setup.sh`, `NW_RUN_DIR` for `forgejo-init.sh` and `agents-init.py`, the `NW_*_FILE` variables for `multica-init.py`, and the service addresses), so you can point it at a scratch directory or at stand-ins. `agents-init.py` shows an example in its header.

## Testing

`just test` runs every suite: the Rookery's tests (`rookery/tests`), wuji's (`wuji/tests`) and `./test.sh`. It runs all three and fails if any one fails. It needs [uv](https://docs.astral.sh/uv/): the root `pyproject.toml` makes `rookery/`, `wuji/` and `providers/` one uv workspace, which `just test` sets up in `.venv` (`uv sync`), with one pytest configuration. The images don't use this environment; each installs its own dependencies. `.venv` resolves wuji's with the Rookery's pins (fastapi holds back starlette, for one), so `just test` runs wuji's suite in an environment resolved from `wuji/pyproject.toml` alone, as wuji's image is: `uv run --isolated --no-project --with-editable './wuji[dev]' pytest wuji/tests`. One suite alone: that, or `.venv/bin/pytest rookery/tests` (or one file). Without a Docker daemon, the Rookery's `tests/test_app.py` is skipped, and says so.

The Rookery's tests share one fake per service in `rookery/tests/fakes.py` (Forgejo, Multica and MLflow, on one small HTTP stub base, and the container side), and their fixtures in `rookery/tests/conftest.py`. wuji in them is wuji itself, its gateway and its token admin API running in the test process, so they call its real token API, at `WUJI_ADMIN_URL`.

Compose builds the Rookery and wuji from `rookery/` and `wuji/` here, so a commit says exactly what runs. Their build context is the repository's root (wuji's image carries the root `LICENSE`); `rookery/Dockerfile.dockerignore` and `wuji/Dockerfile.dockerignore` let in only what each Dockerfile copies.

### The Rookery's tests

The paths here are under `rookery/`. Most run without Docker, against the fakes and wuji itself; `tests/test_app.py` runs against a real Docker daemon, with a stand-in image (`tests/image`), and uses the `ahtest` prefix and cleans up after itself.

- `tests/test_golden.py` holds today's behaviour fixed: every container option, the API's answers, the UI's pages and the state files, against the files in `tests/golden/`. A change to any of them fails a test that names it.
- `tests/test_setup.py` covers the setup steps and Repair against the fakes.
- `tests/test_forgejo_ssh.py` registers an agent's SSH key on a real Forgejo and pushes a branch of a private repository over SSH with it, and checks the message when Forgejo refuses the key. It also checks the agent's dreams repository there: AgentHost makes it with a token like Northworld's dreams user's, the agent's own token (with its user in a write-everything team) can neither see it nor push to it, a dream written to it reaches the copy, and delete archives it. It also records a dream there (one commit through the contents API), and takes the snapshot's Forgejo source from it. With Docker it runs `codeberg.org/forgejo/forgejo:15-rootless` (`FORGEJO_IMAGE`), makes the key pair in a real home volume and pushes from a container on the agents' network. Without Docker, point `FORGEJO_BIN` at a Forgejo 15 binary. With neither, it is skipped.
- `tests/test_snapshot_sources.py` covers the snapshot's Multica, Forgejo and home-listing sources against the fakes (which answer these reads only with the agent's own tokens): the issues the agent took part in and why, its PR with commits and reviews, the listing (skipped folders, escaped names, nothing a file holds), the caps, each source failing while the dream completes, and that no credential is anywhere in the snapshot, by the same scan as the Dreamers' outputs.
- `tests/test_bedtime.py` covers dreams against the fakes and a fake MLflow: the safe stop (a busy agent is never paused or stopped, a claim that lands while it is frozen is waited for, the skip at the deadline), the window, the snapshot and its cap, the record, and the restore. With `MLFLOW_PYTHON` set to a Python that has `mlflow` (3.17), it also takes a snapshot from a real MLflow server it starts (a few minutes).
- `tests/test_help.py` covers the How dreaming works page: its button on the Dreamers and agent pages, its order, that every value from the code on it follows the code (each is changed and the page must follow), that its compose example is accepted and the keys it names as refused are refused, that its `bedtime.md` is `manifest()`'s, and that it loads nothing from outside the Rookery.
- `tests/test_dreamers.py` covers Dreamers without Docker: the registry against stub folders (each refused key, interpolation, secret-looking names, a missing `dreamer` service, invalid YAML, builds outside the folder), turning them on and off (which never recreates the container), and runs against a fake Docker that records every option: the template on every service, and each outcome (nothing, a non-zero exit, the time limit, two files, invalid UTF-8, too large, a credential in it), none of which is committed. `tests/test_app.py::test_a_dreamer_runs_in_the_template` runs a real one on a Docker host.
- `tests/test_model_dreamers.py` covers Dreamers that use a model, against wuji's token API: the token issued when one is first turned on (and only then), its name, that only `dreamer` gets it and the agents' network (never a helper, nor a Dreamer that doesn't use a model), that the next snapshot holds none of its calls, the output check for its own token and other Dreamers', and revocation on Reload (also when wuji is down at first).
- `tests/test_guarantees.py` checks that every guarantee in `agenthost/__init__.py` names a function that exists, and `tests/test_seams.py` the roles' seams ([architecture.md](architecture.md)).

### wuji's tests

`wuji/tests` run without MLflow. With `WUJI_TEST_MLFLOW_URL` set to a disposable MLflow (they create endpoints there), they also run against it:

```sh
WUJI_TEST_MLFLOW_URL=http://127.0.0.1:5000 uv run --isolated --no-project --with-editable './wuji[dev]' pytest wuji/tests
```

### `./test.sh`

`./test.sh` checks this repository without a Docker daemon:

- the compose file parses, with no settings and with `.env.example`;
- there are exactly two published ports, both on `127.0.0.1`: the front door's web port, and Forgejo's SSH port, which clone URLs carry (with the defaults and with custom ports). The front door is stock Caddy and speaks only HTTP;
- agents share their network with only their door and wuji;
- the Docker socket and the names are where these docs say;
- adding an agent is the Rookery's alone: it has the team setting, the Multica workspace and the team token. `agents-init` holds the Rookery's token, and Multica's only for the starter task;
- every config `compose.yaml` mounts is the file in this repository that the table above names;
- the home page's heartbeat is wired: the page reads `/heartbeat`, and the front door proxies it to the Rookery. The front door gives the page every value it shows, and, with `caddy`, serves it with the domain, port, organisation and logins filled in;
- signing you in is wired: Forgejo trusts the header, the browser's Multica token is only multica-init's and the front door's, and the agents' door strips the header. With a `caddy` that has caddy-l4, both doors also run in front of stand-ins: only a request with your cookie is signed in, the cookie is given only for the key or your password (never with a `401`), and the agents' door never signs anyone in. The agents' door also passes SSH to a stand-in for Forgejo on both its SSH ports, and the front door's web port doesn't;
- every file the Rookery's and wuji's Dockerfiles copy gets through their `Dockerfile.dockerignore`, so a missing font or source file fails here and not in a build;
- the Rookery's own parser (in `.venv`) reads every Dreamer in `dreamers/`;
- the bootstrap scripts and `install.sh` lint and run, and `agents-init.py` runs on its own (it refuses a bad agent name before calling anything). Against a stand-in Rookery, it repairs the agents it lists, existing ones with a service's name or an `agenthost-` name too, and refuses either for a new one;
- the name rules in `install.sh` and `agents-init.py` are copies of `providers/rules.py`'s, and the names an agent may not take are `compose.yaml`'s services and aliases;
- `providers.py check` holds the provider table and `wuji/wuji.toml` to each other, and `not-set`, which `setup.sh` writes for a gateway secret you didn't give, is what wuji reads as no key;
- `multica-init.py` against a stand-in Multica: the workspace is created as `NW` and follows `NORTHWORLD_ISSUE_PREFIX`, and each URL in `NORTHWORLD_REPOS` is listed once, next to repositories you added in Multica;
- `forgejo-init.sh` against a stand-in Forgejo: each repository in `NORTHWORLD_REPOS` that's missing is imported once, private and not a mirror, one that fails is reported and tried again on the next run, and setup carries on. With `forgejo` installed it also runs against a real Forgejo, where it also checks the dreams user: not an admin, alone in its private organisation, with a token that writes there and nowhere else; and `NW_TEST_GITHUB=1` adds a real import of a public repository from GitHub;
- `backup.sh` runs against a stand-in for Docker: a backup stops a running Northworld, holds `.env` and the volumes of the compose project and of its agents (and an agent's home whose container is gone), and starts it again; none of another project or another Rookery. Recovering asks first, puts back each volume's contents, modes and labels and `.env` (keeping the old one), removes what the backup doesn't have, and leaves Northworld stopped. A file that isn't a backup is refused before anything changes;
- the wizard runs end to end against a stand-in for Docker. It finds both default ports taken and offers others, refuses the web port as the SSH port, refuses a bad issue prefix and a bad repository, keeps a service's name or an `agenthost-` name for an agent `.env` already lists (and its name rules refuse either for a new agent), writes `.env` and the hosts entries from the answers it's given, shows what setup imported and what it couldn't, hands `multica-init` its sign-in code while `up` waits, and sees git over SSH answer. A second run with `--yes` changes nothing, and a missing model key is refused.
- the Dreamers, with `python3` only: each one's tests run it on the one fixture snapshot in `dreamers/testkit.py`, as the Rookery would (a model Dreamer against a stand-in for wuji). `just dreamers-test` runs just these.

It needs the `docker` CLI with Compose, and `.venv` (`uv sync`, which `just test` runs). It uses `shellcheck`, `just` and a `caddy` built with caddy-l4 when they're installed.

When a Docker daemon answers, it also starts Forgejo from `compose.yaml` as shipped, theme files and all, in a throwaway Compose project with new volumes, and checks that it becomes healthy and serves the northworld theme. It does this twice: on a new volume, and on one where an earlier start left Forgejo's `custom` directory owned by root (Docker creates it for the theme files; `forgejo-volume` hands it back to Forgejo before Forgejo starts). It pulls Forgejo's image, takes a minute or two, and removes what it created. `NW_TEST_DOCKER=0 ./test.sh` skips it.

`just loc` counts the lines of this repository per area (code and config, tests, docs, boilerplate), with the Rookery and wuji as rows of their own; `just loc --files` lists each file with its area. [loc-baseline.md](loc-baseline.md) is the count before the Smash series.
