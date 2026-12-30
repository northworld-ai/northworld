# Northworld

This repository runs all of Northworld on one computer, such as a work laptop: Forgejo (git), Multica (the task board), the MLflow AI Gateway, wuji, the Rookery, and a home page that links to them and shows a live heartbeat of what is running. It is a `compose.yaml` that wires the services together, the scripts, proxy configs and home page they run (see [What's where](#whats-where)), an install wizard (`install.sh`), and `.env.example` and a `Justfile` for convenience. Nothing is reachable from the network. You and the agents use the same addresses.

## What you need

- **Docker.** On a Mac or Windows laptop, [Docker Desktop](https://www.docker.com/products/docker-desktop/). On Linux, Docker Engine 26 or later with Compose v2.30 or later. Apple Silicon is fine.
  - Give Docker about 4 CPUs, 8 GB of memory and 15 GB of disk.
- **On Windows, WSL.** Run the wizard (and `just`) from a WSL terminal, with Docker Desktop's WSL integration turned on.
- **[just](https://just.systems)** (optional; `brew install just`). Every recipe is either the wizard or a plain `docker compose` command, listed below, so you can skip it.
- **A model key.** A Claude subscription login (`claude setup-token`) or an Ollama Cloud key, or both.
- **Internet access.** The first start downloads images and builds the Rookery and wuji from their public repositories, [northworld-ai/rookery](https://github.com/northworld-ai/rookery) and [northworld-ai/wuji](https://github.com/northworld-ai/wuji). After that, agents use it for model calls and package installs.

## Install

```sh
git clone https://github.com/northworld-ai/northworld.git && cd northworld
./install.sh
```

`install.sh` is a wizard. It walks you through six steps and tells you how to fix anything it finds:

1. **Checks this machine.** Docker and Compose are installed, running and new enough. Docker has enough CPUs, memory and disk. Both ports are free: the web port and git's SSH port. The sources the Rookery and wuji build from can be reached. With rootless Docker, it also checks that the ports can be opened, and offers the one-time fix.
2. **Asks for your settings.** It asks for your username, email and password (or generates one), and a model key. Then the starting agents, each with its harness and model (default `richard=claude:claude-sonnet-5-5`, or `richard=opencode:wuji/glm-5.3` without a Claude login), the domain, the web port and the git SSH port. Enter keeps the value shown. It shows a summary, then writes `.env` (mode 0600) and keeps its comments.
3. **Points the names at this machine.** It adds the five names to `/etc/hosts` (with sudo, once), unless they already resolve. On WSL it also tells you what to add to the Windows hosts file. With a real domain, it shows the wildcard DNS record that does this instead.
4. **Starts Northworld** with `docker compose up -d`. The first start takes about 5–10 minutes. During that time it:
   - generates every internal secret, and gives each service only its own;
   - creates **your** Forgejo account (an admin), and the organisation `northworld` with an `agents` team that can write to every repository in it;
   - signs in to Multica as you and creates the **Northworld** workspace, which you own. Multica sends no email: it prints each one-time sign-in code to its logs. The wizard reads the code `multica-init` asked for and hands it over, so this happens without you;
   - creates the model routes in MLflow.

   If a service fails, the wizard shows which one, and the end of its log.
5. **Checks the front door** answers, by address and by name, and that git over SSH answers on its port.
6. **Waits for the starting agents.** The Rookery builds the agent image, then adds each agent in `NORTHWORLD_AGENTS` (see [Add an agent](#add-an-agent)): its container, its Forgejo user in the `agents` team, its own Multica runtime account, and a Multica agent of the same name. It shows each step as it finishes. Ctrl-C stops the waiting, not Northworld.

At the end it prints every address and your login, with what to do next. It also offers to open `http://northworld.internal`, signed in (see [Sign in once](#sign-in-once)).

**Running it again is safe.** It starts from your current `.env`, and setup leaves alone anything that already exists. Run it again to change a setting, or to carry on after fixing a problem. A few settings can't be changed after the first start (see [Day to day](#day-to-day)), and it warns before changing those.

| | |
|---|---|
| `./install.sh` (`just install`) | the wizard |
| `./install.sh --yes` | the same, with no questions: `.env` as it is (for scripts) |
| `./install.sh check` (`just check`) | only check this machine |
| `./install.sh hosts` (`just hosts`) | only add the names to `/etc/hosts` |

**By hand**, without the wizard:

```sh
cp .env.example .env && chmod 600 .env   # then edit it: you, a model key, NORTHWORLD_AGENTS
docker compose run --rm --no-deps setup hosts | sudo tee -a /etc/hosts   # or a wildcard DNS record → 127.0.0.1
docker compose up -d   # a first start waits here for multica-init's sign-in code. In a second terminal:
docker compose logs -t multica-api | grep "Verification code"     # the newest code and its time
docker compose run --rm --no-deps setup signin-code <that code>
docker compose run --rm --no-deps setup show
```

## Use it

0. **Sign in once** in your browser: the wizard does it for you, or see [below](#sign-in-once). After that every link on the home page opens signed in.
   **First task:** a first start creates a private repository, `northworld/starter`, with a typo in its README and a protected `main`, and gives the first agent an issue to fix it. Its pull request appears at `http://git.northworld.internal/northworld/starter/pulls` a few minutes later. Approving and merging it exercises the board, a model, the agent's Git credentials and review, all at once.
1. **Forgejo** (`http://git.northworld.internal`): create a repository in the **northworld** organisation and push to it:
   ```sh
   git push http://git.northworld.internal/northworld/myrepo.git main
   ```
   Every agent can work in every repository of that organisation, and nowhere else. To keep a repository away from the agents, create it under your own name instead.

   **Over SSH** instead: add your public key in Forgejo (**Settings → SSH / GPG keys**), then copy a repository's SSH URL and use it as it is:
   ```sh
   git clone ssh://git@git.northworld.internal:2222/northworld/myrepo.git
   ```
   Your private key stays where it is, with your own `ssh`: Forgejo only checks it against the public key you added.
2. **Multica** (`http://multica.northworld.internal`): open the **Northworld** workspace. Not signed in (another browser)? Sign in with your email. The one-time code is in the backend's logs: `just show` prints the newest one with its time (each lasts 10 minutes; ask for a fresh one on the login page, then `just show` again). Inviting someone to the workspace works the same way: their invitation link appears in `docker compose logs multica-api`. Write an issue that names the repository's URL and assign it to Richard.
3. The agent's pull request appears in Forgejo. Review it and merge.

### Add an agent

In the Rookery (`http://rookery.northworld.internal`), press **Add agent**, give it a name, a harness and a model, and it does every step for you:

1. **Container and credentials:** its container, its own Forgejo user (`agenthost-<name>`) and its wuji token.
2. **Forgejo team:** that user joins the `agents` team, so it can work in every repository of the organisation.
3. **Multica registration:** once the container has registered its runtime in Multica (a minute or two), the assignable Multica agent: same name, capitalised (`gilfoyle` → `Gilfoyle`), on the runtime of its harness, with its model.

| Harness | | Default model | Needs |
|---|---|---|---|
| `claude` | Claude Code | `claude-sonnet-5-5` | the Claude login |
| `opencode` | OpenCode | `wuji/glm-5.3` | |

Models go by the provider's own names (`claude-opus-5-5`, `wuji/gpt-oss:20b`, …): wuji serves every model its providers offer. An agent keeps the harness and model it was added with; change the model later on the agent in Multica.

The agent's page shows each step. When it says **Set up**, assign the agent an issue in Multica. If a step failed (the agent has a ⚠ in the Rookery and on the home page), the page says why: fix that, then press **Repair**. Repair checks every step again and redoes whatever is missing, such as a lost container, a user taken out of the team or a deleted Multica agent, and changes nothing that exists. The Rookery also does this for every agent whenever it starts.

Adding an entry to `NORTHWORLD_AGENTS` (`name=harness:model`, comma-separated) and running `just up` does the same: `agents-init` asks the Rookery to add each agent in the list, or to repair it if it exists already.

The agent uses exactly the URL you wrote. Inside Docker, `multica.` and `git.` lead to the same services as in your browser, and the SSH URL Forgejo shows works for agents too (with their own keys).

## Addresses

| | Address | Login |
|---|---|---|
| Home | `http://northworld.internal` | none |
| Multica | `http://multica.northworld.internal` | signed in; else your email, and the code: `just show` |
| Forgejo | `http://git.northworld.internal`; SSH: `ssh://git@git.northworld.internal:2222/…` | signed in; else you; SSH: your key |
| Rookery | `http://rookery.northworld.internal` | signed in; else the Rookery token (`just show`) |
| MLflow | `http://mlflow.northworld.internal` | signed in; else you |

"Signed in" means a browser that has signed in once on the home page:

### Sign in once

Open the sign-in link `just show` prints (`http://northworld.internal/sign-in?key=…`; the wizard opens it for you), or press **Sign in** on the home page and give your username and password. Either way the front door gives this browser a cookie, `northworld_you`, and from then on it signs you in to Forgejo, Multica, the Rookery and MLflow on each request: no login pages, no codes. It lasts a year, per browser. **Sign out** on the home page removes it (Forgejo and Multica keep their own session for a while; sign out there too if you need to).

How the front door does it, for requests that carry the cookie only:

- **Forgejo:** names you in `X-WEBAUTH-USER` (Forgejo's reverse-proxy sign-in, for its web pages; the API still needs a token). For every other request both doors remove that header, so nobody else can name a user.
- **Multica:** sends your browser's own Multica token, which `multica-init` mints next to the Rookery's one and only the front door reads.
- **The Rookery:** sends its token (the Rookery's UI accepts the API's bearer token).
- **MLflow:** skips the password prompt.

Use the names, not `127.0.0.1`: the cookie belongs to `northworld.internal` and its subdomains.

Northworld uses two ports, both bound to `127.0.0.1`:

- **The web port, 80.** Every page above, routed by name. If port 80 is taken, set `NORTHWORLD_PORT` (e.g. `8080`); every web address then carries that port. Rootless Docker on Linux can't open port 80 until you allow it once: `echo net.ipv4.ip_unprivileged_port_start=80 | sudo tee /etc/sysctl.d/90-northworld.conf && sudo sysctl --system`.
- **The git SSH port, 2222.** Forgejo's own SSH server; the front door isn't in between. If 2222 is taken, set `NORTHWORLD_SSH_PORT` (e.g. `2223`). Forgejo's SSH URLs carry it, and inside Docker the agents' door answers on the same port, so the URL works as shown for you and for the agents.

The home page also shows a **heartbeat**: a dot per service and per agent, plus the capacity in use, refreshing every 30 s. It comes from the Rookery (it has the Docker socket), so a missing Rookery is itself shown as a red line.

## How it stays safe

The guide's three rules, and what enforces each:

- **Nothing reaches in.** Both ports, web and git SSH, are bound to `127.0.0.1`, so nothing here is reachable from any network the machine is on. Agents publish nothing, and they get their work by connecting out to Multica.
- **Model calls leave through one gateway.** Only MLflow holds provider keys, and only wuji calls it. Each agent has its own wuji token, and every call is recorded in MLflow, tagged by agent.
- **Code leaves through review.** Each agent is an ordinary Forgejo user in the `agents` team. The team can write to the organisation's repositories, and cannot create repositories or administer anything. You review and merge.

What each part can reach:

- **Agents** are on their own network. There they find two things:
  - **the agents' door**, a second front door that serves only `multica.` and `git.`, plus Forgejo's SSH;
  - **wuji**, for model calls.
  
  They can't reach the Rookery, MLflow or the home page: nothing on their network answers for those. They can't read the sign-in codes either: with no email, those are printed to `multica-api`'s logs, which only the host can read. Agents do share that one network with each other, as in the guide, and nothing listens inside an agent unless the agent starts it.

  Each agent's Multica daemon signs in as its **own runtime account** (`runtime-<name>`, a plain member of the Northworld workspace and nothing else), with a workspace-bound, expiring token the Rookery mints. Nothing an agent can read — env, files, volumes — can act as you, reach another workspace, mint Multica tokens, or drive another agent's runtime.
- **Your front door** is the only thing on the web port, and it speaks only HTTP. The git SSH port is Forgejo's SSH server, which lets in only registered keys. Neither is on the agents' network.
- **Signing you in** depends on one thing only: the `northworld_you` cookie. The front door hands it out for your password or the sign-in link, and its key is in the front door's share of the secrets alone, so an agent can't get it: not from the home page, the heartbeat or any log. It is `SameSite=Strict` and `HttpOnly`, so a website you visit can't send it along to act as you, and a page can't read it. The agents' door never signs anyone in, and it strips `X-WEBAUTH-USER`.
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

**What this doesn't protect against:**
- On Docker Desktop, every container shares one Linux VM, so the VM is the outer wall. On Linux, rootless Docker makes root inside an agent an unprivileged user on the host.
- Anyone who can run `docker` on this machine can read every secret.
- Anyone who uses your browser, signed in, is you everywhere. Sign out on the home page to stop that.
- The Claude login is shared by every agent.
- Agents can reach the internet, by design. Anything an agent holds can leave that way. The agent holds only its own revocable tokens (Forgejo, wuji, and its own Multica runtime account's — a plain member of this workspace, workspace-bound and expiring) and the Claude login.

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
| `just down` | `docker compose down` | stop the services. Agents keep running; stop them in the Rookery |
| `just destroy` | | delete everything: repositories, issues, agents, secrets |

- **Agents you remove** from `NORTHWORLD_AGENTS` aren't deleted. Delete them in the Rookery, and archive them in Multica.
- **Changing `NORTHWORLD_DOMAIN`, `NORTHWORLD_PORT`, your user or the organisation after the first start** isn't handled for you. Forgejo has already written addresses into clone URLs, and the accounts already exist. Settle them before the first `just up`.
- **Changing `NORTHWORLD_SSH_PORT`** is fine: `just up` (or `./install.sh`) applies it, Forgejo shows the new port in its SSH URLs, and agents need nothing. Point your own SSH clones at the new port: `git remote set-url origin ssh://git@git.northworld.internal:<port>/<owner>/<repo>.git` (Forgejo shows the exact URL). The first fetch asks you to trust the host key on the new port; it is the same Forgejo key. If your `~/.ssh/config` sets a `Port` for `git.northworld.internal`, change it too.
- **Setup runs on every start** and changes nothing that already exists. If a step fails, `just ps` shows which one, `just logs <it>` shows why, and `just up` tries again.

## What's where

`compose.yaml` says which services run and how they connect: images, networks, the two ports, volumes, start order and settings. What the services run are ordinary files, which `compose.yaml` mounts read-only (its `configs:`). Compose doesn't rewrite them, so what you open is what runs. Each one reads its settings from its service's environment. They are mounted from this folder as they are, so keep them readable by everyone, as git leaves them (`forgejo-init` doesn't run as root).

| File | Run by | What it does |
|---|---|---|
| `bootstrap/setup.sh` | `setup` | creates the secrets and gives each service its share; `show`, `hosts`, `signin-link` and `signin-code` for you |
| `bootstrap/forgejo-init.sh` | `forgejo-init` | your Forgejo account, the agents' organisation and team, and the Rookery's and agents-init's tokens |
| `bootstrap/multica-init.py` | `multica-init` | signs in to Multica, creates the workspace, mints the Rookery's and your browser's tokens |
| `bootstrap/agents-init.py` | `agents-init` | creates the agents in `NORTHWORLD_AGENTS` in the Rookery, Forgejo and Multica |
| `doors/front-door.Caddyfile` | `front-door` | your door: every web name, and signing you in |
| `doors/agent-door.Caddyfile` | `agent-door` | the agents' door: Multica and Forgejo only (web and git over SSH), and never signed in |
| `home/index.html` | `front-door` | the home page, a Caddy template the front door fills in with your domain, port, organisation and logins |
| `theme/northworld-tokens.css` | `front-door`, `forgejo` | the look as design tokens (CSS variables): the home page links it and Forgejo's theme imports it |
| `theme/fonts/` | `front-door`, `forgejo` | IBM Plex Sans and Mono (SIL Open Font License, `OFL.txt`), served next to the tokens |
| `theme/forgejo-theme.css`, `forgejo-logo.svg`, `forgejo-favicon.svg` | `forgejo` | the **northworld** theme (Forgejo's dark theme on Northworld's tokens), logo and icon, installed as Forgejo custom assets |
| `theme/forgejo-extra-links.tmpl` | `forgejo` | the link from Forgejo's top bar back to the home page |
| `theme/mlflow-theme.css` | `front-door` | MLflow's look (its dark mode on the tokens), served on MLflow's name at `/northworld/`, next to the tokens and fonts |
| `theme/mlflow-head.html` | `mlflow` (its image) | the two lines the image adds to MLflow's page: dark mode on, and a link to `mlflow-theme.css` |
| `theme/multica/` | you, in Multica | the **Northworld** theme for Multica (a Multica theme package; `just multica-theme` zips it to import) |

To run a bootstrap step by hand, set the variables its service sets in `compose.yaml`. The paths and addresses a script uses are at its top, each with a variable that changes it (`NW_SECRETS_DIR` for `setup.sh`, `NW_RUN_DIR` for `forgejo-init.sh` and `agents-init.py`, the `NW_*_FILE` variables for `multica-init.py`, and the service addresses), so you can point it at a scratch directory or at stand-ins. `agents-init.py` shows an example in its header.

## Look and feel

Northworld's look is called **Cradle**: a diagnostic instrument in a corporate research facility. Every service wears it in two zones:

- **Chrome** is the shell around a service: the top bar, the page ground and the footer, and most of the home page. It is black glass with luminous ice-white hairlines, a measuring scale under the top bar, and wide-tracked capitals. It frames a service but never holds its data.
- **Detail** is the working surface inside: tables, panels, forms and code. It is graphite plates on a faint 16px grid, with monospace data and teal as the ink for whatever is live, selected or actionable.

Corners are square and lines are 1px. Light is a hairline, never a glow. Colour marks state and is never decoration: green, amber and red, desaturated. Motion is short and stops; only live indicators repeat, and all of it turns off under *reduce motion*.

The whole design is one file of design tokens, `theme/northworld-tokens.css`, in three layers:

| Layer | Examples | Use |
|---|---|---|
| primitives | `--nw-gray-900`…`100`, `--nw-teal-*`, `--nw-ice-*` | raw values; rarely used directly |
| roles | `--nw-surface`, `--nw-line`, `--nw-fg-2`, `--nw-accent`, `--nw-ok`, `--nw-chrome-ink`, `--nw-font-mono`, `--nw-label-*`, `--nw-dur` | what a service's theme maps its own variables onto |
| patterns | `--nw-grid`, `--nw-scale`, `--nw-lit-edge`, `--nw-sky` | backgrounds built from the roles |

Each service has an adapter that maps its own variables onto the roles:

- **Home page** (`home/index.html`): reads the tokens directly.
- **Forgejo** (`theme/forgejo-theme.css`): Forgejo's own dark theme with its `--steel-*`, `--color-*` and `--fonts-*` variables mapped onto the tokens. Code, diffs and every widget keep working, and it uses no template overrides, so a Forgejo upgrade can at worst change a detail of the look.
- **The Rookery**: its `agenthost/ui/style.css` starts with a verbatim copy of the tokens file (it runs on its own, so it can't link this one). Replace that copy when the tokens change.
- **MLflow** (`theme/mlflow-theme.css`): MLflow has no themes, so the `mlflow` image adds `theme/mlflow-head.html` to the end of its page's `<head>`. That turns on MLflow's own dark mode and links the theme, which the front door serves from `/northworld/` on MLflow's name. The theme is a light touch on top of dark mode: Plex type, the side bar and the ground as black glass, the page on the grid, square controls, teal primary buttons, links and selection, and the runs table on the tokens. It uses only names MLflow gives (elements, its `du-bois-dark-*` and `ag-*` classes, ARIA roles), never its generated `css-*` classes, so an MLflow upgrade can at worst lose a detail of the look. Cradle is dark-only, so MLflow's light/dark switch lasts until the page reloads.
- **Multica** (`theme/multica/`): a [Multica theme](https://github.com/multica-ai/multica/blob/main/docs/theming.md) on Multica's public variables and anchors: the rail, the navigation panel and the bottom bar are the chrome, the page is detail on the grid, and labels are outlined in muted colours. A theme may load nothing from outside its folder, so it carries a copy of the tokens it uses (`./test.sh` checks the values still match) and links to the fonts. Multica keeps themes per browser, not per server, so install it once: `just multica-theme`, then in Multica **Settings → Appearance → Import theme**, pick `northworld-multica-theme.zip` and then **Northworld**. To update it, do the same again; the same theme id replaces the old one. Light and dark mode both get the Cradle palette.

Both services lead back home: their top bars start **Northworld / Forgejo** and **Northworld / AgentHost**, and *Northworld* opens the home page. Forgejo's link is `theme/forgejo-extra-links.tmpl`, installed as Forgejo's `extra_links` template (an extension point, so Forgejo's own templates stay as shipped). It drops `git.` from Forgejo's address to find the home page. The Rookery is given the address in `AGENTHOST_HOME_URL`.

The fonts are served from next to the tokens (and packed into the Multica theme), so the look loads nothing from outside the closed network. Forgejo's default theme is **northworld**, and its other themes stay in **Settings → Appearance**. An account keeps the theme it picked: to switch, choose **northworld** there. Browsers cache a theme for a few hours, so after a change a hard refresh shows it at once.

## Updating

```sh
git pull && just update    # or ./install.sh, which checks the ports first
```

## Testing

`./test.sh` checks this repository without a Docker daemon:

- the compose file parses, with no settings and with `.env.example`;
- there are exactly two published ports, both on `127.0.0.1`: the front door's web port, and Forgejo's SSH port, which clone URLs carry (with the defaults and with custom ports). The front door is stock Caddy and speaks only HTTP;
- agents share their network with only their door and wuji;
- the Docker socket and the names are where this README says;
- adding an agent is the Rookery's alone: it has the team setting, the Multica workspace and the team token. `agents-init` holds the Rookery's token, and Multica's only for the starter task;
- every config `compose.yaml` mounts is the file in this repository that the table above names;
- the home page's heartbeat is wired: the page reads `/heartbeat`, and the front door proxies it to the Rookery. The front door gives the page every value it shows, and, with `caddy`, serves it with the domain, port, organisation and logins filled in;
- signing you in is wired: Forgejo trusts the header, the browser's Multica token is only multica-init's and the front door's, and the agents' door strips the header. With a `caddy` that has caddy-l4, both doors also run in front of stand-ins: only a request with your cookie is signed in, the cookie is given only for the key or your password (never with a `401`), and the agents' door never signs anyone in. The agents' door also passes SSH to a stand-in for Forgejo on both its SSH ports, and the front door's web port doesn't;
- the bootstrap scripts and `install.sh` lint and run, and `agents-init.py` runs on its own (it refuses a bad agent name before calling anything);
- the wizard runs end to end against a stand-in for Docker. It finds both default ports taken and offers others, refuses the web port as the SSH port, writes `.env` and the hosts entries from the answers it's given, hands `multica-init` its sign-in code while `up` waits, and sees git over SSH answer. A second run with `--yes` changes nothing, and a missing model key is refused.

It needs the `docker` CLI with Compose. It uses `shellcheck`, `just` and a `caddy` built with caddy-l4 when they're installed.

When a Docker daemon answers, it also starts Forgejo from `compose.yaml` as shipped, theme files and all, in a throwaway Compose project with new volumes, and checks that it becomes healthy and serves the northworld theme. It does this twice: on a new volume, and on one where an earlier start left Forgejo's `custom` directory owned by root (Docker creates it for the theme files; `forgejo-volume` hands it back to Forgejo before Forgejo starts). It pulls Forgejo's image, takes a minute or two, and removes what it created. `NW_TEST_DOCKER=0 ./test.sh` skips it.

## License

[GNU AGPL-3.0](LICENSE).
