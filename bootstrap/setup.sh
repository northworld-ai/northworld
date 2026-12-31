#!/bin/sh
# SPDX-License-Identifier: AGPL-3.0-only
# Northworld setup. Runs before everything else on every `docker compose up`.
#
#   init   create every internal secret once (kept in /secrets/setup, which only
#          this container mounts), then give each service only its own share.
#          The model credentials come from .env (compose passes them to this
#          container alone) and go where providers/providers.toml says: a
#          gateway-held one to wuji's share, an agent-held one to the Rookery's.
#   providers
#          only the model credentials step of init, for a scratch directory (test.sh).
#   show   print the addresses, your login and your sign-in link.
#   signin-link
#          print only the sign-in link: opened once in a browser, it makes
#          the home page's links sign you in (the wizard opens it for you).
#   hosts  print the lines that point Northworld's names at this machine, for
#          /etc/hosts (not needed when NORTHWORLD_DOMAIN has a DNS record).
#   signin-code CODE
#          hand multica-init a six-digit Multica sign-in code (read the newest
#          from the backend's logs; `just bootstrap` does this for you).
#
# `init` never prints a secret, so `docker compose logs` stays clean.
set -eu
S=${NW_SECRETS_DIR:-/secrets}
M=$S/setup

rand_hex() { head -c 32 /dev/urandom | od -An -vtx1 | tr -d ' \n'; }
rand_b64() { head -c 32 /dev/urandom | base64 | tr -d '\n'; }
rand_pw() { head -c 18 /dev/urandom | base64 | tr '+/' 'kZ' | tr -d '\n'; }

# keep NAME GENERATOR: create $M/NAME once, never change it afterwards.
keep() {
  [ -s "$M/$1" ] && return 0
  "$2" > "$M/$1.tmp"
  mv "$M/$1.tmp" "$M/$1"
}
val() { cat "$M/$1"; }
put() { printf '%s' "$2" > "$M/$1.tmp" && mv "$M/$1.tmp" "$M/$1"; }

# share DIR FILE < content: one service's copy. Only that service mounts DIR.
share() {
  mkdir -p "$S/$1"
  chmod 0755 "$S/$1"
  cat > "$S/$1/$2.tmp"
  chmod 0444 "$S/$1/$2.tmp"
  mv -f "$S/$1/$2.tmp" "$S/$1/$2"
}
# env file line, single-quoted so `.` can source it (values never contain ').
kv() { printf "%s='%s'\n" "$1" "$2"; }

# --- The provider table (providers/providers.toml, docs/providers.md) -------------
# TOML written one `key = "text"` per line, so awk reads it. Same readers as install.sh.
PROVIDERS=${NW_PROVIDERS_FILE:-/northworld/providers.toml}

# table_names KIND: the NAMEs of the [KIND.NAME] sections, in file order.
table_names() {
  awk -v kind="$1" '/^\[/ { s = $0; sub(/^\[/, "", s); sub(/\].*$/, "", s); n = index(s, ".")
                           if (n && substr(s, 1, n - 1) == kind) print substr(s, n + 1) }' "$PROVIDERS"
}

# table_get KIND.NAME KEY: that setting's text, or nothing.
table_get() {
  awk -v want="$1" -v key="$2" '
    /^\[/ { cur = $0; sub(/^\[/, "", cur); sub(/\].*$/, "", cur); next }
    cur == want {
      i = index($0, "="); if (!i) next
      k = substr($0, 1, i - 1); gsub(/[ \t]/, "", k)
      if (k != key) next
      v = substr($0, i + 1); sub(/^[ \t]*/, "", v)
      if (substr(v, 1, 1) == "\"") { v = substr(v, 2); v = substr(v, 1, index(v, "\"") - 1) }
      else sub(/[ \t]*(#.*)?$/, "", v)
      print v; exit
    }' "$PROVIDERS"
}

# Gives each provider's secret to whoever holds it. The values come from this
# container's environment (compose's env_file, which only this service has) and are
# written to files only; nothing is printed.
#   gateway  wuji's share (providers.env). An unset one is `not-set`: wuji writes it
#            into MLflow's connection, whose routes then answer 401.
#   agent    the Rookery's share (providers.env), empty when unset. The Rookery hands
#            it to every agent it creates.
# The Rookery's share also lists the enabled harnesses: those whose provider has its
# secret set, and the names of the providers that are on (for the home page's view of
# which credentials are switched on). Neither is a secret, so the Rookery needn't hold
# a gateway secret to know a harness is usable.
providers() {
  [ -s "$PROVIDERS" ] || { echo "setup: no provider table at $PROVIDERS" >&2; exit 1; }
  gateway='' agent='' enabled='' on=''
  for p in $(table_names provider); do
    secret=$(table_get "provider.$p" secret)
    held=$(table_get "provider.$p" held_by)
    harness=$(table_get "provider.$p" harness)
    case $secret in "" | *[!A-Z0-9_]*) echo "setup: provider $p: bad secret name in the table" >&2; exit 1 ;; esac
    eval "value=\${$secret:-}"
    case $value in
      *"'"* | *[[:cntrl:]]*) echo "setup: $secret must not contain ' or control characters" >&2; exit 1 ;;
    esac
    if [ -n "$value" ]; then
      on="$on${on:+,}$p"
      case ",$enabled," in *",$harness,"*) ;; *) enabled="$enabled${enabled:+,}$harness" ;; esac
    fi
    case $held in
      gateway) gateway="$gateway$(kv "$secret" "${value:-not-set}")
