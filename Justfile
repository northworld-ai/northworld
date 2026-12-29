# Northworld. `just` lists the recipes; each one is a plain docker compose
# command, so you can also run them by hand.

set dotenv-load := false

# List the recipes
default:
    @just --list

# Create .env from .env.example, then start (first run: install)
install: env hosts up bootstrap
    @echo
    @echo "Northworld is finishing first-run setup (multica-init, then the agents)."
    @echo "Progress: just ps. Addresses, logins and sign-in codes: just show"

# Create .env from .env.example, unless it already exists
env:
    #!/bin/sh
    if [ -f .env ]; then echo ".env already exists; leaving it alone"; exit 0; fi
    cp .env.example .env
    echo "Created .env. Set your name, email, password and a model key in it, then run: just install"
    exit 1

# Point Northworld's names at this machine in /etc/hosts (asks for sudo once)
hosts:
    #!/bin/sh
    set -eu
    lines=$(docker compose run --rm --no-deps setup hosts)
    missing=$(printf '%s\n' "$lines" | while read -r ip name; do
      [ "$ip" = "#" ] && continue
      grep -Eq "^[^#]*[[:space:]]$name([[:space:]]|\$)" /etc/hosts || echo "$ip $name"
    done)
    if [ -z "$missing" ]; then echo "/etc/hosts already has Northworld's names"; exit 0; fi
    echo "Adding to /etc/hosts:"; echo "$missing"
    printf '\n# Northworld\n%s\n' "$missing" | sudo tee -a /etc/hosts >/dev/null

# Start Northworld, or apply changes to .env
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

# Addresses, your login, and the newest Multica sign-in code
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

# Stop the services (agents keep running; stop them in the Rookery)
down:
    docker compose down

# Delete everything: every repository, issue, agent home and secret
[confirm("This deletes all Northworld data, and every Rookery agent (agenthost-*) on this Docker. Continue?")]
destroy:
    #!/bin/sh
    docker ps -aq --filter label=agenthost.managed=true | xargs -r docker rm -f
    docker volume ls -q --filter label=agenthost.managed=true | xargs -r docker volume rm
    docker compose down -v --remove-orphans
