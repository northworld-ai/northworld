# Northworld. `just` lists the recipes; each one is a plain docker compose
# command, so you can also run them by hand.

set dotenv-load := false

# List the recipes
default:
    @just --list

# Create .env from .env.example, then start (first run: install)
install: env hosts up
    @echo
    @echo "Northworld is starting. First start builds images: allow 5-10 minutes."
    @echo "Then: just show"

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

# Addresses and your login
show:
    @docker compose run --rm --no-deps setup show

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