" ;;
      agent) agent="$agent$(kv "$secret" "$value")
" ;;
      *) echo "setup: provider $p: held_by is gateway or agent" >&2; exit 1 ;;
    esac
  done
  printf '%s' "$gateway" | share wuji providers.env
  { printf '%s' "$agent"; kv AGENTHOST_HARNESSES "$enabled"; kv AGENTHOST_PROVIDERS_ON "$on"; } | share rookery providers.env
}

names() {
  for n in "$NW_DOMAIN" "multica.$NW_DOMAIN" "git.$NW_DOMAIN" "rookery.$NW_DOMAIN" \
           "mlflow.$NW_DOMAIN"; do
    echo "$n"
  done
}

init() {
  case $NW_USER in
    *[!A-Za-z0-9_.-]* | "") echo "setup: NORTHWORLD_USER may use only letters, digits, '-', '_' and '.'" >&2; exit 1 ;;
  esac
  case $NW_ORG in
    *[!A-Za-z0-9_.-]* | "") echo "setup: NORTHWORLD_ORG may use only letters, digits, '-', '_' and '.'" >&2; exit 1 ;;
  esac
  [ "$NW_USER" != "$NW_ORG" ] || { echo "setup: NORTHWORLD_USER and NORTHWORLD_ORG must differ" >&2; exit 1; }

  umask 077
  mkdir -p "$M"
  chmod 0700 "$M"
  # Your password: NORTHWORLD_PASSWORD when set (and kept in step with it), else generated once.
  if [ -n "${NW_PASSWORD:-}" ]; then
    case $NW_PASSWORD in *"'"*) echo "setup: NORTHWORLD_PASSWORD must not contain '" >&2; exit 1 ;; esac
    [ "${#NW_PASSWORD}" -ge 8 ] || { echo "setup: NORTHWORLD_PASSWORD must be at least 8 characters" >&2; exit 1; }
    if [ "$(cat "$M/admin_password" 2>/dev/null)" != "$NW_PASSWORD" ]; then
      put admin_password "$NW_PASSWORD"
      rm -f "$M/admin_password_hash"
    fi
  else
    keep admin_password rand_pw
  fi
  keep agenthost_token rand_hex
  keep wuji_admin_token rand_hex
  keep multica_jwt_secret rand_hex
  keep multica_vcs_secret_key rand_b64
  keep postgres_password rand_hex
  keep forgejo_secret_key rand_hex
  keep mlflow_kek_passphrase rand_hex
  keep you_key rand_hex
  if [ ! -s "$M/admin_password_hash" ]; then
    caddy hash-password --plaintext "$(val admin_password)" > "$M/admin_password_hash.tmp"
    mv "$M/admin_password_hash.tmp" "$M/admin_password_hash"
  fi

  umask 022
  # The front door: your login (its hash), the key of your browser's
  # northworld_you cookie, and the Rookery token it signs you in with.
  {
    kv NW_ADMIN_USER "$NW_USER"
    kv NW_ADMIN_HASH "$(val admin_password_hash)"
    kv NW_YOU_KEY "$(val you_key)"
    kv NW_ROOKERY_TOKEN "$(val agenthost_token)"
  } | share caddy caddy.env
  # Forgejo: its own secret key, and your password for forgejo-init to set.
  val forgejo_secret_key | share forgejo secret_key
  { kv NW_ADMIN_PASSWORD "$(val admin_password)"; kv NW_PASSWORD_FROM_ENV "${NW_PASSWORD:+yes}"; } | share forgejo admin.env
  # Multica and its database.
  val postgres_password | share postgres password
  {
    kv JWT_SECRET "$(val multica_jwt_secret)"
    kv MULTICA_VCS_SECRET_KEY "$(val multica_vcs_secret_key)"
    kv DATABASE_URL "postgres://multica:$(val postgres_password)@postgres:5432/multica?sslmode=disable"
  } | share multica multica.env
  # MLflow encrypts the provider keys it stores with this.
  kv MLFLOW_CRYPTO_KEK_PASSPHRASE "$(val mlflow_kek_passphrase)" | share mlflow mlflow.env
  # wuji, and the Rookery (which also gets the Forgejo and Multica tokens below).
  kv WUJI_ADMIN_TOKEN "$(val wuji_admin_token)" | share wuji wuji.env
  { kv AGENTHOST_TOKEN "$(val agenthost_token)"; kv WUJI_ADMIN_TOKEN "$(val wuji_admin_token)"; } | share rookery rookery.env
  # The model credentials, by who holds them (see providers above).
  providers
  # agents-init adds the starting agents through the Rookery's API.
  kv AGENTHOST_TOKEN "$(val agenthost_token)" | share agents-init rookery.env
  # Written later by forgejo-init (uid 1000) and multica-init.
  mkdir -p "$S/forgejo-token" "$S/forgejo-team" "$S/forgejo-dreams" "$S/multica-token" "$S/multica-browser"
  chown 1000:1000 "$S/forgejo-token" "$S/forgejo-team" "$S/forgejo-dreams" || [ "$(id -u)" != 0 ]
  chmod 0755 "$S/forgejo-token" "$S/forgejo-team" "$S/forgejo-dreams" "$S/multica-token" "$S/multica-browser"
  echo "setup: secrets ready. Addresses and your login: docker compose run --rm setup show"
}

