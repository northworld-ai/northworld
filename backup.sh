#!/usr/bin/env bash
# SPDX-License-Identifier: AGPL-3.0-only
# Back up Northworld to one .tar.gz file, and recover it from one.
#
#   ./backup.sh backup [FILE]          (also: just backup [FILE])
#   ./backup.sh recover FILE [--yes]   (also: just recover FILE)
#
# A backup holds everything Northworld keeps: .env, and every Docker volume of
# the compose project (the secrets, Forgejo's repositories, Multica's database
# and uploads, MLflow's traces, wuji's tokens, the Rookery's record of its
# agents) and of its agents (each agent's home). It holds no images, which the
# next start builds or pulls again, and nothing an agent installed outside its
# home: after recovering, the Rookery gives each agent a new container, with
# its home, when Northworld starts.
#
# Backing up stops Northworld while the volumes are read (`just stop`), so the
# databases are copied at rest, and starts it again afterwards if it was
# running. Recovering replaces all of Northworld's data on this Docker with
# the backup's, and leaves Northworld stopped: `just up` starts it.
#
# The file holds every secret Northworld has (.env, and the tokens and
# passwords setup made), so it is made readable by you alone. Keep it like .env.
#
# The volumes are read and written by a container of NW_BACKUP_IMAGE (GNU tar,
# as root, with each file's numeric owner kept), with no network.
#
# Runs on macOS, Linux and WSL, with bash 3.2 or later. Needs Docker and tar;
# `just stop` stops a running Northworld, so that needs just.
set -euo pipefail
umask 077

CALLER_DIR=$PWD
cd "$(dirname "$0")"

PROJECT=northworld                # compose.yaml's name: its volumes carry it
AGENTS_NETWORK=northworld-agents  # the Rookery's agents for this Northworld are on it
IMAGE=${NW_BACKUP_IMAGE:-python:3.12-slim}
FORMAT='northworld-backup 1'      # the manifest's first line

if [ -t 1 ] && [ -z "${NO_COLOR:-}" ]; then
  G=$'\033[32m' Y=$'\033[33m' R=$'\033[31m' N=$'\033[0m'
else
  G='' Y='' R='' N=''
fi
say()  { printf '%s\n' "$*"; }
ok()   { printf '%s✓%s %s\n' "$G" "$N" "$*"; }
warn() { printf '%s!%s %s\n' "$Y" "$N" "$*"; }
die()  { printf '%s✗ %s%s\n' "$R" "$*" "$N" >&2; exit 1; }

usage() {
  say "Usage: ./backup.sh backup [FILE]         back up Northworld to FILE (.tar.gz)"
  say "       ./backup.sh recover FILE [--yes]  replace Northworld's data with FILE's"
}

