#!/usr/bin/env bash
# SPDX-License-Identifier: AGPL-3.0-only
# Runs on every container start, as `node`. Each step is idempotent; state
# (SSH key, multica login, run workspaces) lives in the /home/node volume.
#
# Inputs (set by AgentHost, see run() in app.py):
#   AGENTHOST_NAME                       this agent's name
#   FORGEJO_URL FORGEJO_USER FORGEJO_TOKEN FORGEJO_SSH_PORT GIT_EMAIL
#                                        this agent's own Forgejo account (optional); its SSH
#                                        key pair is already in ~/.ssh and registered on it
#   MULTICA_SERVER_URL MULTICA_TOKEN     this agent's own Multica account (runtime-<name>):
#                                        where its daemon registers (optional, AgentHost sets it)
#   WUJI_URL WUJI_TOKEN                  this agent's own wuji token: Codex and OpenCode through wuji (optional)
set -euo pipefail
log() { echo "[agenthost] $*"; }
name=${AGENTHOST_NAME:?}

# 1. Forgejo: route git over SSH. AgentHost made the SSH key pair in this home volume and
#    registered its public key on this agent's Forgejo user (with the admin API) before this
#    container started, so nothing here talks to Forgejo's API: Forgejo refuses key changes
#    made with a plain access token, and a failure here would only restart the container.
if [ -n "${FORGEJO_URL:-}" ]; then
  mkdir -p ~/.ssh && chmod 700 ~/.ssh
  [ -f ~/.ssh/id_ed25519 ] \
    || log "WARNING: no SSH key in ~/.ssh; git over SSH fails until Repair in AgentHost makes and registers one"
  host=${FORGEJO_URL#*://}; host=${host%%/*}; host=${host%%:*}; port=${FORGEJO_SSH_PORT:-22}
  known=$([ "$port" = 22 ] && echo "$host" || echo "[$host]:$port")
  ssh-keygen -F "$known" >/dev/null 2>&1 \
    || ssh-keyscan -T 10 -p "$port" "$host" 2>/dev/null >> ~/.ssh/known_hosts \
    || log "WARNING: could not reach $host:$port over SSH; git push/pull will fail until it is reachable"
  git config --global user.name "$FORGEJO_USER"
  git config --global user.email "${GIT_EMAIL:-$FORGEJO_USER@$host}"
  git config --global url."ssh://git@$host:$port/".insteadOf "${FORGEJO_URL%/}/"
fi

# 2. Codex, through wuji (an agent with a wuji token). Codex needs a provider in
#    ~/.codex/config.toml, which Multica copies into each task. It is a custom provider
#    pointed at wuji, not Codex's built-in `openai` one (which prefers websockets); wuji
#    serves the Responses API, the only one Codex speaks. The file holds no secret: Codex
#    reads the token from WUJI_TOKEN (env_key) and labels each call with this agent's name
#    and the Multica run, as the OpenCode provider below does. No OpenAI credential is in
#    this container: wuji forwards with the key MLflow holds. The model is not set here;
#    Multica passes the agent's. We own the file only while it carries our marker line, so a
#    config you wrote yourself is never touched; ours is removed again when the token goes.
codex_cfg=~/.codex/config.toml
marker="# Managed by AgentHost (wuji). Delete this line to edit this file yourself."
if [ -n "${WUJI_TOKEN:-}" ] && [ -n "${WUJI_URL:-}" ]; then
  if [[ ! "$WUJI_URL" =~ ^https?://[A-Za-z0-9._:-]+(/[A-Za-z0-9._~/-]*)?$ ]]; then
    log "WARNING: WUJI_URL is not an http(s) address; Codex is not configured for wuji"
  elif [ ! -e "$codex_cfg" ] || [ "$(head -n1 "$codex_cfg")" = "$marker" ]; then
    mkdir -p ~/.codex
    {
      echo "$marker"
      echo 'model_provider = "wuji"'
      echo
      echo '[model_providers.wuji]'
      echo 'name = "wuji (MLflow)"'
      echo "base_url = \"${WUJI_URL%/}/gateway/openai/v1\""
      echo 'env_key = "WUJI_TOKEN"'
      echo 'wire_api = "responses"'
      echo 'env_http_headers = { "X-Multica-Agent" = "AGENTHOST_NAME", "X-Multica-Run-Id" = "MULTICA_TASK_ID" }'
    } > "$codex_cfg.tmp" && mv "$codex_cfg.tmp" "$codex_cfg"
  else
    log "WARNING: $codex_cfg is not managed by AgentHost; Codex is not configured for wuji"
  fi
elif [ -e "$codex_cfg" ] && [ "$(head -n1 "$codex_cfg")" = "$marker" ]; then
  rm "$codex_cfg"
fi

# 3. OpenCode, through wuji. Claude Code needs only env, which AgentHost sets. OpenCode
#    needs a provider, and the Multica daemon sets OPENCODE_CONFIG_CONTENT itself, so it goes in
#    OpenCode's global config, which OpenCode merges with the daemon's. The file holds no secret: it
#    reads WUJI_URL and WUJI_TOKEN from the environment. Same ownership rule as the Codex file above.
#    The models are whatever wuji serves (GET /gateway/openai/v1/models), so nothing here names a
#    model; the first one wuji lists is the default. If wuji can't be asked, a file written on an
#    earlier boot is kept as it is.
oc_cfg=~/.config/opencode/opencode.json
oc_marker="// Managed by AgentHost (wuji). Delete this line to edit this file yourself."
if [ -n "${WUJI_TOKEN:-}" ]; then
  if [ ! -e "$oc_cfg" ] || [ "$(head -n1 "$oc_cfg")" = "$oc_marker" ]; then
    if models=$(curl -fsS -m 10 --retry 3 --retry-connrefused --retry-delay 2 \
                  -H "X-Wuji-Token: $WUJI_TOKEN" "${WUJI_URL%/}/gateway/openai/v1/models" \
                | jq -ce '[.data[].id | strings | select(test("^[A-Za-z0-9][A-Za-z0-9._:/-]*$"))]'); then
      mkdir -p ~/.config/opencode
      {
        echo "$oc_marker"
        jq -n --argjson m "$models" '
          {"$schema": "https://opencode.ai/config.json",
           provider: {wuji: {npm: "@ai-sdk/openai-compatible", name: "wuji (MLflow)",
             options: {baseURL: "{env:WUJI_URL}/gateway/openai/v1", apiKey: "{env:WUJI_TOKEN}",
                       headers: {"X-Multica-Agent": "{env:AGENTHOST_NAME}", "X-Multica-Run-Id": "{env:MULTICA_TASK_ID}"}},
             models: ($m | map({key: ., value: {}}) | from_entries)}}}
          + (if $m == [] then {} else {model: ("wuji/" + $m[0])} end)'
      } > "$oc_cfg.tmp" && mv "$oc_cfg.tmp" "$oc_cfg"
      log "OpenCode: $(jq length <<<"$models") models from wuji"
    elif [ -e "$oc_cfg" ]; then
      log "WARNING: could not list models from wuji at $WUJI_URL; keeping OpenCode's model list from an earlier start"
    else
      log "WARNING: could not list models from wuji at $WUJI_URL; OpenCode is not configured for wuji until the next start"
    fi
  else
    log "WARNING: $oc_cfg is not managed by AgentHost; OpenCode is not configured for wuji"
  fi
elif [ -e "$oc_cfg" ] && [ "$(head -n1 "$oc_cfg")" = "$oc_marker" ]; then
  rm "$oc_cfg"
fi

# 4. Multica: log in (every boot, so a rotated token in .env takes effect), then
#    the daemon is the container's main process. A fixed daemon ID means
#    restarts and recreations reattach to the same runtime.
if [ -n "${MULTICA_TOKEN:-}" ] && [ -n "${MULTICA_SERVER_URL:-}" ]; then
  multica login --token "$MULTICA_TOKEN"
  multica daemon stop >/dev/null 2>&1 || true  # in case login started one in the background
  log "starting multica daemon for $MULTICA_SERVER_URL"
  exec multica daemon start --foreground \
    --daemon-id "agenthost-$name" --device-name "$name" --runtime-name "$name"
fi
log "MULTICA_TOKEN or MULTICA_SERVER_URL not set; idling (docker exec in to use this agent)"
exec sleep infinity