show() {
  [ -s "$M/admin_password" ] || { echo "Northworld has not been started yet: run docker compose up -d first." >&2; exit 1; }
  p=$NW_PORT_SUFFIX
  if [ -n "${NW_PASSWORD:-}" ]; then pw="(NORTHWORLD_PASSWORD in .env)"; else pw=$(val admin_password); fi
  cat <<EOF

Northworld at http://$NW_DOMAIN$p

  You      user $NW_USER   password $pw
           Multica sign-in: $NW_EMAIL (the code: just show)

  Multica  http://multica.$NW_DOMAIN$p
  Forgejo  http://git.$NW_DOMAIN$p     push repos to $NW_ORG/ for the agents
           SSH ssh://git@git.$NW_DOMAIN:${NW_SSH_PORT:-2222}/ (add your key in Forgejo first)
  Rookery  http://rookery.$NW_DOMAIN$p token $(val agenthost_token)
  MLflow   http://mlflow.$NW_DOMAIN$p

  Sign in to all of them at once: open this link once in your browser
           $(signin_link)
           (or Sign in on the home page, with your password)

If these names don't open, point them at this machine: docker compose run --rm setup hosts

EOF
}

# The home page's sign-in link: it sets this browser's northworld_you cookie.
signin_link() {
  [ -s "$M/you_key" ] || { echo "Northworld has not been started yet: run docker compose up -d first." >&2; exit 1; }
  echo "http://$NW_DOMAIN$NW_PORT_SUFFIX/sign-in?key=$(val you_key)"
}

# multica-init waits for this: the code it asked for, in its own share of
# the secrets volume. It consumes and deletes the file.
signin_code() {
  [ "$#" = 1 ] || { echo "usage: setup signin-code CODE" >&2; exit 2; }
  case $1 in
    *[!0-9]* | "") echo "setup: the sign-in code is six digits" >&2; exit 1 ;;
  esac
  [ "${#1}" = 6 ] || { echo "setup: the sign-in code is six digits" >&2; exit 1; }
  printf '%s' "$1" > "$S/multica-token/signin-code.tmp"
  chmod 0444 "$S/multica-token/signin-code.tmp"
  mv -f "$S/multica-token/signin-code.tmp" "$S/multica-token/signin-code"
  echo "setup: sign-in code delivered; multica-init picks it up"
}

hosts() {
  echo "# Northworld"
  names | while read -r n; do printf '127.0.0.1 %s\n' "$n"; done
}

case "${1:-init}" in
  init) init ;;
  providers) providers ;;
  show) show ;;
  hosts) hosts ;;
  signin-code) signin_code "${2:-}" ;;
  signin-link) signin_link ;;
  *) echo "usage: setup [init|providers|show|hosts|signin-code CODE|signin-link]" >&2; exit 2 ;;
esac
