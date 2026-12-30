#!/usr/bin/env bash
# SPDX-License-Identifier: AGPL-3.0-only
# Northworld's install wizard. It checks this machine, asks for the few settings
# Northworld needs, writes them to .env, points Northworld's names at this
# machine, starts everything, and waits until your agents are ready.
#
# Safe to re-run: it starts from your current .env, and setup leaves alone
# anything that already exists. Run it again to change a setting, or to carry
# on after fixing a problem it reported.
#
#   ./install.sh          the guided install (also: just install)
#   ./install.sh --yes    the same with no questions, using .env as it is
#   ./install.sh check    only check this machine
#   ./install.sh hosts    only add Northworld's names to /etc/hosts
#
# Runs on macOS, Linux and WSL, with bash 3.2 or later. Needs Docker; uses curl
# for the network checks when it's installed.
set -euo pipefail
cd "$(dirname "$0")"

# For test.sh: where the names go, how to become root to write there, and how
# long to wait for the starting agents.
HOSTS_FILE=${NW_INSTALL_HOSTS_FILE:-/etc/hosts}
SUDO=${NW_INSTALL_SUDO-sudo}
WAIT=${NW_INSTALL_WAIT:-2700}
POLL=${NW_INSTALL_POLL:-5}

ENV_FILE=.env
YES=0
STEP=0
FAILURES=0

if [ -t 1 ] && [ -z "${NO_COLOR:-}" ]; then
  B=$'\033[1m' G=$'\033[32m' Y=$'\033[33m' R=$'\033[31m' D=$'\033[2m' N=$'\033[0m'
else
  B='' G='' Y='' R='' D='' N=''
fi

say()  { printf '%s\n' "$*"; }
step() { STEP=$((STEP + 1)); printf '\n%s%s. %s%s\n' "$B" "$STEP" "$1" "$N"; }
ok()   { printf '  %s✓%s %s\n' "$G" "$N" "$*"; }
warn() { printf '  %s!%s %s\n' "$Y" "$N" "$*"; }
bad()  { printf '  %s✗%s %s\n' "$R" "$N" "$*"; FAILURES=$((FAILURES + 1)); }
hint() { printf '    %s%s%s\n' "$D" "$*" "$N"; }
die()  { printf '\n%s✗ %s%s\n' "$R" "$*" "$N" >&2; exit 1; }

restore_tty() { if [ -t 0 ]; then stty echo 2>/dev/null || true; fi; }
trap restore_tty EXIT
trap 'restore_tty; printf "\n"; die "Stopped. Whatever already started keeps running; run ./install.sh again to carry on."' INT

# --- Questions -----------------------------------------------------------------

# ask PROMPT [DEFAULT]: the answer in REPLY (DEFAULT on Enter, or with --yes).
ask() {
  if [ "$YES" = 1 ]; then REPLY=${2:-}; return 0; fi
  if [ -n "${2:-}" ]; then printf '  %s [%s]: ' "$1" "$2"; else printf '  %s: ' "$1"; fi
  IFS= read -r REPLY || die "No answer: input closed."
  [ -n "$REPLY" ] || REPLY=${2:-}
}

# ask_secret PROMPT: like ask, without echoing what's typed.
ask_secret() {
  if [ "$YES" = 1 ]; then REPLY=''; return 0; fi
  printf '  %s: ' "$1"
  if [ -t 0 ]; then stty -echo; fi
  IFS= read -r REPLY || { restore_tty; die "No answer: input closed."; }
  restore_tty
  printf '\n'
}

# yesno PROMPT DEFAULT(y|n): succeeds on yes.
yesno() {
  local def=$2 shown='y/N'
  [ "$def" = y ] && shown='Y/n'
  if [ "$YES" = 1 ]; then [ "$def" = y ]; return; fi
  while :; do
    printf '  %s [%s]: ' "$1" "$shown"
    IFS= read -r REPLY || die "No answer: input closed."
    case ${REPLY:-$def} in
      [Yy]*) return 0 ;;
      [Nn]*) return 1 ;;
    esac
  done
}

# --- .env ----------------------------------------------------------------------

# env_get KEY [FILE]: the value KEY has in FILE (default .env), without quotes.
env_get() {
  local f=${2:-$ENV_FILE} line
  [ -f "$f" ] || return 0
  line=$(grep -E "^[[:space:]]*$1=" "$f" | tail -n 1) || true
  line=${line#*=}
  line=${line%$'\r'}
  case $line in
    \'*\') line=${line#\'}; line=${line%\'} ;;
    \"*\") line=${line#\"}; line=${line%\"} ;;
    *) line=${line%% #*} ;;
  esac
  printf '%s' "$line"
}

# env_set KEY VALUE: set KEY in .env, in place of its line or of its commented
# example in .env.example's layout, so the comments stay next to it.
env_set() {
  local value=$2 pat
  case $2 in *[!A-Za-z0-9_.@:,/+=-]*) value="'$2'" ;; esac
  if grep -qE "^[[:space:]]*$1=" "$ENV_FILE"; then pat="^[[:space:]]*$1="
  elif grep -qE "^#[[:space:]]*$1=" "$ENV_FILE"; then pat="^#[[:space:]]*$1="
  else printf '%s=%s\n' "$1" "$value" >> "$ENV_FILE"; return 0
  fi
  # Replace the first match; drop any later active line for KEY (the last one would win).
  P=$pat L="$1=$value" A="^[[:space:]]*$1=" awk '
    !done && $0 ~ ENVIRON["P"] { print ENVIRON["L"]; done = 1; next }
    done && $0 ~ ENVIRON["A"] { next }
    { print }' "$ENV_FILE" > "$ENV_FILE.tmp"
  cat "$ENV_FILE.tmp" > "$ENV_FILE"
  rm -f "$ENV_FILE.tmp"
}

# setting KEY DEFAULT: KEY from .env, else from .env.example, else DEFAULT.
setting() {
  local v
  if [ -f "$ENV_FILE" ]; then v=$(env_get "$1"); else v=$(env_get "$1" .env.example); fi
  printf '%s' "${v:-$2}"
}

# --- Validation (each prints why a value is refused) ------------------------------

