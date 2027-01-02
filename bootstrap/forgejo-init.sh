#!/bin/bash
# SPDX-License-Identifier: AGPL-3.0-only
# Forgejo first-run setup, in a throwaway container from Forgejo's own image
# (same data volume, same app.ini). Safe to re-run. It makes sure that:
#   * your account exists and is the admin (password from .env, if you set one),
#   * the organisation the agents work in exists, with an `agents` team that
#     can write to every repository in it, and nothing else,
#   * the Rookery has an admin token (to create one Forgejo user per agent),
#   * the Rookery has a second token, to add those users to the team,
#   * a user of its own ($NW_DREAMS_USER) owns the private organisation
#     $NW_DREAMS_ORG and nothing else, with no teams and no agent in it, and
#     the Rookery has a token of that user's: each agent's dreams repository
#     lives there, and only the Rookery can write to it,
#   * each repository in NORTHWORLD_REPOS has a copy in the organisation.
set -euo pipefail
run=${NW_RUN_DIR:-/run/northworld}
# shellcheck source=/dev/null
. "$run/forgejo/admin.env"  # NW_ADMIN_PASSWORD, NW_PASSWORD_FROM_ENV
user=$NW_USER
org=$NW_ORG
dreams_user=${NW_DREAMS_USER:-rookery-dreams}
dreams_org=${NW_DREAMS_ORG:-dreams}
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
# mint FILE VAR SCOPES [USER]: keep a token of USER (default: you) that still works,
# else issue a new one.
mint() {
  local out=$1 var=$2 scopes=$3 owner=${4:-$user} token me
  if [ -s "$out" ]; then
    # shellcheck source=/dev/null
    . "$out"
    if me=$(curl -fsS -H "Authorization: token ${!var}" "$api/user" 2>/dev/null) &&
       [[ $me == *"\"login\":\"$owner\""* ]]; then
      return 0
    fi
  fi
  token=$(forgejo admin user generate-access-token --username "$owner" \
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

# --- the dreams organisation --------------------------------------------------------
# Not under an agent's own user (its token has every scope) and not in $org (the
# agents team writes to every repository there): an organisation of its own, owned by
# a user that is nothing else. Private, with no teams and no members but that user, so
# no agent can see it. The Rookery creates and writes each agent's repository in it
# (write:organization, write:repository) with that user's token, never the admin one.
users=$(forgejo admin user list | awk 'NR > 1 { print $2 }')
if ! grep -qx "$dreams_user" <<< "$users"; then
  forgejo admin user create --username "$dreams_user" --email "$dreams_user@noreply.${NW_EMAIL#*@}" \
    --random-password --must-change-password=false >/dev/null
  log "created $dreams_user, which owns the dreams organisation"
fi
mint "$run/forgejo-dreams/forgejo.env" FORGEJO_DREAMS_TOKEN write:organization,write:repository,read:user \
  "$dreams_user"
# shellcheck source=/dev/null
. "$run/forgejo-dreams/forgejo.env"
as_dreams=(-H "Authorization: token $FORGEJO_DREAMS_TOKEN" -H 'Content-Type: application/json')
if ! curl -fsS -o /dev/null "${as_dreams[@]}" "$api/orgs/$dreams_org" 2>/dev/null; then
  # A name someone else already has is reported, not fatal: the agents' dreams step
  # then fails and says so, and the rest of Northworld runs.
  if curl -fsS -o /dev/null "${as_dreams[@]}" -d "{\"username\": \"$dreams_org\", \"visibility\": \"private\"}" \
       "$api/orgs"; then
    log "created organisation $dreams_org, owned by $dreams_user"
  else
    log "couldn't create organisation $dreams_org for $dreams_user (is the name taken?): agents get no dreams repository"
  fi
fi

# --- repositories from elsewhere (NORTHWORLD_REPOS) ----------------------------------
# Each git URL listed is copied into the organisation once, under its own name (the
# URL's last part, without .git), as a private repository the agents work on. It is
# never updated from the original: agents pull from that as a second remote when
# they need its changes (multica-init tells them where). A failed import is reported and tried
# again on the next start; it doesn't stop the rest of Northworld. Last, so that the
# tokens are in place even while a big repository is still being copied.
#
# Forgejo makes the repository before it copies anything into it, and when the copy
# fails its API keeps that repository: empty, "being migrated" for good (its page says
# "Migrating from ..." and never changes). Left there, it would look imported to every
# later start. So a repository that is empty and names URL as its original is an
# unfinished copy: this removes it and imports again, at once when Forgejo answered
# that the copy failed, otherwise (forgejo-init stopped or timed out while Forgejo was
# copying) once it is older than a copy can take (Forgejo stops a clone after 10
# minutes; curl below waits 30).
# unfinished INFO URL: INFO (a repository, as the API gives it) is an unfinished copy of URL.
unfinished() {
  [[ $1 == *'"empty":true'* && $1 == *"\"original_url\":\"$2\""* ]]
}
# older_than SECONDS INFO: the repository was created more than SECONDS ago. Forgejo
# gives the time in its own timezone, which is this container's: both run its image.
older_than() {
  local created
  [[ $2 =~ \"created_at\":\"([0-9]{4}-[0-9]{2}-[0-9]{2})T([0-9]{2}:[0-9]{2}:[0-9]{2}) ]] || return 1
  created=$(date -d "${BASH_REMATCH[1]} ${BASH_REMATCH[2]}" +%s 2>/dev/null) || return 1
  [ $(($(date +%s) - created)) -gt "$1" ]
}
remove_unfinished() {
  curl -fsS -o /dev/null -X DELETE "${as_you[@]}" "$api/repos/$org/$1" &&
    log "removed $org/$1: its copy of $2 never finished"
}
IFS=, read -ra urls <<< "${NW_REPOS:-}"
for url in ${urls[@]+"${urls[@]}"}; do
  url=${url//[[:space:]]/}
  [ -n "$url" ] || continue
  name=${url%/}; name=${name##*/}; name=${name%.git}
  if ! [[ $url =~ ^(https?|git)://[A-Za-z0-9.:@_~%+-]+/[A-Za-z0-9._~%+/:@-]+$ && $name =~ ^[A-Za-z0-9._-]+$ ]]; then
    log "skipped '$url' in NORTHWORLD_REPOS: not a git URL (https://host/path/name.git)"
    continue
  fi
  if info=$(curl -fsS "${as_you[@]}" "$api/repos/$org/$name" 2>/dev/null); then
    unfinished "$info" "$url" || continue
    if ! older_than 1800 "$info"; then
      log "$org/$name is still being copied from $url, or its copy stopped less than 30 minutes ago:" \
          "the next start (just up) checks again"
      continue
    fi
    remove_unfinished "$name" "$url" || continue
  fi
  # Forgejo clones it (a while, for a big repository) and answers when done. The
  # answer is kept in a variable, its status on the last line: no temporary file, as
  # this container's TMPDIR (/tmp/gitea, from Forgejo's image) is a folder only
  # Forgejo's own entrypoint creates, and this container doesn't run it.
  reply=$(curl -sS --max-time 1800 -w '\n%{http_code}' "${as_you[@]}" "$api/repos/migrate" \
    -d "{\"clone_addr\": \"$url\", \"repo_owner\": \"$org\", \"repo_name\": \"$name\", \"service\": \"git\",
         \"mirror\": false, \"private\": true, \"description\": \"Copy of $url\"}") || reply=$'\nnone'
  status=${reply##*$'\n'} reply=${reply%$'\n'*}
  if [ "$status" = 201 ]; then
    log "imported $url into $org/$name"
  else
    reply=${reply:0:300}
    log "couldn't import $url into $org/$name (HTTP $status: ${reply//$'\n'/ })." \
        "Can Forgejo reach it without a password? The next start (just up) tries again"
    # Forgejo answered, so its copy is over: take away what it left.
    if [[ $status =~ ^[1-9][0-9]{2}$ ]] && info=$(curl -fsS "${as_you[@]}" "$api/repos/$org/$name" 2>/dev/null) &&
       unfinished "$info" "$url"; then
      remove_unfinished "$name" "$url" || true
    fi
  fi
done
