#!/usr/bin/env bash
# Static checks for compose.yaml that need no Docker daemon: the file parses,
# the design's network and port rules hold, and the scripts embedded in it
# lint and run. Needs the docker CLI with the compose plugin and python3; uses
# shellcheck when it is on PATH, and a caddy built with caddy-l4 when one is.
#   ./test.sh
set -euo pipefail
cd "$(dirname "$0")"
tmp=$(mktemp -d)
trap 'rm -rf "$tmp"' EXIT

: > "$tmp/empty.env"
printf 'NORTHWORLD_PORT=8080\nNORTHWORLD_NAME=lab\n' > "$tmp/port.env"
docker compose --env-file "$tmp/empty.env" config -q
docker compose --env-file "$tmp/empty.env" config --format json > "$tmp/config.json"
docker compose --env-file "$tmp/port.env" config --format json > "$tmp/config-8080.json"
echo "ok: compose.yaml parses with no settings at all"

# `config` re-escapes $ as $$; undo that to get each file as the container sees it.
python3 - "$tmp" <<'EOF'
import json, os, sys
d = sys.argv[1]
c = json.load(open(os.path.join(d, "config.json")))
for name, cfg in c["configs"].items():
    with open(os.path.join(d, name), "w") as f:
        f.write(cfg["content"].replace("$$", "$"))
svc = c["services"]
published = {n: [(p.get("host_ip"), p["published"]) for p in s.get("ports", [])] for n, s in svc.items() if s.get("ports")}
assert published == {"caddy": [("0.0.0.0", "80")], "rookery": [("127.0.0.1", "8000")]}, published
assert "agents" not in svc["rookery"]["networks"], "the Rookery must not join the agents' network"
assert set(svc["wuji"]["networks"]) == {"agents", "control", "models"}
assert set(svc["mlflow"]["networks"]) == {"models"}, "only wuji and the front door may reach MLflow"
on_agents = sorted(n for n, s in svc.items() if "agents" in (s.get("networks") or {}))
assert on_agents == ["caddy", "wuji"], on_agents
assert "northworld-multica.local" in svc["caddy"]["networks"]["agents"]["aliases"]
docker_sock = [v for s in svc.values() for v in s.get("volumes", []) if v.get("target") == "/var/run/docker.sock"]
assert len(docker_sock) == 1, "only the Rookery gets the Docker socket"
env = svc["rookery"]["environment"]
assert env["MULTICA_SERVER_URL"] == "http://northworld-multica.local", env
assert env["FORGEJO_URL"] == "http://northworld-git.local", env
assert "http://northworld-multica.local/" in open(os.path.join(d, "index.html")).read()

c8 = json.load(open(os.path.join(d, "config-8080.json")))["services"]
assert c8["caddy"]["ports"][0]["published"] == "8080" and c8["caddy"]["ports"][0]["target"] == 8080
assert c8["rookery"]["environment"]["MULTICA_SERVER_URL"] == "http://lab-multica.local:8080"
assert c8["forgejo"]["environment"]["FORGEJO__server__ROOT_URL"] == "http://lab-git.local:8080/"
print("ok: one public port, names, networks and the Docker socket are where the design says")
EOF

python3 -m py_compile "$tmp/multica-init.py"
if command -v shellcheck >/dev/null; then
  shellcheck -s sh "$tmp/setup.sh"
  shellcheck -s bash "$tmp/forgejo-init.sh"
else
  sh -n "$tmp/setup.sh"; bash -n "$tmp/forgejo-init.sh"
fi
echo "ok: embedded scripts lint"

if command -v caddy >/dev/null; then
  mkdir "$tmp/secrets"
  export NW_SECRETS_DIR=$tmp/secrets NW_ADMIN_USER=northworld
  sh "$tmp/setup.sh" init >/dev/null
  sh "$tmp/setup.sh" init >/dev/null
  for f in caddy/caddy.env forgejo/secret_key forgejo/admin.env postgres/password multica/multica.env \
           mlflow/mlflow.env wuji/wuji.env rookery/rookery.env; do
    [ -s "$tmp/secrets/$f" ] || { echo "FAIL: setup did not write $f"; exit 1; }
  done
  [ "$(NW_HOME_HOST=a NW_MULTICA_HOST=b NW_FORGEJO_HOST=c NW_MLFLOW_HOST=d NW_INBOX_HOST=e sh "$tmp/setup.sh" hosts 192.0.2.1 | wc -l)" = 5 ]
  echo "ok: setup writes every service's secrets, and lists the names"
  if caddy list-modules 2>/dev/null | grep -q '^layer4$'; then
    (set -a; . "$tmp/secrets/caddy/caddy.env"; NW_PORT=80 NW_MULTICA_HOST=m.local NW_FORGEJO_HOST=g.local \
      NW_MLFLOW_HOST=f.local NW_INBOX_HOST=i.local caddy validate --config "$tmp/Caddyfile" --adapter caddyfile >/dev/null 2>&1) \
      || { echo "FAIL: Caddyfile"; exit 1; }
    echo "ok: the Caddyfile is valid"
  else
    echo "skip: caddy on PATH lacks caddy-l4; Caddyfile not validated"
  fi
else
  echo "skip: caddy not on PATH (setup.sh and Caddyfile not exercised)"
fi
