#!/bin/bash
# SPDX-License-Identifier: AGPL-3.0-only
# Forgejo first-run setup, in a throwaway container from Forgejo's own image
# (same data volume, same app.ini). Safe to re-run. It makes sure that:
#   * your account exists and is the admin (password from .env, if you set one),
#   * the organisation the agents work in exists, with an `agents` team that
#     can write to every repository in it, and nothing else,
#   * the Rookery has an admin token (to create one Forgejo user per agent),
#   * the Rookery has a second token, to add those users to the team,
#   * each public GitHub repository in NORTHWORLD_REPOS has a copy in the organisation.
set -euo pipefail
run=${NW_RUN_DIR:-/run/northworld}
# shellcheck source=/dev/null
. "$run/forgejo/admin.env"  # NW_ADMIN_PASSWORD, NW_PASSWORD_FROM_ENV
user=$NW_USER
org=$NW_ORG
api=${NW_FORGEJO_API:-http://forgejo:3000/api/v1}
log() { echo "forgejo-init: $*"; }

for _ in $(seq 120); do
  curl -fsS -o /dev/null "$api/version" 2>/dev/null && break
  sleep 2
done

# --- your account ---------------------------------------------------------------
admins=$(forgejo admin user list --admin | awk 'NR > 1 { print $2 }')
if ! grep -qx "$user" <<< "$admins"; then
  forgejo admin user create --admin --username "$user" --email "$NW_EMAIL" \
    --password "$NW_ADMIN_PASSWORD" --must-change-password=false
  log "created your account, $user"
elif [ "${NW_PASSWORD_FROM_ENV:-}" = yes ]; then
  # .env is where your password lives: keep Forgejo in step with it.
  forgejo admin user change-password --username "$user" --password "$NW_ADMIN_PASSWORD" \
    --must-change-password=false >/dev/null
fi

# --- the agents' organisation and team ------------------------------------------
as_you=(-u "$user:$NW_ADMIN_PASSWORD" -H 'Content-Type: application/json')
if ! curl -fsS -o /dev/null "${as_you[@]}" "$api/orgs/$org" 2>/dev/null; then
  curl -fsS -o /dev/null "${as_you[@]}" -d "{\"username\": \"$org\", \"visibility\": \"private\"}" "$api/orgs"
  log "created organisation $org"
fi
if ! curl -fsS "${as_you[@]}" "$api/orgs/$org/teams" | grep -q '"name":"agents"'; then
  # Write to code, issues and pull requests in every repository of the
  # organisation; read the rest; never create repositories or administer.
  curl -fsS -o /dev/null "${as_you[@]}" "$api/orgs/$org/teams" -d '{
    "name": "agents", "description": "Northworld agents: write to every repository here",
    "permission": "write", "includes_all_repositories": true, "can_create_org_repo": false,
    "units_map": {"repo.code": "write", "repo.issues": "write", "repo.pulls": "write",
                  "repo.releases": "read", "repo.wiki": "read", "repo.projects": "read",
                  "repo.packages": "none", "repo.actions": "none",
                  "repo.ext_issues": "none", "repo.ext_wiki": "none"}}'
  log "created team $org/agents"
fi

# --- the starter task's repository ------------------------------------------------
# Private, with one typo ("reveiw") in its README; main takes changes only as a
# pull request you approve and merge. agents-init gives the first agent the issue.
if ! curl -fsS -o /dev/null "${as_you[@]}" "$api/repos/$org/starter" 2>/dev/null; then
  curl -fsS -o /dev/null "${as_you[@]}" "$api/orgs/$org/repos" -d '{"name": "starter", "private": true,
    "auto_init": true, "readme": "Default", "default_branch": "main",
    "description": "Your first Northworld task: an agent fixes the typo in this file, and you reveiw its pull request."}'
  curl -fsS -o /dev/null "${as_you[@]}" "$api/repos/$org/starter/branch_protections" -d "{\"rule_name\": \"main\",
    \"enable_push\": false, \"enable_merge_whitelist\": true, \"merge_whitelist_usernames\": [\"$user\"],
    \"required_approvals\": 1, \"enable_approvals_whitelist\": true, \"approvals_whitelist_username\": [\"$user\"]}"
  log "created $org/starter, with a typo in its README and a protected main"
