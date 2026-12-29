#!/usr/bin/env bash
# Static checks for this folder that need no Docker daemon: compose.yaml
# parses, the design's network and port rules hold, and the scripts embedded
# in it lint and run. Needs the docker CLI with the compose plugin and python3;
# uses shellcheck, just, and a caddy built with caddy-l4 when they are on PATH.
#   ./test.sh
set -euo pipefail
cd "$(dirname "$0")"
tmp=$(mktemp -d)
trap 'rm -rf "$tmp"' EXIT

# The parse checks run with an empty env file, so .env-style variables leaking
# in from the operator's shell (e.g. an exported CLAUDE_CODE_OAUTH_TOKEN) must
# not reach compose's interpolation.
unset NORTHWORLD_USER NORTHWORLD_EMAIL NORTHWORLD_PASSWORD NORTHWORLD_DOMAIN \
      NORTHWORLD_PORT NORTHWORLD_BIND NORTHWORLD_ORG NORTHWORLD_AGENTS \
      CLAUDE_CODE_OAUTH_TOKEN OLLAMA_API_KEY DOCKER_SOCKET \
      MULTICA_VERSION MLFLOW_VERSION ROOKERY_SOURCE WUJI_SOURCE || true

: > "$tmp/empty.env"
printf 'NORTHWORLD_PORT=8080\nNORTHWORLD_DOMAIN=nw.example.com\n' > "$tmp/custom.env"
docker compose --env-file "$tmp/empty.env" config -q
docker compose --env-file .env.example config -q
docker compose --env-file "$tmp/empty.env" config --format json > "$tmp/config.json"
docker compose --env-file "$tmp/custom.env" config --format json > "$tmp/config-custom.json"
echo "ok: compose.yaml parses with no settings, and with .env.example"

# `config` re-escapes $ as $$; undo that to get each file as the container sees it.
python3 - "$tmp" <<'EOF'
import json, os, re, sys
d = sys.argv[1]
c = json.load(open(os.path.join(d, "config.json")))
for name, cfg in c["configs"].items():
    with open(os.path.join(d, name), "w") as f:
        f.write(cfg["content"].replace("$$", "$"))
svc = c["services"]
nets = {n: set(s.get("networks") or {}) for n, s in svc.items()}

published = {n: [(p.get("host_ip"), p["published"]) for p in s.get("ports", [])] for n, s in svc.items() if s.get("ports")}
assert published == {"front-door": [("127.0.0.1", "80")]}, published
on_agents = sorted(n for n, ns in nets.items() if "agents" in ns)
assert on_agents == ["agent-door", "wuji"], on_agents
assert svc["agent-door"]["networks"]["agents"]["aliases"] == ["multica.northworld.internal", "git.northworld.internal"]
assert "agents" not in nets["rookery"] and "agents" not in nets["front-door"]
assert sorted(n for n, ns in nets.items() if "rookery" in ns) == ["agents-init", "front-door", "rookery"]
assert sorted(n for n, ns in nets.items() if "models" in ns) == ["front-door", "mlflow", "wuji"], "MLflow: wuji and your door only"
sock = [n for n, s in svc.items() for v in s.get("volumes", []) if v.get("target") == "/var/run/docker.sock"]
assert sock == ["rookery"], "only the Rookery gets the Docker socket"
env = svc["rookery"]["environment"]
assert env["MULTICA_SERVER_URL"] == "http://multica.northworld.internal", env
assert env["FORGEJO_URL"] == "http://git.northworld.internal", env
assert env["AGENTHOST_HEARTBEAT_STACK"] == "northworld", env
assert "NW_HAS_CLAUDE_LOGIN" not in svc["agents-init"]["environment"] or not svc["agents-init"]["environment"]["NW_HAS_CLAUDE_LOGIN"]
home = open(os.path.join(d, "index.html")).read()
assert "http://git.northworld.internal/" in home
assert 'fetch("/heartbeat"' in home and "hb-services" in home and "hb-agents" in home
caddy = open(os.path.join(d, "Caddyfile")).read()
assert re.search(r"handle\s+/heartbeat\s*\{[^}]*reverse_proxy rookery:8000", caddy), "the front door must proxy /heartbeat to the Rookery"
assert caddy.index("handle /heartbeat") < caddy.rindex("handle {"), "the heartbeat handle comes first"
print("ok: the home page reads /heartbeat, which the front door proxies to the Rookery")

