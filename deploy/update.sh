#!/usr/bin/env bash
# Run as the dedicated Docker operator/root. Requires Bash, flock, gzip, Python 3.
# ZEROHOME_EXTERNAL_DB=1 uses the external database layout: no db container and no
# automatic backup (the operator backs up that database). Migration still runs
# under the MySQL lock when this node is the migration node.
# ZEROHOME_MIGRATE=0 updates only this node's app container and waits for the
# lock. Unset (or 1) keeps the single-node behavior: backup when the database
# is the Compose db service, then migrate, then restart.
set -Eeuo pipefail
umask 077
ROOT="$(cd -- "$(dirname -- "${BASH_SOURCE[0]}")/.." && pwd)"
CONFIG="${ZEROHOME_DEPLOY_CONFIG:-/etc/zerohome/deployment.conf}"
BACKUPS="${ZEROHOME_BACKUP_DIR:-/var/backups/zerohome}"
mkdir -p "$BACKUPS"
exec 9>"$BACKUPS/update.lock"
flock -n -E 75 9 || {
    lock_status=$?
    if [[ "$lock_status" == 75 ]]; then
        printf '%s\n' 'Обновление пропущено: уже выполняется другая операция ZeroHome. Журнал автообновления: ./control.sh auto-update-logs'
        exit 0
    fi
    exit "$lock_status"
}
cd "$ROOT"

external=0
case "${ZEROHOME_EXTERNAL_DB:-}" in
    1|true|TRUE|yes|YES) external=1 ;;
esac
if [[ "$external" == 1 ]]; then
    compose_file="$ROOT/templates/compose.external-db.yaml"
else
    compose_file="$ROOT/templates/compose.yaml"
fi
if [[ -f "$ROOT/docker-compose.yml" ]]; then
    compose_file="$ROOT/docker-compose.yml"
fi
compose=(docker compose --env-file "$CONFIG" -f "$compose_file")
override="${ZEROHOME_COMPOSE_OVERRIDE:-$ROOT/compose.override.yaml}"
if [[ -n "${ZEROHOME_COMPOSE_OVERRIDE:-}" || -f "$override" ]]; then
    compose+=(-f "$override")
fi

# Unset means "this node migrates", including a first install and the existing
# built-in updater. Additional nodes must set ZEROHOME_MIGRATE=0 explicitly.
migrate_role=1
case "${ZEROHOME_MIGRATE:-}" in
    0|false|FALSE|no|NO) migrate_role=0 ;;
esac

# Never source the config as shell code or print its secrets.
compose_config="$("${compose[@]}" config --format json)"
image="$(python3 -c '
import json, sys
services = json.load(sys.stdin)["services"]
if sys.argv[1] == "docker-compose.yml" and ("db" in services) == (sys.argv[2] == "1"):
    sys.exit("docker-compose.yml database layout does not match ZEROHOME_EXTERNAL_DB.")
print(services["app"]["image"])
' "${compose_file##*/}" "$external" <<< "$compose_config")"
unset compose_config
docker pull "$image"
new_id="$(docker image inspect --format '{{.Id}}' "$image")"
container="$("${compose[@]}" ps -aq app)"
if [[ -n "$container" && "${1:-}" != --force ]]; then
    old_id="$(docker inspect --format '{{.Image}}' "$container")"
    healthy="$(docker inspect --format '{{if .State.Health}}{{.State.Health.Status}}{{else}}{{.State.Status}}{{end}}' "$container")"
    if [[ "$old_id" == "$new_id" && "$healthy" == healthy ]]; then
        printf '%s\n' 'Stable image unchanged; nothing to do (use --force for configuration changes).'
        exit 0
    fi
fi
# Both migration and app use the identical immutable manifest, even if stable moves.
export ZEROHOME_IMAGE
ZEROHOME_IMAGE="$(docker image inspect --format '{{index .RepoDigests 0}}' "$image")"
[[ "$ZEROHOME_IMAGE" == *@sha256:* ]] || { printf '%s\n' 'No immutable registry digest found.' >&2; exit 1; }
# Never pull/recreate/upgrade an existing database container in this updater.
# For first install, the operator must explicitly pull db first.
# External database: there is no db service to start.
if [[ "$external" == 0 ]]; then
    "${compose[@]}" up -d --no-deps --no-recreate --pull never --wait --wait-timeout 360 db
fi

if [[ "$migrate_role" == 0 ]]; then
    # Wait before stopping the app. GET_LOCK blocks while the migration node
    # holds zerohome_migrate, then this process releases it without alembic.
    # If this runs before the migration node takes the lock, the wait returns
    # immediately: start that node first.
    printf '%s\n' 'Not the migration node (ZEROHOME_MIGRATE=0): waiting until the migration lock is free, then updating only this app container.'
    "${compose[@]}" run --rm --no-deps -e ZEROHOME_MIGRATE_WAIT=1 migrate
    "${compose[@]}" run --rm -T --no-deps --pull never app alembic current --check-heads
    "${compose[@]}" stop -t 60 app
    "${compose[@]}" up -d --no-deps --pull never --wait --wait-timeout 180 app
    printf 'Deployment healthy: %s\n' "$ZEROHOME_IMAGE"
    exit 0
fi

was_running=false
if [[ "$external" == 0 && -n "$container" ]]; then
    was_running="$(docker inspect --format '{{.State.Running}}' "$container")"
fi
"${compose[@]}" stop -t 60 app
trap 'printf "%s\n" "Deployment failed. App may be stopped; inspect logs and schema before manual recovery. No automatic schema rollback." >&2' ERR
if [[ "$external" == 1 ]]; then
    printf '%s\n' 'External database: refusing automatic backup. This script will not run mysqldump and will not start a database container. Back up the external database yourself; schema migration still runs under the MySQL lock.'
else
    if ! bash "$ROOT/deploy/backup.sh" "$BACKUPS" "${compose[@]}"; then
        if [[ "$was_running" == true ]]; then
            docker start "$container"
        fi
        exit 1
    fi
fi
"${compose[@]}" run --rm --no-deps migrate
"${compose[@]}" up -d --no-deps --pull never --wait --wait-timeout 180 app
printf 'Deployment healthy: %s\n' "$ZEROHOME_IMAGE"