fi

# --- tokens -----------------------------------------------------------------------
# mint FILE VAR SCOPES: keep a token that still works, else issue a new one.
mint() {
  local out=$1 var=$2 scopes=$3 token
  if [ -s "$out" ]; then
    # shellcheck source=/dev/null
    . "$out"
    if curl -fsS -o /dev/null -H "Authorization: token ${!var}" "$api/user" 2>/dev/null; then
      return 0
    fi
  fi
  token=$(forgejo admin user generate-access-token --username "$user" \
    --token-name "$var-$(date +%s)" --scopes "$scopes" --raw | tail -n 1)
  [[ $token =~ ^[0-9a-f]{40}$ ]] || { echo "forgejo-init: unexpected token output" >&2; exit 1; }
  printf "%s='%s'\n" "$var" "$token" > "$out.tmp"
  mv "$out.tmp" "$out"
  log "issued $var ($scopes)"
}
# The Rookery: create agent users (write:admin) and look them up (read:user).
mint "$run/forgejo-token/forgejo.env" FORGEJO_ADMIN_TOKEN write:admin,read:user
# The Rookery: add agent users to the agents team (Add agent, step 2).
mint "$run/forgejo-team/forgejo.env" FORGEJO_TEAM_TOKEN write:organization,read:user

# --- your GitHub repositories (NORTHWORLD_REPOS) -------------------------------------
# Each public GitHub repository listed is copied into the organisation once, as an
# ordinary private repository the agents can push branches to (not a mirror, which
# would be read-only). One that exists already is left alone, so later changes on
# GitHub are not pulled in. A failed import is reported here and tried again on
# the next start; it doesn't stop the rest of Northworld. Last, so that the tokens
# are in place even while a big repository is still being copied.
# repo_spec ENTRY: "owner name" for owner/name, github.com/owner/name or
# https://github.com/owner/name(.git); nothing for anything else.
repo_spec() {
  local s=${1%/}
  s=${s#https://}; s=${s#http://}; s=${s#github.com/}; s=${s%.git}
  [[ $s =~ ^([A-Za-z0-9][A-Za-z0-9-]*)/([A-Za-z0-9._-]+)$ ]] || return 1
  [[ ${BASH_REMATCH[2]} != . && ${BASH_REMATCH[2]} != .. ]] || return 1
  printf '%s %s\n' "${BASH_REMATCH[1]}" "${BASH_REMATCH[2]}"
}
IFS=, read -ra entries <<< "${NW_REPOS:-}"
for entry in "${entries[@]}"; do
  entry=${entry//[[:space:]]/}
  [ -n "$entry" ] || continue
  if ! read -r owner name < <(repo_spec "$entry"); then
    log "skipped '$entry' in NORTHWORLD_REPOS: not a GitHub repository (owner/name)"
    continue
  fi
  if curl -fsS -o /dev/null "${as_you[@]}" "$api/repos/$org/$name" 2>/dev/null; then
    continue
  fi
  from="https://github.com/$owner/$name"
  # Forgejo clones it (it can take a while for a big repository) and answers when done.
  reply=$(mktemp)
  status=$(curl -sS --max-time 1800 -o "$reply" -w '%{http_code}' "${as_you[@]}" "$api/repos/migrate" \
    -d "{\"clone_addr\": \"$from.git\", \"repo_owner\": \"$org\", \"repo_name\": \"$name\", \"service\": \"git\",
         \"mirror\": false, \"private\": true, \"description\": \"Imported from $from\"}") || status=none
  if [ "$status" = 201 ]; then
    log "imported $from into $org/$name"
  else
    log "couldn't import $from into $org/$name (HTTP $status: $(head -c 300 "$reply" | tr '\n' ' '))." \
        "Is it public, and can this machine reach GitHub? The next start (just up) tries again"
  fi
  rm -f "$reply"
done