# No email: Multica gets no SMTP settings, there is no mailpit service or
# volume, and the sign-in code is delivered through the secrets volume.
api_env = svc["multica-api"]["environment"]
assert not [k for k in api_env if k.startswith("SMTP_")], api_env
assert api_env["APP_ENV"] == "production", api_env
assert "mailpit" not in svc, sorted(svc)
assert "mailpit-data" not in c["volumes"], sorted(c["volumes"])
init = open(os.path.join(d, "multica-init.py")).read()
assert "mailpit" not in init and "MAILPIT_URL" not in init
assert "signin-code" in init
assert "inbox." not in open(os.path.join(d, "Caddyfile")).read()

cc = json.load(open(os.path.join(d, "config-custom.json")))["services"]
p = cc["front-door"]["ports"][0]
assert (p["published"], p["target"]) == ("8080", 8080), p
assert cc["rookery"]["environment"]["MULTICA_SERVER_URL"] == "http://multica.nw.example.com:8080"
assert cc["forgejo"]["environment"]["FORGEJO__server__ROOT_URL"] == "http://git.nw.example.com:8080/"
assert cc["forgejo"]["environment"]["FORGEJO__server__SSH_PORT"] == "8080"
print("ok: one port on 127.0.0.1; agents see only their door and wuji; the socket, names and MLflow are where the design says")
EOF

python3 -m py_compile "$tmp/multica-init.py" "$tmp/agents-init.py"
if command -v shellcheck >/dev/null; then
  shellcheck -s sh "$tmp/setup.sh"
  shellcheck -s bash "$tmp/forgejo-init.sh"
else
  sh -n "$tmp/setup.sh"; bash -n "$tmp/forgejo-init.sh"
fi
command -v just >/dev/null && just --list >/dev/null
echo "ok: embedded scripts (and the Justfile) lint"

if command -v caddy >/dev/null; then
  mkdir "$tmp/secrets"
  export NW_SECRETS_DIR=$tmp/secrets NW_USER=owner NW_EMAIL=owner@northworld.internal NW_ORG=northworld \
         NW_DOMAIN=northworld.internal NW_PORT_SUFFIX=
  sh "$tmp/setup.sh" init >/dev/null
  NW_PASSWORD=correct-horse sh "$tmp/setup.sh" init >/dev/null
  grep -q "NW_ADMIN_PASSWORD='correct-horse'" "$tmp/secrets/forgejo/admin.env"
  grep -q "NW_PASSWORD_FROM_ENV='yes'" "$tmp/secrets/forgejo/admin.env"
  if NW_PASSWORD=short sh "$tmp/setup.sh" init 2>/dev/null; then echo "FAIL: short password accepted"; exit 1; fi
  if NW_ORG=owner sh "$tmp/setup.sh" init 2>/dev/null; then echo "FAIL: user and org may not share a name"; exit 1; fi
  for f in caddy/caddy.env forgejo/secret_key forgejo/admin.env postgres/password multica/multica.env \
           mlflow/mlflow.env wuji/wuji.env rookery/rookery.env agents-init/rookery.env; do
    [ -s "$tmp/secrets/$f" ] || { echo "FAIL: setup did not write $f"; exit 1; }
  done
  ! grep -q WUJI "$tmp/secrets/agents-init/rookery.env"
  [ "$(sh "$tmp/setup.sh" hosts | grep -c '^127.0.0.1 ')" = 5 ]
  sh "$tmp/setup.sh" signin-code 654321 >/dev/null
  [ "$(cat "$tmp/secrets/multica-token/signin-code")" = 654321 ]
  if sh "$tmp/setup.sh" signin-code 65432 2>/dev/null; then echo "FAIL: a short sign-in code was accepted"; exit 1; fi
  echo "ok: setup writes each service's secrets, takes the password from .env, delivers sign-in codes, and lists the names"
  if caddy list-modules 2>/dev/null | grep -q '^layer4$'; then
    for f in Caddyfile agent-door.Caddyfile; do
      (set -a; . "$tmp/secrets/caddy/caddy.env"; NW_PORT=80 \
        caddy validate --config "$tmp/$f" --adapter caddyfile >/dev/null 2>&1) || { echo "FAIL: $f"; exit 1; }
    done
    echo "ok: both Caddyfiles are valid"
  else
    echo "skip: caddy on PATH lacks caddy-l4; Caddyfiles not validated"
  fi
else
  echo "skip: caddy not on PATH (setup.sh and the Caddyfiles not exercised)"
fi