valid_user() {
  case $1 in
    "" | *[!A-Za-z0-9_.-]*) echo "use only letters, digits, '-', '_' and '.'"; return 1 ;;
    [.-]* | *[.-]) echo "start and end with a letter or digit"; return 1 ;;
  esac
  case $(printf '%s' "$1" | tr '[:upper:]' '[:lower:]') in
    admin | api | assets | avatars | captcha | commits | debug | error | explore | ghost | help | install | \
    issues | login | metrics | milestones | new | notifications | org | pulls | raw | repo | search | user | v2)
      echo "Forgejo reserves '$1'; pick another name"; return 1 ;;
  esac
  [ "$1" != "$ORG" ] || { echo "must differ from the organisation the agents work in ($ORG)"; return 1; }
}

valid_email() {
  case $1 in
    *[[:space:]\'\"]*) echo "no spaces or quotes"; return 1 ;;
    ?*@?*.?*) return 0 ;;
    *) echo "that isn't an email address"; return 1 ;;
  esac
}

valid_password() {
  [ -z "$1" ] && return 0
  case $1 in *"'"*) echo "must not contain '"; return 1 ;; esac
  [ "${#1}" -ge 8 ] || { echo "at least 8 characters"; return 1; }
}

valid_key() {
  case $1 in *[[:space:]\'\"]*) echo "no spaces or quotes; paste only the key"; return 1 ;; esac
}

# Starting agents: comma-separated NAME=HARNESS:MODEL. The harness runs its tasks in Multica;
# the model is the provider's own name (wuji serves them all). Defaults, for a NAME alone:
default_harness() { if [ -n "$1" ]; then echo claude; else echo opencode; fi; }  # $1: the Claude login
default_model() {
  case $1 in claude) echo claude-sonnet-5-5 ;; opencode) echo wuji/glm-5.3 ;; esac
}

# normalize_agents LIST CLAUDE_LOGIN: every entry as name=harness:model, the defaults filled in.
normalize_agents() {
  local item name rest harness model out=''
  for item in $(printf '%s' "$1" | tr ',' ' '); do
    name=${item%%=*} rest='' model=''
    case $item in *=*) rest=${item#*=} ;; esac
    harness=${rest%%:*}
    case $rest in *:*) model=${rest#*:} ;; esac
    name=$(printf '%s' "$name" | tr '[:upper:]' '[:lower:]')
    harness=$(printf '%s' "${harness:-$(default_harness "$2")}" | tr '[:upper:]' '[:lower:]')
    [ -n "$model" ] || model=$(default_model "$harness")
    out="$out${out:+,}$name=$harness:$model"
  done
  printf '%s' "$out"
}

# valid_agents LIST CLAUDE_LOGIN (LIST normalized)
valid_agents() {
  local item name rest harness model
  for item in $(printf '%s' "$1" | tr ',' ' '); do
    name=${item%%=*} rest=${item#*=}
    harness=${rest%%:*} model=${rest#*:}
    printf '%s' "$name" | grep -Eq '^[a-z0-9][a-z0-9-]{0,30}$' ||
      { echo "'$name': agent names are lowercase letters, digits and '-' (up to 31)"; return 1; }
    case $harness in
      claude) [ -n "$2" ] || { echo "'$name': Claude Code needs the Claude Code login above (or use $name=opencode)"; return 1; } ;;
      opencode) ;;
      *) echo "'$name': the harness is claude or opencode, not '$harness'"; return 1 ;;
    esac
    printf '%s' "$model" | grep -Eq '^[A-Za-z0-9][A-Za-z0-9._:/@+-]{0,127}$' ||
      { echo "'$name': '$model' isn't a model name (e.g. claude-sonnet-5-5, wuji/glm-5.3)"; return 1; }
  done
}

# Multica's issue prefix: 1-10 letters or digits (Multica stores it in capitals).
valid_prefix() {
  printf '%s' "$1" | tr '[:lower:]' '[:upper:]' | grep -Eq '^[A-Z0-9]{1,10}$' ||
    { echo "1 to 10 letters or digits, e.g. NW"; return 1; }
}
valid_prefix_or_keep() { [ -z "$1" ] || valid_prefix "$1"; }

# Public GitHub repositories to import: comma-separated owner/name, also given as
# github.com/owner/name or https://github.com/owner/name(.git).
repo_slug() {
  local s=${1%/}
  s=${s#https://}; s=${s#http://}; s=${s#github.com/}; s=${s%.git}
  printf '%s' "$s"
}

# normalize_repos LIST: every entry as owner/name.
normalize_repos() {
  local item out='' items
  IFS=, read -ra items <<< "$(printf '%s' "$1" | tr -d '[:space:]')"
  for item in ${items[@]+"${items[@]}"}; do
    [ -n "$item" ] && out="$out${out:+,}$(repo_slug "$item")"
  done
  printf '%s' "$out"
}

# valid_repos LIST (normalized): each is owner/name, and no two share a name in Forgejo.
valid_repos() {
  local item name seen=',' items
  IFS=, read -ra items <<< "$1"
  for item in ${items[@]+"${items[@]}"}; do
    name=${item#*/}
    if ! printf '%s' "$item" | grep -Eq '^[A-Za-z0-9][A-Za-z0-9-]*/[A-Za-z0-9._-]+$' || [ "$name" = . ] || [ "$name" = .. ]; then
      echo "'$item' isn't a GitHub repository: use owner/name or https://github.com/owner/name"; return 1
    fi
    if [ "$name" = starter ]; then
      echo "'$item': $ORG/starter is the starter task's repository; pick another"; return 1
    fi
    case $seen in
      *",$name,"*) echo "'$item': two repositories are named '$name', and $ORG can hold only one"; return 1 ;;
    esac
    seen="$seen$name,"
  done
}

# check_repos LIST: warn about any GitHub doesn't show (missing, or private). Not fatal:
# this machine may be offline now.
check_repos() {
  local item code items
  command -v curl >/dev/null || return 0
  IFS=, read -ra items <<< "$1"
  for item in ${items[@]+"${items[@]}"}; do
    code=$(curl -s -o /dev/null -w '%{http_code}' --max-time 8 "https://github.com/$item" || true)
    case $code in
      200) ;;
      404) warn "GitHub has no public repository $item (a typo, or private?): Forgejo can't import it" ;;
      *) warn "couldn't check https://github.com/$item (no answer from GitHub); importing it is tried anyway" ;;
    esac
  done
}

