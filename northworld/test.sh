#!/usr/bin/env bash
# Static checks for compose.yaml that need no Docker daemon: the file parses,
# and the scripts embedded in it lint and run. Needs the docker CLI with the
# compose plugin and python3; uses shellcheck and caddy when they are on PATH.
#   ./test.sh
set -euo pipefail
cd "$(dirname "$0")"
tmp=$(mktemp -d)
trap 'rm -rf "$tmp"' EXIT

env_file=$tmp/test.env
printf 'NORTHWORLD_HOST=192.0.2.10\n' > "$env_file"
docker compose --env-file "$env_file" config -q
docker compose --env-file "$env_file" config --format json > "$tmp/config.json"
if docker compose --env-file /dev/null config -q 2> "$tmp/err"; then
  echo "FAIL: compose.yaml must refuse to start without NORTHWORLD_HOST"; exit 1
fi
grep -q NORTHWORLD_HOST "$tmp/err"
echo "ok: compose.yaml parses, and requires NORTHWORLD_HOST"

# `config` re-escapes $ as $$; undo that to get each file as the container sees it.
python3 - "$tmp" <<'EOF'
import json, os, sys
d = sys.argv[1]
c = json.load(open(os.path.join(d, "config.json")))
for name, cfg in c["configs"].items():
    with open(os.path.join(d, name), "w") as f:
        f.write(cfg["content"].replace("$$", "$"))
svc = c["services"]
assert "agents" not in svc["rookery"]["networks"], "the Rookery must not join the agents' network"
assert set(svc["wuji"]["networks"]) == {"agents", "control", "models"}
assert set(svc["mlflow"]["networks"]) == {"models"}, "only wuji and the front door may reach MLflow"
assert svc["rookery"]["ports"][0]["host_ip"] == "127.0.0.1", "the Rookery is published on loopback only"
docker_sock = [v for s in svc.values() for v in s.get("volumes", []) if v.get("target") == "/var/run/docker.sock"]
assert len(docker_sock) == 1, "only the Rookery gets the Docker socket"
assert "192.0.2.10:3000" in open(os.path.join(d, "index.html")).read()
print("ok: networks, ports and the Docker socket are where the design says")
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
  NW_SECRETS_DIR=$tmp/secrets NW_ADMIN_USER=northworld sh "$tmp/setup.sh" init >/dev/null
  NW_SECRETS_DIR=$tmp/secrets NW_ADMIN_USER=northworld sh "$tmp/setup.sh" init >/dev/null
  for f in caddy/caddy.env forgejo/secret_key forgejo/admin.env postgres/password multica/multica.env \
           mlflow/mlflow.env wuji/wuji.env rookery/rookery.env; do
    [ -s "$tmp/secrets/$f" ] || { echo "FAIL: setup did not write $f"; exit 1; }
  done
  (set -a; . "$tmp/secrets/caddy/caddy.env"; caddy validate --config "$tmp/Caddyfile" --adapter caddyfile >/dev/null 2>&1) \
    || { echo "FAIL: Caddyfile"; exit 1; }
  echo "ok: setup writes every service's secrets, and the Caddyfile is valid"
else
  echo "skip: caddy not on PATH (setup.sh and Caddyfile not exercised)"
fi
