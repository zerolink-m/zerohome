#!/usr/bin/env bash
# Run as the dedicated Docker operator/root. Requires Bash, flock, gzip, Python 3.
# ZEROHOME_EXTERNAL_DB=1 uses the external database layout: no db container and no
# automatic backup (the operator backs up that database).
# The shared database selects cluster mode. In that mode, every updater can
# apply migrations under the MySQL lock unless ZEROHOME_CLUSTER_MIGRATE=0.
# ZEROHOME_MIGRATE controls migrations on standalone installations.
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

migration() {
    # Use this updater's helper with the pinned image's migration graph and
    # database credentials. This also checks an older pinned image safely.
    local -a runner=("${compose[@]}" run --rm -T -i --no-deps --pull never \
        -e MIGRATE_LOCK_TIMEOUT_SECONDS \
        -e "ZEROHOME_MIGRATE=${ZEROHOME_MIGRATE:-1}" \
        -e "ZEROHOME_CLUSTER_MIGRATE=${ZEROHOME_CLUSTER_MIGRATE:-1}" migrate python)
    if [[ "${1:-}" == --hold-for-app-start ]]; then
        # Leave stdin open for the host's startup acknowledgement.
        "${runner[@]}" -c "$(< "$ROOT/deploy/migrate_locked.py")" "$@"
    else
        "${runner[@]}" - "$@" < "$ROOT/deploy/migrate_locked.py"
    fi
}

app_up() {
    "${compose[@]}" up -d --no-deps --pull never --wait --wait-timeout 180 app || return
}

deployment_healthy() {
    printf 'Deployment healthy: %s\n' "$ZEROHOME_IMAGE"
}

deployment_failed() {
    printf '%s\n' 'Deployment failed. App may be stopped; inspect logs and schema before manual recovery. No automatic schema rollback.' >&2
}

cluster_app_update() {
    local version="$1" pid ready read_fd write_fd reply=cluster-start-failed
    coproc UPDATE_LOCK { migration --hold-for-app-start --apply-update cluster --local-version "$version"; }
    pid=$UPDATE_LOCK_PID
    exec {read_fd}<&"${UPDATE_LOCK[0]}" {write_fd}>&"${UPDATE_LOCK[1]}"
    if ! IFS= read -r ready <&"$read_fd" || [[ "$ready" != cluster-start-ready ]]; then
        exec {read_fd}<&- {write_fd}>&-
        wait "$pid" || return
        printf '%s\n' 'Cluster update did not receive confirmation from the migration process.' >&2
        return 1
    fi
    if "${compose[@]}" stop -t 60 app && app_up; then
        reply=cluster-started
    fi
    printf '%s\n' "$reply" >&"$write_fd" || true
    exec {read_fd}<&- {write_fd}>&-
    wait "$pid" || return
    [[ "$reply" == cluster-started ]]
}

plan="$(migration --update-plan)"
case "$plan" in
    cluster-current|cluster-migrate|standalone-current|standalone-migrate) ;;
    *) printf 'Unexpected database update plan: %s\n' "$plan" >&2; exit 1 ;;
esac
was_running=false
if [[ -n "$container" ]]; then
    was_running="$(docker inspect --format '{{.State.Running}}' "$container")"
fi

if [[ "$plan" == cluster-* ]]; then
    local_version=
    if [[ "$plan" == cluster-migrate && "$was_running" == true ]]; then
        local_version="$(docker exec "$container" python -c 'from app.version import APP_VERSION; print(APP_VERSION)')"
        [[ -n "$local_version" ]] || { printf '%s\n' 'Could not determine the running app version.' >&2; exit 1; }
    fi
    if [[ "$plan" == cluster-migrate && "$external" == 0 ]]; then
        # A built-in DB on a single cluster-enabled machine still gets a
        # consistent logical backup. Keep the app online until preflight.
        bash "$ROOT/deploy/backup.sh" "$BACKUPS" "${compose[@]}"
    elif [[ "$plan" == cluster-migrate ]]; then
        printf '%s\n' 'External database: refusing automatic backup. Back up the shared database before updating.'
    fi
    cluster_app_update "$local_version"
    deployment_healthy
    exit 0
fi

standalone_migrate="${ZEROHOME_MIGRATE:-1}"
case "${standalone_migrate,,}" in
    0|false|no)
        migration --apply-update standalone
        "${compose[@]}" stop -t 60 app
        app_up
        deployment_healthy
        exit 0
        ;;
    ''|1|true|yes) ;;
    *) printf '%s\n' 'ZEROHOME_MIGRATE must be 0 or 1.' >&2; exit 1 ;;
esac
"${compose[@]}" stop -t 60 app
trap deployment_failed ERR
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
if migration --apply-update standalone; then
    :
else
    status=$?
    # Exit 3 from the helper means the mode changed before any schema change.
    if [[ "$status" == 3 ]]; then
        if [[ "$was_running" == true ]]; then
            docker start "$container"
        fi
    else
        deployment_failed
    fi
    exit "$status"
fi
app_up
deployment_healthy