valid_domain() {
  printf '%s' "$1" | grep -Eq '^([a-z0-9]([a-z0-9-]*[a-z0-9])?\.)+[a-z][a-z0-9-]*[a-z0-9]$' ||
    { echo "a lowercase name such as northworld.internal or northworld.example.com"; return 1; }
}

valid_number() {
  case $1 in "" | *[!0-9]*) echo "a number from 1 to 65535"; return 1 ;; esac
  if [ "$1" -lt 1 ] || [ "$1" -gt 65535 ]; then echo "a number from 1 to 65535"; return 1; fi
}

# The web port: the front door's.
valid_port() {
  valid_number "$1" || return 1
  case $(port_state "$1" front-door) in
    taken) echo "another program on this machine already uses port $1; pick another (e.g. 8080) or stop it"; return 1 ;;
  esac
}

# Git's SSH port: Forgejo's own. Needs WEB_PORT, the web port just chosen.
valid_ssh_port() {
  valid_number "$1" || return 1
  [ "$1" != "$WEB_PORT" ] || { echo "the web port is $WEB_PORT; git over SSH needs a port of its own (e.g. 2222)"; return 1; }
  case $(port_state "$1" forgejo) in
    taken) echo "another program on this machine already uses port $1; pick another (e.g. 2223) or stop it"; return 1 ;;
  esac
}

# ask_valid VAR PROMPT DEFAULT VALIDATOR: ask until VALIDATOR accepts; sets VAR.
ask_valid() {
  local why
  while :; do
    ask "$2" "$3"
    if why=$("$4" "$REPLY"); then printf -v "$1" '%s' "$REPLY"; return 0; fi
    [ "$YES" = 0 ] || die "$2: $why. Fix it in .env, or run ./install.sh without --yes."
    hint "$why"
  done
}

# keep_or_change LABEL OLD NEW: once Northworld has started, some settings are
# fixed (docs/using.md, "Day to day"). Prints the value to use.
keep_or_change() {
  if [ "$STARTED" = 0 ] || [ "$2" = "$3" ]; then printf '%s' "$3"; return 0; fi
  warn "Northworld already started with $1 '$2'. Changing it later isn't handled for you: Forgejo has written it into" >&2
  hint "clone URLs, and the accounts already exist. The clean way is \`just destroy\`, then install again." >&2
  if yesno "Change $1 to '$3' anyway?" n >&2; then printf '%s' "$3"; else printf '%s' "$2"; fi
}

# --- This machine -----------------------------------------------------------------

is_wsl() { grep -qi microsoft /proc/version 2>/dev/null; }
is_mac() { [ "$(uname -s)" = Darwin ]; }

# port_state PORT SERVICE: free, ours (published by Northworld's SERVICE: the
# front door for the web, forgejo for git over SSH), taken, or unknown.
port_state() {
  local rc=0
  command -v curl >/dev/null || { echo unknown; return 0; }
  curl -s --noproxy '*' -o /dev/null --max-time 3 "http://127.0.0.1:$1/" || rc=$?
  if [ "$rc" = 7 ]; then echo free; return 0; fi
  if [ -n "$(docker ps -q --filter label=com.docker.compose.project=northworld \
                         --filter "label=com.docker.compose.service=$2" --filter "publish=$1" 2>/dev/null)" ]; then
    echo ours
  else
    echo taken
  fi
}

check_docker() {
  local v major minor
  if ! command -v docker >/dev/null; then
    bad "Docker isn't installed"
    if is_mac; then hint "Install Docker Desktop: https://www.docker.com/products/docker-desktop/"
    elif is_wsl; then hint "Install Docker Desktop for Windows and turn on its WSL integration: https://docs.docker.com/desktop/wsl/"
    else hint "Install Docker Engine: https://docs.docker.com/engine/install/ (rootless is best: https://docs.docker.com/engine/security/rootless/)"
    fi
    return 0
  fi
  if ! docker info >/dev/null 2>&1; then
    bad "Docker is installed but not running, or you can't use it"
    if is_mac || is_wsl; then hint "Start Docker Desktop and wait until it says it's running."
    else hint "Start it (rootless: systemctl --user start docker; otherwise: sudo systemctl start docker)."
         hint "If it is running, add yourself to the docker group, or use rootless Docker."
    fi
    return 0
  fi
  ok "Docker $(docker version --format '{{.Server.Version}}' 2>/dev/null || echo '') is running"
  v=$(docker compose version --short 2>/dev/null || true)
  v=${v#v}
  major=${v%%.*}; minor=${v#*.}; minor=${minor%%.*}
  case $major$minor in
    "" | *[!0-9]*) bad "Docker Compose isn't installed"; hint "It comes with Docker Desktop; on Linux install docker-compose-plugin 2.30 or later." ;;
    *) if [ "$major" -gt 2 ] || { [ "$major" = 2 ] && [ "$minor" -ge 30 ]; }; then ok "Docker Compose $v"
       else bad "Docker Compose $v is too old; Northworld needs 2.30 or later"; hint "Update Docker Desktop, or docker-compose-plugin on Linux."
       fi ;;
  esac
}

# check_ports WEB SSH: is each of the two ports free (or already Northworld's)?
check_ports() {
  local web=$1 ssh=$2 port svc var eg what
  if [ "$web" = "$ssh" ]; then
    bad "NORTHWORLD_PORT and NORTHWORLD_SSH_PORT are both $web"
    hint "The web and git over SSH need a port each (the default SSH port is 2222)."
    return 0
  fi
  for port in "$web" "$ssh"; do
    if [ "$port" = "$web" ]; then svc=front-door var=NORTHWORLD_PORT eg=8080 what="web port"
    else svc=forgejo var=NORTHWORLD_SSH_PORT eg=2223 what="git SSH port"
    fi
    case $(port_state "$port" "$svc") in
      free) ok "$what $port on 127.0.0.1 is free" ;;
      ours) ok "$what $port is Northworld's (already running)" ;;
      taken) bad "another program already uses port $port (the $what)"; hint "Stop it, or choose another port ($var, e.g. $eg)." ;;
      *) warn "curl isn't installed, so the port and network checks are skipped"; return 0 ;;
    esac
  done
}