# A path given on the command line, relative to where it was run.
absolute() { case $1 in /*) printf '%s' "$1" ;; *) printf '%s/%s' "$CALLER_DIR" "$1" ;; esac; }

# --- What Northworld keeps ---------------------------------------------------------

agent_filter=(--filter label=agenthost.managed=true --filter "network=$AGENTS_NETWORK")

# Northworld's agents: the Rookery's containers on Northworld's agents' network
# (another Rookery on this Docker has its own), stopped ones included.
agent_containers() { docker ps -aq "${agent_filter[@]}"; }

# The named volumes the containers IDS... mount, one per line.
mounted_volumes() {
  [ $# -gt 0 ] || return 0
  docker inspect --format '{{range .Mounts}}{{if eq .Type "volume"}}{{.Name}}{{println}}{{end}}{{end}}' "$@"
}

# Every volume Northworld keeps data in, one per line: the compose project's,
# and its agents' (their homes): the ones its agents mount, and any other
# Rookery volume (an agent's whose container is gone, as after recovering)
# except those another Rookery's agents mount.
northworld_volumes() {
  local ours others
  ours=$(agent_containers)
  others=$(docker ps -aq --filter label=agenthost.managed=true | grep -vxF "$ours" || true)
  {
    docker volume ls -q --filter "label=com.docker.compose.project=$PROJECT"
    # shellcheck disable=SC2086  # one id per word
    mounted_volumes $ours
    docker volume ls -q --filter label=agenthost.managed=true
  } | grep -v '^$' | sort -u | {
    # shellcheck disable=SC2086
    grep -vxF "$(mounted_volumes $others)" || true
  }
}

# Any of Northworld runs: a service, or an agent.
running() {
  [ -n "$(docker compose ps -q)" ] || [ -n "$(docker ps -q "${agent_filter[@]}")" ]
}

stop_northworld() {
  command -v just >/dev/null || die "Northworld is running; stop it first with just stop (this needs just to do it)."
  say "Stopping Northworld, so its data is copied at rest..."
  just stop || die "Northworld didn't stop (above)."
}

docker_answers() {
  docker info >/dev/null 2>&1 || die "Docker doesn't answer. Start Docker (or Docker Desktop) and try again."
}

valid_volume() { printf '%s' "$1" | grep -Eq '^[A-Za-z0-9][A-Za-z0-9_.-]*$'; }

# --- Backing up ----------------------------------------------------------------------

out='' staging='' restart=0 done_ok=0
backup_cleanup() {
  [ -z "$staging" ] || rm -rf "$staging"
  [ "$done_ok" = 1 ] || [ -z "$out" ] || rm -f "$out.partial"
  if [ "$restart" = 1 ]; then
    say "Starting Northworld again..."
    docker compose up -d || warn "Northworld didn't start again; start it with: just up"
  fi
}

backup() {
  [ $# -le 1 ] || { usage >&2; exit 2; }
  if [ -n "${1:-}" ]; then out=$(absolute "$1")
  else out=$CALLER_DIR/northworld-backup-$(date -u +%Y%m%d-%H%M%S).tar.gz; fi
  [ ! -e "$out" ] || die "$out already exists. Name another file, or move that one away."
  [ -d "$(dirname "$out")" ] || die "There is no folder $(dirname "$out")."
  docker_answers

  trap backup_cleanup EXIT
  trap 'exit 130' INT TERM
  if running; then
    restart=1  # also when it stops only partway
    stop_northworld
  fi

  local vols v n=0 mounts=()
  vols=$(northworld_volumes)
  [ -n "$vols" ] || die "Northworld has no data on this Docker: nothing to back up."

  # What the archive holds, under northworld-backup/: manifest, dotenv (.env),
  # labels/<volume> (its Docker labels, key=value per line) and volumes/<volume>/.
  # All but the volumes is made here, and goes into the container on its stdin.
  staging=$(mktemp -d)
  local top=$staging/northworld-backup labels
  mkdir -p "$top/labels"
  {
    say "$FORMAT"
    say "created $(date -u +%Y-%m-%dT%H:%M:%SZ)"
    [ ! -f .env ] || say dotenv
    for v in $vols; do say "volume $v"; done
  } > "$top/manifest"
  [ ! -f .env ] || cp .env "$top/dotenv"
  for v in $vols; do
    valid_volume "$v" || die "Unexpected volume name '$v'."
    labels=$(docker volume inspect --format '{{range $k, $v := .Labels}}{{$k}}={{$v}}{{println}}{{end}}' "$v") ||
      die "Couldn't read the volume $v."
    printf '%s\n' "$labels" | grep -v '^$' > "$top/labels/$v" || true
    mounts+=(-v "$v:/nw/northworld-backup/volumes/$v:ro")
    n=$((n + 1))
  done

  say "Backing up$([ ! -f .env ] || printf ' .env and') $n volumes..."
  (cd "$staging" && tar -cf - northworld-backup) |
    docker run --rm -i --network none -w /nw "${mounts[@]}" "$IMAGE" \
      sh -c 'tar --no-same-owner -xf - && tar --numeric-owner -czf - northworld-backup' > "$out.partial" ||
    die "The backup failed (above); no file was written."
  tar -tzf "$out.partial" northworld-backup/manifest >/dev/null 2>&1 ||
    die "The backup file doesn't read back; no file was written."
  mv "$out.partial" "$out"
  done_ok=1
  ok "Backed up Northworld to $out ($(du -h "$out" | cut -f1 | tr -d ' ')):$([ ! -f .env ] || printf ' .env and') $n volumes."
  say "  It holds every secret Northworld has; keep it like .env."
  say "  Recover with: just recover $out"
}

# --- Recovering ----------------------------------------------------------------------

info=''
recover_cleanup() { [ -z "$info" ] || rm -rf "$info"; }

recover() {
  local file='' yes=0 a
  for a in "$@"; do
    case $a in
      --yes | -y) yes=1 ;;
      -*) usage >&2; exit 2 ;;
      *) [ -z "$file" ] || { usage >&2; exit 2; }; file=$(absolute "$a") ;;
    esac
  done
  [ -n "$file" ] || { usage >&2; exit 2; }
  [ -f "$file" ] || die "There is no file $file."

  trap recover_cleanup EXIT
  trap 'exit 130' INT TERM
  # Everything but the volumes: the manifest, the labels and .env.
  info=$(mktemp -d)
  local top=$info/northworld-backup
  if ! tar -xzf "$file" -C "$info" --exclude northworld-backup/volumes >/dev/null 2>&1 ||
     ! [ -f "$top/manifest" ] || [ "$(head -n 1 "$top/manifest")" != "$FORMAT" ]; then
    die "$file isn't a Northworld backup (one that just backup makes)."
  fi

  local created vols v dotenv=0 n=0
  created=$(sed -n 's/^created //p' "$top/manifest")
  vols=$(sed -n 's/^volume //p' "$top/manifest")
  grep -qx dotenv "$top/manifest" && dotenv=1
  [ -n "$vols" ] || die "$file holds no volumes."
  for v in $vols; do
    if ! valid_volume "$v" || ! [ -f "$top/labels/$v" ]; then die "$file is damaged: volume '$v'."; fi
    n=$((n + 1))
  done
  [ "$dotenv" = 0 ] || [ -f "$top/dotenv" ] || die "$file is damaged: its .env is missing."

  say "This backup was made ${created:-at an unknown time}. It holds$([ "$dotenv" = 1 ] && printf ' .env and') $n volumes:"
  for v in $vols; do say "  $v"; done
  say "Recovering deletes all of Northworld's data on this Docker (every repository, issue,"
  say "agent home and secret here now) and puts the backup's in its place. To keep what is"
  say "here now, run just backup first."
  if [ "$yes" = 0 ]; then
    [ -t 0 ] || die "Not recovering without a yes: run it in a terminal, or pass --yes."
    printf 'Recover? [y/N]: '
    IFS= read -r a || a=''
    case $a in [Yy]*) ;; *) say "Not recovering; nothing was changed."; exit 1 ;; esac
  fi

  docker_answers
  if running; then stop_northworld; fi

  # Out with what is here: its agents' containers (the Rookery makes them again
  # from its restored record, with their restored homes), the services'
  # containers, then every volume, both the ones here and the backup's names.
  local current ids msg
  current=$(northworld_volumes)
  ids=$(agent_containers)
  if [ -n "$ids" ]; then
    # shellcheck disable=SC2086  # one id per word
    docker rm -f $ids >/dev/null
  fi
  msg=$(docker compose down --remove-orphans 2>&1) || die "docker compose down failed: $msg"
  for v in $(printf '%s\n' "$current" "$vols" | grep -v '^$' | sort -u); do
    if docker volume inspect "$v" >/dev/null 2>&1; then
      docker volume rm "$v" >/dev/null ||
        die "Couldn't delete the volume $v: a container still uses it (docker ps -a --filter volume=$v)."
    fi
  done

  # In with the backup's: each volume, with its labels (Compose and the Rookery
  # know their volumes by them), then their contents, owners and modes as they were.
  local args mounts=() label
  for v in $vols; do
    args=()
    while IFS= read -r label; do [ -z "$label" ] || args+=(--label "$label"); done < "$top/labels/$v"
    docker volume create ${args[@]+"${args[@]}"} "$v" >/dev/null
    mounts+=(-v "$v:/nw/northworld-backup/volumes/$v")
  done
  say "Recovering $n volumes..."
  docker run --rm -i --network none -w /nw "${mounts[@]}" "$IMAGE" \
    tar --numeric-owner -xpzf - northworld-backup/volumes < "$file" ||
    die "Recovering the volumes failed (above). Run just recover $file again."

  if [ "$dotenv" = 1 ]; then
    if [ -f .env ] && ! cmp -s .env "$top/dotenv"; then
      local kept
      kept=.env.before-recover-$(date -u +%Y%m%d-%H%M%S)
      mv .env "$kept"
      warn "The .env that was here is now $kept."
    fi
    cp "$top/dotenv" .env
    chmod 600 .env
  elif [ -f .env ]; then
    warn "The backup has no .env, so this one stays. Its settings must be the backup's (your user, domain, organisation)."
  else
    warn "The backup has no .env, and there is none here: make one with the backup's settings (just env)."
  fi

  ok "Recovered Northworld from $file (made ${created:-at an unknown time})."
  say "  Start it with: just up. On a new machine, point the names at it first: just hosts."
  say "  The Rookery gives each agent a new container, with its home, as it starts."
}

case ${1:-} in
  backup) shift; backup "$@" ;;
  recover) shift; recover "$@" ;;
  -h | --help) usage ;;
  *) usage >&2; exit 2 ;;
esac
