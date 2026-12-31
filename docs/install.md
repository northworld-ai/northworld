# Installing Northworld

The short version is in the [README](../README.md): clone, then `./install.sh`. This page is the long version.

## What you need

- **Docker.** On a Mac or Windows laptop, [Docker Desktop](https://www.docker.com/products/docker-desktop/). On Linux, Docker Engine 26 or later with Compose v2.30 or later. Apple Silicon is fine.
  - Give Docker about 4 CPUs, 8 GB of memory and 15 GB of disk.
- **On Windows, WSL.** Run the wizard (and `just`) from a WSL terminal, with Docker Desktop's WSL integration turned on.
- **[just](https://just.systems)** (optional; `brew install just`). Every recipe is either the wizard or a plain `docker compose` command, listed in [Day to day](using.md#day-to-day), so you can skip it.
- **A model key.** A Claude subscription login (`claude setup-token`), an Ollama Cloud key or an OpenAI API key: any or all. [Where model credentials live](credentials.md) says who holds each, and what a leak costs.
- **Internet access.** The first start downloads images and builds the Rookery and wuji from their public repositories, [northworld-ai/rookery](https://github.com/northworld-ai/rookery) and [northworld-ai/wuji](https://github.com/northworld-ai/wuji). After that, agents use it for model calls and package installs.

## The wizard

```sh
git clone https://github.com/northworld-ai/northworld.git && cd northworld
./install.sh
```

`install.sh` is a wizard. It walks you through six steps and tells you how to fix anything it finds:

1. **Checks this machine.** Docker and Compose are installed, running and new enough. Docker has enough CPUs, memory and disk. Both ports are free: the web port and git's SSH port. The sources the Rookery and wuji build from can be reached. With rootless Docker, it also checks that the ports can be opened, and offers the one-time fix.
2. **Asks for your settings.** It asks for your username, email and password (or generates one), and a model key. Then the starting agents, each with its harness and model (default `richard=claude:claude-sonnet-5-5`, or, without a Claude login, the harness of the next key you gave: `richard=opencode:wuji/glm-5.3` or `richard=codex:gpt-5.5`), Multica's issue prefix (default `NW`), the git URLs of repositories for the agents to work on (if any), the domain, the web port and the git SSH port. Enter keeps the value shown. It shows a summary, then writes `.env` (mode 0600) and keeps its comments.
3. **Points the names at this machine.** It adds the five names to `/etc/hosts` (with sudo, once), unless they already resolve. On WSL it also tells you what to add to the Windows hosts file. With a real domain, it shows the wildcard DNS record that does this instead.
4. **Starts Northworld** with `docker compose up -d`. The first start takes about 5–10 minutes. During that time it:
   - generates every internal secret, and gives each service only its own;
   - creates **your** Forgejo account (an admin), and the organisation `northworld` with an `agents` team that can write to every repository in it;
   - copies each repository you listed into that organisation (see [From elsewhere](using.md#use-it));
   - signs in to Multica as you and creates the **Northworld** workspace, which you own, with issues numbered `NW-1`, `NW-2`, … and your repositories in its repository list. Multica sends no email: it prints each one-time sign-in code to its logs. The wizard reads the code `multica-init` asked for and hands it over, so this happens without you;
   - creates the model routes in MLflow.

   If a service fails, the wizard shows which one, and the end of its log. It also lists each repository it copied, and any it couldn't.
5. **Checks the front door** answers, by address and by name, and that git over SSH answers on its port.
6. **Waits for the starting agents.** The Rookery builds the agent image, then adds each agent in `NORTHWORLD_AGENTS` (see [Add an agent](using.md#add-an-agent)): its container, its Forgejo user in the `agents` team, its own Multica runtime account, and a Multica agent of the same name. It shows each step as it finishes. Ctrl-C stops the waiting, not Northworld.

At the end it prints every address and your login, with what to do next. It also offers to open `http://northworld.internal`, signed in (see [Sign in once](using.md#sign-in-once)).

**Running it again is safe.** It starts from your current `.env`, and setup leaves alone anything that already exists. Run it again to change a setting, or to carry on after fixing a problem. A few settings can't be changed after the first start (see [Day to day](using.md#day-to-day)), and it warns before changing those.

| | |
|---|---|
| `./install.sh` (`just install`) | the wizard |
| `./install.sh --yes` | the same, with no questions: `.env` as it is (for scripts) |
| `./install.sh check` (`just check`) | only check this machine |
| `./install.sh hosts` (`just hosts`) | only add the names to `/etc/hosts` |

## By hand

Without the wizard:

```sh
cp .env.example .env && chmod 600 .env   # then edit it: you, a model key, NORTHWORLD_AGENTS
docker compose run --rm --no-deps setup hosts | sudo tee -a /etc/hosts   # or a wildcard DNS record → 127.0.0.1
docker compose up -d   # a first start waits here for multica-init's sign-in code. In a second terminal:
docker compose logs -t multica-api | grep "Verification code"     # the newest code and its time
docker compose run --rm --no-deps setup signin-code <that code>
docker compose run --rm --no-deps setup show
```

## Ports

Northworld uses two ports, both bound to `127.0.0.1`:

- **The web port, 80.** Every page, routed by name. If port 80 is taken, set `NORTHWORLD_PORT` (e.g. `8080`); every web address then carries that port. Rootless Docker on Linux can't open port 80 until you allow it once: `echo net.ipv4.ip_unprivileged_port_start=80 | sudo tee /etc/sysctl.d/90-northworld.conf && sudo sysctl --system`.
- **The git SSH port, 2222.** Forgejo's own SSH server; the front door isn't in between. If 2222 is taken, set `NORTHWORLD_SSH_PORT` (e.g. `2223`). Forgejo's SSH URLs carry it, and inside Docker the agents' door answers on the same port, so the URL works as shown for you and for the agents.