# check_machine WEB_PORT SSH_PORT: everything else, once Docker works. Warnings don't stop the install.
check_machine() {
  local port=$1 ssh=$2 low cpus mem gb root avail start rootless=0 host
  cpus=$(docker info --format '{{.NCPU}}' 2>/dev/null || echo 0)
  mem=$(docker info --format '{{.MemTotal}}' 2>/dev/null || echo 0)
  gb=$((mem / 1073741824))
  if [ "$cpus" -ge 4 ] && [ "$mem" -ge 7500000000 ]; then ok "Docker has $cpus CPUs and ${gb} GB of memory"
  else warn "Docker has $cpus CPUs and ${gb} GB of memory; Northworld wants about 4 CPUs and 8 GB"
       if is_mac || is_wsl; then hint "Docker Desktop: Settings → Resources."; fi
  fi
  root=$(docker info --format '{{.DockerRootDir}}' 2>/dev/null || true)
  if [ -n "$root" ] && [ -d "$root" ] && avail=$(df -Pk "$root" 2>/dev/null | awk 'NR == 2 {print $4}') && [ -n "$avail" ]; then
    if [ "$avail" -ge 15000000 ]; then ok "$((avail / 1048576)) GB free for Docker"
    else warn "only $((avail / 1048576)) GB free for Docker; images and agents need about 15 GB"
    fi
  fi
  if docker info 2>&1 >/dev/null | grep -qiE 'no (cpu|memory|pids).*(support|limit)'; then
    warn "Docker can't limit containers' CPU or memory, so the Rookery can't limit agents"
    hint "Turn on cgroup v2 delegation: https://rootlesscontaine.rs/getting-started/common/cgroup2/"
  fi
  if docker info --format '{{range .SecurityOptions}}{{.}} {{end}}' 2>/dev/null | grep -q rootless; then
    rootless=1
    ok "rootless Docker: root inside an agent is an unprivileged user here"
    start=$(cat /proc/sys/net/ipv4/ip_unprivileged_port_start 2>/dev/null || echo 0)
    low=$port; [ "$ssh" -ge "$low" ] || low=$ssh
    if [ "$low" -lt "$start" ]; then
      warn "rootless Docker can't open port $low until you allow ports from $low once:"
      hint "echo net.ipv4.ip_unprivileged_port_start=$low | sudo tee /etc/sysctl.d/90-northworld.conf && sudo sysctl --system"
      if [ "$YES" = 0 ] && [ -n "$SUDO" ] && yesno "Run that now (uses sudo)?" y; then
        echo "net.ipv4.ip_unprivileged_port_start=$low" | $SUDO tee /etc/sysctl.d/90-northworld.conf >/dev/null &&
          $SUDO sysctl --system >/dev/null && ok "port $low allowed"
      fi
    fi
  elif ! is_mac && ! is_wsl; then
    hint "Docker isn't rootless; root inside an agent would be close to root here. Rootless is safer:"
    hint "https://docs.docker.com/engine/security/rootless/"
  fi
  ROOTLESS=$rootless
  check_ports "$port" "$ssh"
  # The first start builds the Rookery and wuji from git.
  if command -v curl >/dev/null; then
    for host in $(docker compose config 2>/dev/null | sed -n 's|^ *context: \(https*://[^/ ]*\).*|\1|p' | sort -u); do
      if curl -s -o /dev/null --max-time 8 "$host/"; then ok "can reach $host (the first start builds the Rookery and wuji from there)"
      else warn "can't reach $host, and the first start builds the Rookery and wuji from there"
           hint "Check this machine's internet access (a proxy or firewall?), then run ./install.sh again."
      fi
    done
  fi
}

# --- Names -------------------------------------------------------------------------

in_hosts_file() { grep -Eq "^[^#]*[[:space:]]$1([[:space:]]|\$)" "$HOSTS_FILE" 2>/dev/null; }

# resolves_here NAME: does NAME already lead to this machine (hosts file or DNS)?
resolves_here() {
  local ip=''
  if command -v getent >/dev/null; then ip=$(getent hosts "$1" 2>/dev/null | awk '{print $1; exit}') || true
  elif command -v dscacheutil >/dev/null; then ip=$(dscacheutil -q host -a name "$1" 2>/dev/null | awk '/^ip(v6)?_address:/ {print $2; exit}') || true
  fi
  case $ip in 127.* | ::1) return 0 ;; esac
  return 1
}

names_step() {
  local lines missing domain
  domain=$(setting NORTHWORLD_DOMAIN northworld.internal)
  lines=$(docker compose run --rm --no-deps setup hosts | grep -v '^#') || die "couldn't list Northworld's names (docker compose run setup hosts)"
  missing=$(printf '%s\n' "$lines" | while read -r ip name; do
    [ -n "${name:-}" ] || continue
    in_hosts_file "$name" || resolves_here "$name" || echo "$ip $name"
  done)
  if [ -z "$missing" ]; then ok "all $(printf '%s\n' "$lines" | grep -c .) names lead to this machine"; return 0; fi

  case $domain in
    *.internal | *.local | *.localhost | *.test | *.lan | *.home.arpa) ;;
    *) say "  For $domain, one DNS record does this for everyone: *.$domain and $domain → 127.0.0.1."
       say "  Until it exists, the hosts file can do it on this machine." ;;
  esac
  say "  These lines point Northworld's names at this machine:"
  printf '%s\n' "$missing" | sed 's/^/      /'
  if is_wsl; then
    say "  On Windows, your browser reads Windows' own hosts file. Add the lines to"
    say "  C:\\Windows\\System32\\drivers\\etc\\hosts (open Notepad as administrator)."
    [ "$YES" = 1 ] || ask "Press Enter when that's done" ""
  fi
  if yesno "Add them to $HOSTS_FILE now? (asks for your password: sudo)" y; then
    # shellcheck disable=SC2086 # SUDO is a command, or empty
    printf '\n# Northworld\n%s\n' "$missing" | $SUDO tee -a "$HOSTS_FILE" >/dev/null || die "couldn't write $HOSTS_FILE"
    ok "added them to $HOSTS_FILE"
  else
    warn "skipped: until the names lead here, the addresses below won't open"
  fi
}

