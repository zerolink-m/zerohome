#!/usr/bin/env bash
set -euo pipefail
umask 077

root="$(cd -- "$(dirname -- "${BASH_SOURCE[0]}")" && pwd -P)"
config="${ZEROHOME_DEPLOY_CONFIG:-/etc/zerohome/deployment.conf}"
mode=

fail() { printf '%s\n' "$*" >&2; exit 1; }

usage() {
    cat <<'EOF'
Usage: sudo ./control.sh [--mode builtin|external|host] [COMMAND]

Commands: restart, install, install-external, join, update, rebuild, status, logs,
          diagnose, backup, stop, compose-init.
Without a command, opens the interactive menu.
Use compose-init to copy the selected template to docker-compose.yml.
Set ZEROHOME_DEPLOY_CONFIG to use a different deployment.conf.
For an external database, update defaults to follower mode. Set
ZEROHOME_MIGRATE=1 explicitly on the node responsible for migrations.
EOF
}

if [[ "${1:-}" == --mode ]]; then
    case "${2:-}" in
        builtin|external|host) mode=$2; shift 2 ;;
        *) fail 'Specify --mode builtin, external or host.' ;;
    esac
fi
(( $# <= 1 )) || fail 'Specify one command. See ./control.sh --help.'
action="${1:-}"
if [[ "$action" == -h || "$action" == --help ]]; then
    usage
    exit 0
fi

if [[ -z "$action" ]]; then
    [[ -t 0 ]] || fail 'Specify a command when running without a terminal. See ./control.sh --help.'
    cat <<'EOF'
ZeroHome
  1. Перезапустить приложение
  2. Установить с встроенной MySQL
  3. Установить с внешней MySQL или подключить вторую ноду
  4. Обновить из реестра
  5. Пересобрать из локального кода (compose.host.yaml)
  6. Статус контейнеров
  7. Логи приложения
  8. Проверить MySQL и связь с соседними нодами
  9. Сделать бэкап встроенной MySQL
 10. Остановить приложение
  0. Выход
EOF
    read -r -p 'Выбор: ' choice || exit 0
    case "$choice" in
        0) exit 0 ;;
        1) action=restart ;;
        2) action=install ;;
        3)
            printf '%s\n' '  1. Новая установка с внешней БД' '  2. Вторая нода с существующей БД ZeroHome'
            read -r -p 'Выбор [1/2]: ' choice || exit 0
            case "$choice" in
                1) action=install-external ;;
                2) action=join ;;
                *) fail 'Выберите 1 или 2.' ;;
            esac ;;
        4) action=update ;;
        5) action=rebuild ;;
        6) action=status ;;
        7) action=logs ;;
        8) action=diagnose ;;
        9) action=backup ;;
        10) action=stop ;;
        *) fail 'Неизвестный пункт меню.' ;;
    esac
fi

[[ "$config" == /* ]] || config="$PWD/$config"
case "$action" in
    install|install-external|join)
        if [[ "$action" == join && -r "$config" ]]; then
            exec env ZEROHOME_DEPLOY_CONFIG="$config" ZEROHOME_EXTERNAL_DB=1 ZEROHOME_MIGRATE=0 "$root/deploy/update.sh"
        fi
        [[ "${config##*/}" == deployment.conf ]] || fail 'For installation, use a config path ending in deployment.conf.'
        case "$action" in
            install) setup_mode=builtin ;;
            install-external) setup_mode=external ;;
            join) setup_mode=follower ;;
        esac
        exec bash "$root/deploy/setup.sh" --mode "$setup_mode" --config-dir "$(dirname -- "$config")"
        ;;
    restart|update|rebuild|status|logs|diagnose|backup|stop|compose-init) ;;
    *) fail 'Unknown command. See ./control.sh --help.' ;;
esac

cd -- "$root"
if [[ "$action" == rebuild ]]; then
    [[ -z "$mode" || "$mode" == host ]] || fail 'Local rebuild requires --mode host and compose.host.yaml.'
    mode=host
