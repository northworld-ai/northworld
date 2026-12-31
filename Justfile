# Northworld. `just` lists the recipes. `install`, `check` and `hosts` run the
# wizard (install.sh), `backup` and `recover` run backup.sh; the rest are plain
# docker (mostly docker compose) commands, so you can also run them by hand.

set dotenv-load := false

# List the recipes
default:
    @just --list

# The install wizard; re-run it to change a setting (`just install --yes` asks nothing)
install *args:
    ./install.sh {{args}}

# Check this machine for what Northworld needs (Docker, memory, the ports)
check:
    ./install.sh check

# Create .env from .env.example to edit by hand, unless it already exists
env:
    #!/bin/sh
    if [ -f .env ]; then echo ".env already exists; leaving it alone"; exit 0; fi
    cp .env.example .env && chmod 600 .env
    echo "Created .env. Set your name, email, password and a model key in it, then run: just install --yes"

# Point Northworld's names at this machine in /etc/hosts (asks for sudo once)
hosts:
    ./install.sh hosts

# Start Northworld, with every agent that was running, or apply changes to .env
up:
    docker compose up -d

# Multica first-run setup: give multica-init the newest sign-in code. With no
# email, Multica prints each one-time code to its logs; this reads the newest
# and hands it over. Run it again whenever multica-init asks for a fresh one.
bootstrap:
    #!/bin/sh
    set -eu
    echo "Waiting for multica-init to ask for a sign-in code (first start: a few minutes)..."
    line=''
    waited=0
    while [ -z "$line" ]; do
        line=$(docker compose logs -t multica-api 2>/dev/null | grep -a "Verification code for" | tail -n 1 || true)
        [ -n "$line" ] && break
        if [ "$waited" -ge 900 ]; then
            echo "bootstrap: no sign-in code in multica-api's logs after 15 minutes." >&2
            echo "Check: docker compose logs multica-init multica-api" >&2
            exit 1
        fi
        sleep 5
        waited=$((waited + 5))
    done
    echo "$line"
    code=$(printf '%s\n' "$line" | sed -nE 's/.*Verification code for [^:]*: ([0-9]{6}).*/\1/p')
    [ -n "$code" ] || { echo "bootstrap: could not read the code from the line above" >&2; exit 1; }
    echo "Delivering it to multica-init..."
    docker compose run --rm --no-deps setup signin-code "$code"
    echo "multica-init has the code and finishes Multica setup on its own."
    echo "Progress: just ps, or just logs multica-init"

# Addresses, your login and sign-in link, and the newest Multica sign-in code
show:
    #!/bin/sh
    set -eu
    docker compose run --rm --no-deps setup show
    echo
    line=$(docker compose logs -t multica-api 2>/dev/null | grep -a "Verification code for" | tail -n 1 || true)
    if [ -n "$line" ]; then
        echo "Multica sign-in, newest code (each lasts 10 minutes; ask for a fresh one"
        echo "on the login page if this one is old):"
        echo "$line"
    else
        echo "No Multica sign-in code yet: ask for one on the login page (or run just"
        echo "bootstrap), then run just show again."
    fi

# The Multica theme (theme/multica) as northworld-multica-theme.zip, to import in
# Multica under Settings → Appearance → Import theme (once per browser)
multica-theme:
    docker run --rm --user "$(id -u):$(id -g)" -v "$PWD/theme:/theme:ro" -v "$PWD:/out" -w /theme/multica \
        python:3.12-slim python -I -m zipfile -c /out/northworld-multica-theme.zip manifest.json theme.css fonts
    @echo "Wrote northworld-multica-theme.zip. In Multica: Settings → Appearance → Import theme, then pick Northworld."

# What's running
ps:
    docker compose ps -a

# Follow a service's logs, e.g. `just logs rookery` (agents: docker logs agenthost-<name>)
logs service="":
    docker compose logs -f {{service}}

# Pull and rebuild everything at its latest version, then restart
update:
    docker compose pull --ignore-buildable
    docker compose build --pull
    docker compose up -d

# Stop Northworld: the Rookery, then every agent, then the other services.
# Nothing is deleted. `just up` starts the agents that were running; one you
# stopped in the Rookery stays stopped until you start it there.
stop:
    #!/bin/sh
    set -eu
    # First the Rookery, so nothing starts an agent again meanwhile.
    docker compose stop rookery
    # Northworld's agents: the Rookery's containers on Northworld's agents'
    # network (another Rookery on this Docker has its own). Stopped with
    # `docker stop`, they stay stopped across a reboot, too.
    agents() { docker ps --filter label=agenthost.managed=true --filter network=northworld-agents --format '{{{{.Names}}'; }
    running=$(agents)
    if [ -n "$running" ]; then
        echo "Stopping the agents:" $running
        docker stop $running > /dev/null  # one name per word
    fi
    docker compose stop
    running=$(agents)
    if [ -n "$running" ]; then
        echo "These agents still run; stop them with docker stop:" $running >&2
        exit 1
    fi
    echo "Northworld is stopped; no agent runs. Start it again with: just up"

# The same as stop
down: stop

# FILE, or northworld-backup-<time>.tar.gz here. Northworld stops while it copies.
# Back up everything to one .tar.gz: .env and every volume, agent homes too
[no-cd]
backup file="":
    "{{justfile_directory()}}/backup.sh" backup {{quote(file)}}

# Replace all Northworld data here with a backup's (asks first; --yes doesn't)
[no-cd]
recover file *args:
    "{{justfile_directory()}}/backup.sh" recover {{quote(file)}} {{args}}

# Delete everything: every repository, issue, agent home and secret
[confirm("This deletes all Northworld data, and every Rookery agent (agenthost-*) on this Docker. Continue?")]
destroy:
    #!/bin/sh
    docker ps -aq --filter label=agenthost.managed=true | xargs -r docker rm -f
    docker volume ls -q --filter label=agenthost.managed=true | xargs -r docker volume rm
    docker compose down -v --remove-orphans

# Copy the Dreamer kit's shared files into each Dreamer that uses them (--check: only compare)
dreamers-sync *args:
    python3 dreamer-kit/sync.py {{args}}

# Run the Dreamers' tests: the kit's and each Dreamer's (needs python3 and PyYAML; no Docker)
dreamers-test:
    #!/bin/sh
    set -eu
    python3 -m unittest discover -s dreamer-kit
    for d in dreamers/*/; do
        ls "$d"test_*.py >/dev/null 2>&1 && python3 -m unittest discover -s "$d"
    done
    true