# --- Start and wait ------------------------------------------------------------------

# Show each service that failed, with the end of its log.
diagnose() {
  local svc state code
  docker compose ps -a --format '{{.Service}} {{.State}} {{.ExitCode}}' 2>/dev/null | while read -r svc state code; do
    case $state in
      exited | dead) [ "$code" != 0 ] || continue ;;
      restarting) ;;
      *) continue ;;
    esac
    printf '\n  %s%s%s stopped (exit %s). The end of its log:\n' "$B" "$svc" "$N" "$code"
    docker compose logs --no-log-prefix --tail 15 "$svc" 2>&1 | sed 's/^/    /'
  done
  say ""
  say "  Fix the problem, then run ./install.sh again: it keeps everything already done."
  say "  More: just ps, just logs <service>, and docs/install.md."
}

# Multica sends no email: it prints each sign-in code to multica-api's logs.
# When multica-init is waiting for one (its last line says it asked), hand it
# the newest code from those logs, as `just bootstrap` does. A stale code makes
# multica-init ask again, and the fresh code is handed over on the next pass.
LAST_CODE=''
hand_over_code() {
  local last code
  last=$(docker compose logs --no-log-prefix --tail 1 multica-init 2>/dev/null || true)
  case $last in *"sign-in code for "*" requested"*) ;; *) return 0 ;; esac
  code=$(docker compose logs --no-log-prefix multica-api 2>/dev/null | grep -a 'Verification code for' | tail -n 1 |
         sed -nE 's/.*Verification code for [^:]*: ([0-9]{6}).*/\1/p' || true)
  if [ -z "$code" ] || [ "$code" = "$LAST_CODE" ]; then return 0; fi
  if docker compose run --rm --no-deps setup signin-code "$code" >/dev/null 2>&1; then
    LAST_CODE=$code
    ok "handed multica-init the sign-in code Multica printed to its logs"
  fi
}

start_step() {
  local pid rc=0
  docker compose config -q || die ".env has a problem (above). Fix it, then run ./install.sh again."
  [ "$STARTED" = 1 ] || say "  The first start downloads and builds images. Allow 5–10 minutes."
  # On a first start, `up` waits for multica-init, and multica-init waits for its
  # sign-in code; so hand codes over while `up` runs.
  docker compose up -d &
  pid=$!
  while kill -0 "$pid" 2>/dev/null; do
    hand_over_code
    sleep "$POLL"
  done
  wait "$pid" || rc=$?
  if [ "$rc" != 0 ]; then
    diagnose
    die "Northworld didn't start."
  fi
  ok "the services are up"
}

# setup_notes SINCE: what forgejo-init and multica-init did with your GitHub
# repositories and the issue prefix this start, and what they couldn't do (a
# repository that didn't import, a prefix Multica refused). Neither stops
# Northworld; the next start tries again.
setup_notes() {
  local line
  docker compose logs --no-log-prefix --since "$1" forgejo-init multica-init 2>/dev/null |
    grep -a -E '^(forgejo|multica)-init: (imported|added|issue prefix|couldn.t|skipped) ' | while IFS= read -r line; do
      line=${line#*-init: }
      case $line in couldn* | skipped*) warn "$line" ;; *) ok "$line" ;; esac
    done || true
}

web_step() {
  local domain=$1 port=$2 suffix=$3 code='' i=0
  command -v curl >/dev/null || { warn "curl isn't installed: open http://$domain$suffix yourself"; return 0; }
  while [ "$i" -lt 30 ]; do
    code=$(curl -s --noproxy '*' -o /dev/null -w '%{http_code}' --max-time 5 --resolve "$domain:$port:127.0.0.1" "http://$domain:$port/" || true)
    [ "$code" = 200 ] && break
    sleep 2; i=$((i + 1))
  done
  if [ "$code" != 200 ]; then bad "the front door isn't answering on 127.0.0.1:$port"; diagnose; return 0; fi
  ok "the front door answers on 127.0.0.1:$port"
  if curl -s --noproxy '*' -o /dev/null --max-time 5 "http://$domain$suffix/"; then ok "http://$domain$suffix opens from this machine"
  else warn "http://$domain$suffix doesn't open by name yet; see step 3"
  fi
}

# ssh_step PORT: Forgejo's SSH server greets on 127.0.0.1:PORT.
ssh_step() {
  local port=$1 line='' i=0
  while [ "$i" -lt 15 ]; do
    line=$( (exec 3<>"/dev/tcp/127.0.0.1/$port" && IFS= read -r -t 5 l <&3 && printf '%s' "$l") 2>/dev/null || true)
    case $line in SSH-*) ok "git over SSH answers on 127.0.0.1:$port"; return 0 ;; esac
    sleep 2; i=$((i + 1))
  done
  bad "git over SSH isn't answering on 127.0.0.1:$port"
  hint "Forgejo serves it: just ps, and just logs forgejo"
}

agents_step() {
  local since=$1 seen=0 waited=0 state code out n
  say "  The Rookery builds the agent image first: a few more minutes on the first start."
  say "  You can already open Northworld in your browser. Ctrl-C stops waiting, not Northworld."
  while :; do
    state='' code=''
    read -r state code <<EOF || true
$(docker compose ps -a --format '{{.State}} {{.ExitCode}}' agents-init 2>/dev/null)
EOF
    out=$(docker compose logs --no-log-prefix --since "$since" agents-init 2>/dev/null | grep . || true)
    n=$(printf '%s\n' "$out" | grep -c . || true)
    if [ "$n" -gt "$seen" ]; then
      printf '%s\n' "$out" | tail -n +"$((seen + 1))" | sed 's/^agents-init: /  · /'
      seen=$n
    fi
    case $state in
      exited) if [ "$code" = 0 ]; then ok "the starting agents are ready"; return 0; fi
              bad "setting up the starting agents failed: their pages in the Rookery show which step (Repair redoes it)"
              diagnose; return 0 ;;
    esac
    if [ "$waited" -ge "$WAIT" ]; then
      warn "still working after $((WAIT / 60)) minutes; follow it with: just logs agents-init"
      return 0
    fi
    sleep "$POLL"; waited=$((waited + POLL))
  done
}