fi
if [[ -z "$mode" ]]; then
    if [[ -r "$config" ]]; then
        if grep -q '^MYSQL_ROOT_PASSWORD=' "$config"; then mode=builtin; else mode=external; fi
    elif [[ -f compose.host.yaml ]]; then
        mode=host
    else
        fail "Missing $config. Run the appropriate installation command first."
    fi
fi

case "$mode" in
    host)
        [[ "$action" != compose-init ]] || fail 'This installation already uses compose.host.yaml.'
        [[ -f compose.host.yaml ]] || fail "Missing $root/compose.host.yaml."
        compose=(docker compose --env-file /dev/null -f "$root/compose.host.yaml")
        ;;
    builtin|external)
        [[ -r "$config" ]] || fail "Cannot read $config."
        if [[ "$mode" == external ]]; then
            template=compose.external-db.yaml
        else
            template=compose.yaml
        fi
        compose_file="$root/templates/$template"
        local_compose="$root/docker-compose.yml"
        if [[ "$action" == compose-init ]]; then
            if [[ -f "$local_compose" ]]; then
                printf 'Using existing %s\n' "$local_compose"
            else
                [[ -f "$compose_file" ]] || fail "Missing $compose_file."
                (set -o noclobber; cat -- "$compose_file" > "$local_compose")
                printf 'Created %s\n' "$local_compose"
            fi
            exit 0
        fi
        if [[ -f "$local_compose" ]]; then
            compose_file="$local_compose"
        fi
        compose=(docker compose --env-file "$config" -f "$compose_file")
        ;;
esac
override="${ZEROHOME_COMPOSE_OVERRIDE:-$root/compose.override.yaml}"
if [[ -n "${ZEROHOME_COMPOSE_OVERRIDE:-}" || -f "$override" ]]; then
    compose+=(-f "$override")
fi

if [[ "$action" == backup && "$mode" != builtin ]]; then
    fail 'This command backs up only Compose-managed MySQL. Back up external or host MySQL on the database server.'
fi

case "$action" in
    restart|rebuild|backup|stop)
        backup_dir="${ZEROHOME_BACKUP_DIR:-/var/backups/zerohome}"
        mkdir -p -- "$backup_dir"
        exec 9>"$backup_dir/update.lock"
        flock -n 9 || fail 'Another ZeroHome maintenance command is running.'
        ;;
esac

case "$action" in
    restart)
        container="$("${compose[@]}" ps -aq app)"
        [[ -n "$container" ]] || fail 'Application container not found. Run installation first.'
        "${compose[@]}" restart -t 60 app
        "${compose[@]}" up -d --no-deps --no-build --no-recreate --pull never --wait --wait-timeout 180 app
        ;;
    update)
        case "$mode" in
            builtin) external=0; migrate=1 ;;
            external) external=1; migrate="${ZEROHOME_MIGRATE:-0}" ;;
            host) fail 'This host uses a local image. Run ./control.sh rebuild to deploy local code.' ;;
        esac
        exec env ZEROHOME_DEPLOY_CONFIG="$config" ZEROHOME_EXTERNAL_DB="$external" ZEROHOME_MIGRATE="$migrate" "$root/deploy/update.sh"
        ;;
    rebuild)
        version="$(python3 -c 'from app.version import APP_VERSION; print(APP_VERSION)')"
        "${compose[@]}" build --build-arg "VERSION=$version" app
        "${compose[@]}" run --rm -T --no-deps --pull never app alembic current --check-heads
        "${compose[@]}" up -d --no-deps --no-build --pull never --wait --wait-timeout 180 app
        ;;
    status) "${compose[@]}" ps --all ;;
    logs) "${compose[@]}" logs --tail 100 --follow app ;;
    diagnose) "${compose[@]}" exec -T app python - < "$root/deploy/diagnose.py" ;;
    backup) bash "$root/deploy/backup.sh" "$backup_dir" "${compose[@]}" ;;
    stop) "${compose[@]}" stop -t 60 app ;;
esac
