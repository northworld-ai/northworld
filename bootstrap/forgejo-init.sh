#!/bin/bash
# SPDX-License-Identifier: AGPL-3.0-only
# Forgejo first-run setup, in a throwaway container from Forgejo's own image
# (same data volume, same app.ini). Safe to re-run. It makes sure that:
#   * your account exists and is the admin (password from .env, if you set one),
#   * the organisation the agents work in exists, with an `agents` team that
#     can write to every repository in it, and nothing else,
#   * the Rookery has an admin token (to create one Forgejo user per agent),
#   * the Rookery has a second token, to add those users to the team.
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