open_browser() {
  if is_mac; then open "$1"
  elif is_wsl && command -v wslview >/dev/null; then wslview "$1"
  elif is_wsl; then cmd.exe /c start "$1" 2>/dev/null
  elif command -v xdg-open >/dev/null; then xdg-open "$1" >/dev/null 2>&1
  else return 1
  fi
}

# --- The steps ---------------------------------------------------------------------------

settings_step() {
  local user email pw pw2 claude ollama agents prefix repos domain port ssh_port def why pwnote
  ORG=$(setting NORTHWORLD_ORG northworld)

  say "  Enter keeps the value in [brackets]. Everything here ends up in .env, which only you can read."
  say ""
  say "  ${B}You${N}: your account in Forgejo (an admin), and your sign-in to Multica."
  def=$(setting NORTHWORLD_USER owner)
  if [ "$def" = owner ] && [ "$STARTED" = 0 ]; then
    user=$(id -un 2>/dev/null | tr '[:upper:]' '[:lower:]' | tr -cd 'a-z0-9_.-')
    if valid_user "$user" >/dev/null; then def=$user; fi
  fi
  ask_valid user "Username" "$def" valid_user
  user=$(keep_or_change username "$(setting NORTHWORLD_USER owner)" "$user") || exit 1

  def=$(setting NORTHWORLD_EMAIL owner@northworld.internal)
  if [ "$def" = owner@northworld.internal ] && [ "$STARTED" = 0 ]; then
    email=$(git config user.email 2>/dev/null || true)
    if valid_email "$email" >/dev/null; then def=$email; fi
  fi
  hint "Any address works: Multica sends no mail. Its sign-in codes stay on this machine (just show prints the newest)."
  ask_valid email "Email" "$def" valid_email

  pw=$(setting NORTHWORLD_PASSWORD '')
  while [ "$YES" = 0 ]; do
    if [ -n "$pw" ]; then ask_secret "Password (Enter keeps the current one)"
    else ask_secret "Password, 8 characters or more (Enter: generate one)"
    fi
    [ -n "$REPLY" ] || break
    if ! why=$(valid_password "$REPLY"); then hint "$why"; continue; fi
    pw2=$REPLY
    ask_secret "The same password again"
    if [ "$REPLY" = "$pw2" ]; then pw=$pw2; break; fi
    hint "they don't match; once more"
  done
  why=$(valid_password "$pw") || die "NORTHWORLD_PASSWORD: $why"

  say ""
  say "  ${B}Models${N}: agents need at least one."
  hint "Claude Code: run \`claude setup-token\` (any machine with Claude Code) and paste the token."
  hint "Ollama Cloud: an API key from https://ollama.com/settings/keys, for OpenCode."
  claude=$(setting CLAUDE_CODE_OAUTH_TOKEN '')
  ollama=$(setting OLLAMA_API_KEY '')
  while :; do
    if [ "$YES" = 0 ]; then
      if [ -n "$claude" ]; then ask_secret "Claude Code login (set; Enter keeps it, - removes it)"
      else ask_secret "Claude Code login (Enter: none)"
      fi
      case $REPLY in "") ;; -) claude='' ;; *)
        if why=$(valid_key "$REPLY"); then claude=$REPLY
          case $claude in sk-ant-*) ;; *) warn "that doesn't look like a \`claude setup-token\` login (sk-ant-oat…); using it anyway" ;; esac
        else hint "$why"; continue
        fi ;;
      esac
      if [ -n "$ollama" ]; then ask_secret "Ollama Cloud key (set; Enter keeps it, - removes it)"
      else ask_secret "Ollama Cloud key (Enter: none)"
      fi
      case $REPLY in "") ;; -) ollama='' ;; *)
        if why=$(valid_key "$REPLY"); then ollama=$REPLY; else hint "$why"; continue; fi ;;
      esac
    fi
    why=$(valid_key "$claude") || die "CLAUDE_CODE_OAUTH_TOKEN: $why"
    why=$(valid_key "$ollama") || die "OLLAMA_API_KEY: $why"
    [ -z "$claude$ollama" ] || break
    [ "$YES" = 0 ] || die "No model key: set CLAUDE_CODE_OAUTH_TOKEN or OLLAMA_API_KEY in .env."
    hint "Northworld needs at least one of the two."
  done

  say ""
  say "  ${B}Agents${N} to add on the first start (more later, here or in the Rookery). 'none' for none."
  hint "Each is name=harness:model. Harnesses: claude (Claude Code), opencode (OpenCode). Models by their own"
  hint "names, e.g. claude-sonnet-5-5, claude-opus-5-5, wuji/glm-5.3. A name alone gets $(default_harness "$claude"):$(default_model "$(default_harness "$claude")")."
  while :; do
    ask "Starting agents, comma-separated" "$(normalize_agents "$(setting NORTHWORLD_AGENTS richard)" "$claude")"
    agents=$(printf '%s' "$REPLY" | tr -d ' ')
    case $agents in none | NONE | None) agents='' ;; esac
    agents=$(normalize_agents "$agents" "$claude")
    why=$(valid_agents "$agents" "$claude") && break
    [ "$YES" = 0 ] || die "NORTHWORLD_AGENTS: $why"
    hint "$why"
  done

  say ""
  say "  ${B}Work${N}: how issues are numbered in Multica, and GitHub repositories to bring in."
  # Empty in a .env from before this setting: then the workspace keeps the prefix it has.
  def=$(setting NORTHWORLD_ISSUE_PREFIX '' | tr '[:lower:]' '[:upper:]')
  if [ -z "$def" ] && [ "$STARTED" = 1 ]; then
    hint "Northworld started before this setting existed, so Multica kept the prefix it picked (NORT, unless"
    hint "you changed it there). Enter keeps that; a prefix here replaces it."
    ask_valid prefix "Multica issue prefix (Enter: keep it)" "" valid_prefix_or_keep
  else
    ask_valid prefix "Multica issue prefix" "${def:-NW}" valid_prefix
  fi
  prefix=$(printf '%s' "$prefix" | tr '[:lower:]' '[:upper:]')
  if [ "$STARTED" = 1 ] && [ -n "$prefix" ] && [ "$prefix" != "$def" ]; then
    hint "Multica renames every existing issue to $prefix-<number>; links with the old names stop working."
  fi
  hint "Public GitHub repositories (owner/name or their URL), comma-separated, 'none' for none. Each is copied"
  hint "once into $ORG as a private repository the agents can work in, and listed in the Multica workspace."
  while :; do
    ask "GitHub repositories" "$(normalize_repos "$(setting NORTHWORLD_REPOS '')")"
    repos=$REPLY
    case $repos in none | NONE | None) repos='' ;; esac
    repos=$(normalize_repos "$repos")
    why=$(valid_repos "$repos") && break
    [ "$YES" = 0 ] || die "NORTHWORLD_REPOS: $why"
    hint "$why"
  done
  check_repos "$repos"

  say ""
  say "  ${B}Addresses${N}: every web page is at <service>.<domain> on one port, and git over SSH on a second"
  say "  port. Both are on this machine only."
  hint "Keep northworld.internal and this wizard adds the names to your hosts file. Or use a domain of"
  hint "your own with a wildcard DNS record pointing at 127.0.0.1."
  ask_valid domain "Domain" "$(setting NORTHWORLD_DOMAIN northworld.internal)" valid_domain
  domain=$(keep_or_change domain "$(setting NORTHWORLD_DOMAIN northworld.internal)" "$domain") || exit 1
  def=$(setting NORTHWORLD_PORT 80)
  if [ "$(port_state "$def" front-door)" = taken ]; then
    warn "port $def is in use by another program on this machine"
    [ "$def" != 80 ] || def=8080
  fi
  ask_valid port "Web port" "$def" valid_port
  port=$(keep_or_change port "$(setting NORTHWORLD_PORT 80)" "$port") || exit 1
  WEB_PORT=$port
  def=$(setting NORTHWORLD_SSH_PORT 2222)
  if [ "$(port_state "$def" forgejo)" = taken ]; then
    warn "port $def is in use by another program on this machine"
    [ "$def" != 2222 ] || def=2223
  fi
  ask_valid ssh_port "Git SSH port" "$def" valid_ssh_port
  if [ "$STARTED" = 1 ] && [ "$ssh_port" != "$(setting NORTHWORLD_SSH_PORT 2222)" ]; then
    hint "Clones that use the old port need it changed once: git remote set-url (docs/using.md, \"Day to day\")."
  fi

  SUFFIX=''; [ "$port" = 80 ] || SUFFIX=":$port"
  if [ -n "$pw" ]; then pwnote="set"; elif [ "$STARTED" = 1 ]; then pwnote="the generated one (just show)"
  else pwnote="generated on the first start (just show prints it)"; fi
  say ""
  say "  ${B}Ready${N}:"
  say "    You        $user <$email>, password $pwnote"
  say "    Models     Claude Code login: $([ -n "$claude" ] && echo set || echo none); Ollama Cloud key: $([ -n "$ollama" ] && echo set || echo none)"
  say "    Agents     $(printf '%s' "${agents:-none}" | sed 's/,/, /g')"
  say "    Multica    issues $([ -n "$prefix" ] && echo "$prefix-1, $prefix-2, ..." || echo "keep their prefix")"
  say "    GitHub     $(printf '%s' "${repos:-none}" | sed 's/,/, /g') (copied into $ORG)"
  say "    Northworld http://$domain$SUFFIX, git over SSH on port $ssh_port (127.0.0.1 only)"
  yesno "Save this to .env and start?" y || die "Nothing saved."

  if [ ! -f "$ENV_FILE" ]; then cp .env.example "$ENV_FILE"; fi
  chmod 600 "$ENV_FILE"
  env_set NORTHWORLD_USER "$user"
  env_set NORTHWORLD_EMAIL "$email"
  env_set NORTHWORLD_PASSWORD "$pw"
  env_set CLAUDE_CODE_OAUTH_TOKEN "$claude"
  env_set OLLAMA_API_KEY "$ollama"
  env_set NORTHWORLD_AGENTS "$agents"
  env_set NORTHWORLD_ISSUE_PREFIX "$prefix"
  env_set NORTHWORLD_REPOS "$repos"
  # Leave the commented defaults alone unless they change.
  if [ "$domain" != "$(env_get NORTHWORLD_DOMAIN || true)" ] && [ "$domain$(env_get NORTHWORLD_DOMAIN)" != northworld.internal ]; then
    env_set NORTHWORLD_DOMAIN "$domain"
  fi
  if [ "$port" != "$(env_get NORTHWORLD_PORT)" ] && [ "$port$(env_get NORTHWORLD_PORT)" != 80 ]; then
    env_set NORTHWORLD_PORT "$port"
  fi
  if [ "$ssh_port" != "$(env_get NORTHWORLD_SSH_PORT)" ] && [ "$ssh_port$(env_get NORTHWORLD_SSH_PORT)" != 2222 ]; then
    env_set NORTHWORLD_SSH_PORT "$ssh_port"
  fi
  if [ "$ROOTLESS" = 1 ] && [ -z "$(env_get DOCKER_SOCKET)" ]; then
    local sock
    sock=${DOCKER_HOST:-$(docker context inspect --format '{{.Endpoints.docker.Host}}' 2>/dev/null || true)}
    sock=${sock#unix://}
    case $sock in /*.sock) [ "$sock" = /var/run/docker.sock ] || { env_set DOCKER_SOCKET "$sock"; ok "the Rookery will use rootless Docker's socket, $sock"; } ;; esac
  fi
  ok "saved .env"
  DOMAIN=$domain PORT=$port SSH_PORT=$ssh_port USER_NAME=$user EMAIL=$email AGENTS=$agents REPOS=$repos
}

finish() {
  local first=${AGENTS%%,*} display link
  first=${first%%=*}
  display=$(printf '%s' "${first:0:1}" | tr '[:lower:]' '[:upper:]')${first:1}
  docker compose run --rm --no-deps setup show | sed '/^If these names/d'
  link=$(docker compose run --rm --no-deps setup signin-link 2>/dev/null || true)
  say "${B}Next${N}"
  say "  0. Open the sign-in link above once in your browser (or Sign in on the home page, with your"
  say "     password). From then on the home page's links open Forgejo, Multica, the Rookery and MLflow"
  say "     signed in as you."
  if [ -n "$first" ]; then
    say "  ${B}First task${N}: $display has an issue in Multica to fix a typo in $ORG/starter. Its pull request"
    say "     appears here in a few minutes; approve it and merge it:"
    say "       http://git.$DOMAIN$SUFFIX/$ORG/starter/pulls"
  fi
  if [ -n "$REPOS" ]; then
    say "  Your GitHub repositories are in $ORG (and in Multica's repository list):"
    printf '%s\n' "$REPOS" | tr ',' '\n' | sed "s|.*/|       http://git.$DOMAIN$SUFFIX/$ORG/|"
  fi
  say "  1. Forgejo (http://git.$DOMAIN$SUFFIX, where you are $USER_NAME): create a repository in $ORG, and push to it:"
  say "       git push http://git.$DOMAIN$SUFFIX/$ORG/<repo>.git main"
  say "     Or over SSH: add your public key in Forgejo (Settings → SSH / GPG keys), then use the URL"
  say "     Forgejo shows, ssh://git@git.$DOMAIN:$SSH_PORT/$ORG/<repo>.git"
  say "  2. Multica (http://multica.$DOMAIN$SUFFIX): open the Northworld workspace. Not signed in? Use $EMAIL,"
  say "     ask for a code on the login page, then \`just show\` prints it."
  if [ -n "$first" ]; then
    say "  3. Write an issue that names the repository's URL, and assign it to $display."
    say "     The pull request appears in Forgejo for you to review and merge."
    say "     More agents: Add agent in the Rookery (http://rookery.$DOMAIN$SUFFIX) does every step for you."
  else
    say "  3. Add an agent in the Rookery (http://rookery.$DOMAIN$SUFFIX): Add agent creates its container, puts it"
    say "     in Forgejo's agents team and makes it a Multica agent of the same name. When its page says"
    say "     \"Set up\", assign it an issue in Multica. A step failed? Fix the cause and press Repair there."
  fi
  say ""
  say "  Change a setting: ./install.sh again. Day to day: just (docs/using.md, \"Day to day\")."
  # The sign-in link signs this browser in, then lands on the home page.
  if [ "$YES" = 0 ] && [ -t 0 ] && yesno "Open http://$DOMAIN$SUFFIX now, signed in?" y; then
    open_browser "${link:-http://$DOMAIN$SUFFIX/}" || say "  Open ${link:-http://$DOMAIN$SUFFIX} in your browser."
  fi
}

