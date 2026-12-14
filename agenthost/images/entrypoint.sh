#!/usr/bin/env bash
# Runs on every container start, as `node`. Each step is idempotent; state
# (SSH key, multica login, run workspaces) lives in the /home/node volume.
#
# Inputs (set by AgentHost, see run() in app.py):
#   AGENTHOST_NAME                       this agent's name
#   FORGEJO_URL FORGEJO_USER FORGEJO_TOKEN FORGEJO_SSH_PORT GIT_EMAIL
#                                        this agent's own Forgejo account (optional)
#   MULTICA_SERVER_URL MULTICA_TOKEN     where to register the daemon (optional)
#   OLLAMA_API_KEY ANTHROPIC_MODEL       from the agent's own env/secrets: Ollama Cloud for Codex (optional)
#   WUJI_URL WUJI_TOKEN WUJI_MODEL      from AgentHost: wuji proxy for Claude Code and OpenCode (optional)
#   CLAUDE_CODE_OAUTH_TOKEN              from AgentHost: Claude subscription login for Claude Code via wuji (optional)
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

# 3. Ollama Cloud (the UI's "Ollama Cloud" provider sets OLLAMA_API_KEY). Claude Code and OpenCode
#    need only env (ANTHROPIC_BASE_URL/ANTHROPIC_AUTH_TOKEN, and OpenCode's built-in `ollama-cloud`
#    provider reads OLLAMA_API_KEY). Codex needs a provider in ~/.codex/config.toml, which Multica
#    copies into each task. We own that file only while it carries our marker line, so a config
#    you wrote yourself is never touched; ours is removed again when the key goes away.
codex_cfg=~/.codex/config.toml
marker="# Managed by AgentHost (Ollama Cloud). Delete this line to edit this file yourself."
if [ -n "${OLLAMA_API_KEY:-}" ]; then
  if [ ! -e "$codex_cfg" ] || [ "$(head -n1 "$codex_cfg")" = "$marker" ]; then
    mkdir -p ~/.codex
    {
      echo "$marker"
      echo 'model_provider = "ollama-cloud"'
      if [[ "${ANTHROPIC_MODEL:-}" =~ ^[A-Za-z0-9._:/-]+$ ]]; then echo "model = \"$ANTHROPIC_MODEL\""; fi
      echo
      echo '[model_providers.ollama-cloud]'
      echo 'name = "Ollama Cloud"'
      echo 'base_url = "https://ollama.com/v1"'
      echo 'env_key = "OLLAMA_API_KEY"'
      echo 'wire_api = "responses"'
    } > "$codex_cfg.tmp" && mv "$codex_cfg.tmp" "$codex_cfg"
  else
    log "WARNING: $codex_cfg is not managed by AgentHost; Codex is not configured for Ollama Cloud"
  fi
elif [ -e "$codex_cfg" ] && [ "$(head -n1 "$codex_cfg")" = "$marker" ]; then
  rm "$codex_cfg"
fi

# 3.5 Wuji: configure Claude Code and OpenCode to use the wuji proxy.
#   WUJI_URL and WUJI_TOKEN are set by AgentHost when its own wuji is configured.
#   CLAUDE_CODE_OAUTH_TOKEN may also be set (the subscription login for Claude Code).
wuji_marker="# Managed by AgentHost (Wuji). Delete this line to edit this file yourself."
opencode_cfg=~/.opencode.json
if [ -n "${WUJI_URL:-}" ]; then
  # Claude Code: set base URL and custom headers if not already configured by the user.
  if [ -z "${ANTHROPIC_BASE_URL:-}" ]; then
    export ANTHROPIC_BASE_URL="${WUJI_URL}/gateway/anthropic"
    model=${WUJI_MODEL:-praxis-claude-sonnet}
    if [[ "$model" =~ ^[A-Za-z0-9._:/-]+$ ]]; then
      export ANTHROPIC_MODEL="$model"
      export ANTHROPIC_DEFAULT_OPUS_MODEL=praxis-claude-opus
      export ANTHROPIC_DEFAULT_SONNET_MODEL=praxis-claude-sonnet
      export ANTHROPIC_DEFAULT_HAIKU_MODEL=praxis-claude-sonnet
    fi
    if [ -n "${WUJI_TOKEN:-}" ]; then
      export ANTHROPIC_CUSTOM_HEADERS="X-Wuji-Token: ${WUJI_TOKEN}"
    fi
  fi

  # OpenCode: write provider config if we own the file or it doesn't exist.
  if [ ! -e "$opencode_cfg" ] || [ "$(head -n1 "$opencode_cfg")" = "$wuji_marker" ]; then
    mkdir -p "$(dirname "$opencode_cfg")"
    model=${WUJI_MODEL:-praxis-xl}
    if [[ "$model" =~ ^[A-Za-z0-9._:/-]+$ ]]; then
      {
        echo "$wuji_marker"
        cat <<JSON
{
  "provider": {
    "wuji": {
      "npm": "@ai-sdk/openai-compatible",
      "options": {
        "baseURL": "${WUJI_URL}/gateway/openai/v1",
        "apiKey": "${WUJI_TOKEN}",
        "headers": {}
      },
      "models": {"${model}": {}}
    }
  },
  "model": "wuji/${model}"
}
JSON
      } > "$opencode_cfg.tmp" && mv "$opencode_cfg.tmp" "$opencode_cfg"
    else
      log "WARNING: WUJI_MODEL does not look like a valid model name; OpenCode is not configured for Wuji"
    fi
  else
    log "WARNING: $opencode_cfg is not managed by AgentHost; OpenCode is not configured for Wuji"
  fi
elif [ -e "$opencode_cfg" ] && [ "$(head -n1 "$opencode_cfg")" = "$wuji_marker" ]; then
  rm "$opencode_cfg"
fi

# 4. Multica: log in (every boot, so a rotated token in .env takes effect), then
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
