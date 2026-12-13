#!/usr/bin/env bash
# Runs on every container start, as `node`. Each step is idempotent; state
# (SSH key, multica login, run workspaces) lives in the /home/node volume.
#
# Inputs (set by AgentHost, see run() in app.py):
#   AGENTHOST_NAME                       this agent's name
#   FORGEJO_URL FORGEJO_USER FORGEJO_TOKEN FORGEJO_SSH_PORT GIT_EMAIL
#                                        this agent's own Forgejo account (optional)
#   MULTICA_SERVER_URL MULTICA_TOKEN     where to register the daemon (optional)
set -euo pipefail
log() { echo "[agenthost] $*"; }
name=${AGENTHOST_NAME:?}

# 1. SSH key (generated once, kept in the home volume).
mkdir -p ~/.ssh && chmod 700 ~/.ssh
[ -f ~/.ssh/id_ed25519 ] || ssh-keygen -q -t ed25519 -N '' -C "agenthost-$name" -f ~/.ssh/id_ed25519

# 2. Forgejo: register the key on this agent's account, route git over SSH.
if [ -n "${FORGEJO_TOKEN:-}" ]; then
  host=${FORGEJO_URL#*://}; host=${host%%/*}; host=${host%%:*}; port=${FORGEJO_SSH_PORT:-22}
  api() { curl -fsS -H "Authorization: token $FORGEJO_TOKEN" -H 'Content-Type: application/json' "$@"; }
  pub=$(cut -d' ' -f1,2 ~/.ssh/id_ed25519.pub)
  if ! api "$FORGEJO_URL/api/v1/user/keys?limit=50" | jq -e --arg k "$pub" 'any(.[]; .key | startswith($k))' >/dev/null; then
    api -X POST "$FORGEJO_URL/api/v1/user/keys" \
      -d "$(jq -n --arg t "agenthost-$name" --arg k "$pub" '{title: $t, key: $k}')" >/dev/null
    log "registered SSH key with $FORGEJO_URL as $FORGEJO_USER"
  fi
  known=$([ "$port" = 22 ] && echo "$host" || echo "[$host]:$port")
  ssh-keygen -F "$known" >/dev/null 2>&1 \
    || ssh-keyscan -T 10 -p "$port" "$host" 2>/dev/null >> ~/.ssh/known_hosts \
    || log "WARNING: could not reach $host:$port over SSH; git push/pull will fail until it is reachable"
  git config --global user.name "$FORGEJO_USER"
  git config --global user.email "${GIT_EMAIL:-$FORGEJO_USER@$host}"
  git config --global url."ssh://git@$host:$port/".insteadOf "${FORGEJO_URL%/}/"
fi

# 3. Multica: log in (every boot, so a rotated token in .env takes effect), then
#    the daemon is the container's main process. A fixed daemon ID means
#    restarts and recreations reattach to the same runtime.
if [ -n "${MULTICA_TOKEN:-}" ]; then
  multica login --token "$MULTICA_TOKEN"
  multica daemon stop >/dev/null 2>&1 || true  # in case login started one in the background
  log "starting multica daemon for $MULTICA_SERVER_URL"
  exec multica daemon start --foreground \
    --daemon-id "agenthost-$name" --device-name "$name" --runtime-name "$name"
fi
log "MULTICA_TOKEN not set; idling (docker exec in to use this agent)"
exec sleep infinity