usage() { sed -n '2,/^set -euo/p' "$0" | sed '$d; s/^# \{0,1\}//'; }

main() {
  local cmd=install since
  for a in "$@"; do
    case $a in
      -y | --yes) YES=1 ;;
      check | hosts | install) cmd=$a ;;
      -h | --help | help) usage; exit 0 ;;
      *) usage >&2; exit 2 ;;
    esac
  done
  [ -f compose.yaml ] || die "compose.yaml isn't next to install.sh"
  # The scripts and configs compose.yaml mounts (its `configs:`): Docker would
  # otherwise fail on the first start with a confusing mount error.
  local f
  while read -r f; do
    [ -f "$f" ] || die "$f isn't here: Northworld needs the whole repository, not only compose.yaml"
  done < <(sed -n 's|^ *file: \./||p' compose.yaml)
  ROOTLESS=0
  STARTED=0

  case $cmd in
    hosts)
      check_docker; [ "$FAILURES" = 0 ] || exit 1
      names_step; exit 0 ;;
    check)
      step "Checking this machine"
      check_docker
      [ "$FAILURES" = 0 ] && check_machine "$(setting NORTHWORLD_PORT 80)" "$(setting NORTHWORLD_SSH_PORT 2222)"
      [ "$FAILURES" = 0 ] || die "$FAILURES problem(s) above need fixing."
      say ""; ok "ready for Northworld"; exit 0 ;;
  esac

  say "${B}Northworld${N}: coding agents with controlled ingress and egress, on this machine."
  step "Checking this machine"
  check_docker
  [ "$FAILURES" = 0 ] || die "Fix the problem above, then run ./install.sh again."
  if docker volume inspect northworld_secrets >/dev/null 2>&1; then STARTED=1; fi
  check_machine "$(setting NORTHWORLD_PORT 80)" "$(setting NORTHWORLD_SSH_PORT 2222)"
  if [ "$FAILURES" != 0 ]; then
    [ "$YES" = 0 ] || die "Fix the problem above, then run ./install.sh again."
    say "  (You can pick other ports in a moment.)"
    FAILURES=0
  fi

  step "Your settings"
  settings_step

  step "Pointing the names at this machine"
  names_step

  step "Starting Northworld"
  since=$(date -u +%Y-%m-%dT%H:%M:%SZ)
  start_step
  setup_notes "$since"

  step "Checking the front door and git over SSH"
  web_step "$DOMAIN" "$PORT" "$SUFFIX"
  ssh_step "$SSH_PORT"

  if [ -n "$AGENTS" ]; then
    step "Waiting for the starting agents ($(printf '%s' "$AGENTS" | sed 's/=[^,]*//g; s/,/, /g'))"
    agents_step "$since"
  fi

  say ""
  if [ "$FAILURES" = 0 ]; then say "${G}${B}Northworld is ready.${N}"; else say "${Y}${B}Northworld is up, with the problem(s) above.${N}"; fi
  finish
}

main "$@"
