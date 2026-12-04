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

Commands: start, restart, install, install-external, join, update, rebuild,
          status, logs, auto-update-logs, diagnose, backup, stop, compose-init,
          enable-auto-update, disable-auto-update.
Without a command, opens the interactive menu.
Use compose-init to copy the selected template to docker-compose.yml.
Use rebuild to build origin/main with the active Compose configuration.
Set ZEROHOME_DEPLOY_CONFIG to use a different deployment.conf.
Use ZEROHOME_MIGRATE for standalone databases. If cluster mode is enabled
in the shared DB, every node can migrate under a common MySQL lock.
Set ZEROHOME_CLUSTER_MIGRATE=0 on every node to disable cluster migrations.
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
  1. Старт
  2. Остановка
  3. Перезапуск
  4. Установка
  5. Обновление
  6. Включить автообновление
  7. Выключить автообновление
  8. Статус
  9. Логи
 10. Логи автообновления
  0. Выход
EOF
    read -r -p 'Выбор: ' choice || exit 0
    case "$choice" in
        0) exit 0 ;;
        1) action=start ;;
        2) action=stop ;;
        3) action=restart ;;
        4)
            printf '%s\n' '  1. Встроенная MySQL' '  2. Внешняя MySQL'
            read -r -p 'Тип базы данных [1/2]: ' choice || exit 0
            case "$choice" in
                1) action=install ;;
                2)
                    printf '%s\n' '  1. Новая установка с внешней БД' '  2. Подключить ноду к существующей БД ZeroHome'
                    read -r -p 'Выбор [1/2]: ' choice || exit 0
                    case "$choice" in
                        1) action=install-external ;;
                        2) action=join ;;
                        *) fail 'Выберите 1 или 2.' ;;
                    esac ;;
                *) fail 'Выберите 1 или 2.' ;;
            esac ;;
        5) action=update ;;
        6) action=enable-auto-update ;;
        7) action=disable-auto-update ;;
        8) action=status ;;
        9) action=logs ;;
        10) action=auto-update-logs ;;
        *) fail 'Неизвестный пункт меню.' ;;
    esac
fi

[[ "$config" == /* ]] || config="$PWD/$config"
case "$action" in
    auto-update-logs)
        exec journalctl -u zerohome-update.service -n 100 --follow --no-pager
        ;;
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
    disable-auto-update)
        timer_state="$(systemctl show -p LoadState --value zerohome-update.timer)"
        if [[ "$timer_state" != not-found ]]; then
            systemctl disable --now zerohome-update.timer
        fi
        printf '%s\n' 'Автообновление выключено.'
        exit 0
        ;;
    start|restart|update|rebuild|status|logs|diagnose|backup|stop|compose-init|enable-auto-update) ;;
    *) fail 'Unknown command. See ./control.sh --help.' ;;
esac

cd -- "$root"
if [[ -z "$mode" ]]; then
    if [[ -r "$config" ]]; then
        if grep -q '^MYSQL_ROOT_PASSWORD=' "$config"; then mode=builtin; else mode=external; fi
    elif [[ -f compose.host.yaml ]]; then
        mode=host
    else
        fail "Missing $config. Run the appropriate installation command first."
    fi
fi

if [[ "$action" == enable-auto-update ]]; then
    [[ "$mode" != host ]] || fail 'Для локальной сборки используется команда rebuild. Автообновление из реестра доступно для установок builtin и external.'
    [[ -r "$config" ]] || fail "Cannot read $config."
    service_state="$(systemctl show -p LoadState --value zerohome-update.service)"
    timer_state="$(systemctl show -p LoadState --value zerohome-update.timer)"
    [[ "$service_state" == loaded || "$service_state" == not-found ]] || fail "zerohome-update.service: $service_state"
    [[ "$timer_state" == loaded || "$timer_state" == not-found ]] || fail "zerohome-update.timer: $timer_state"
    if [[ "$service_state" == not-found ]]; then
        # Quote the paths for unit-file parsing and escape systemd specifiers.
        config_value=${config//\\/\\\\}
        config_value=${config_value//\"/\\\"}
        config_value=${config_value//%/%%}
        update_path="$root/deploy/update.sh"
        update_path=${update_path//\\/\\\\}
        update_path=${update_path//\"/\\\"}
        update_path=${update_path//%/%%}
        [[ "$config$root" != *$'\n'* && "$config$root" != *$'\r'* ]] || fail 'Invalid path for the systemd service.'
        (
            umask 022
            set -o noclobber
            UPDATE_CONFIG_VALUE="$config_value" UPDATE_SCRIPT_PATH="$update_path" awk -v mode="$mode" '
                /^WorkingDirectory=/ { next }
                /^Environment=/ {
                    if (mode == "external") {
                        print "Environment=ZEROHOME_EXTERNAL_DB=1"
                        print "Environment=ZEROHOME_MIGRATE=" (ENVIRON["ZEROHOME_MIGRATE"] == "1" ? 1 : 0)
                    }
                    if (ENVIRON["ZEROHOME_CLUSTER_MIGRATE"] == "0")
                        print "Environment=ZEROHOME_CLUSTER_MIGRATE=0"
                    print "Environment=\"ZEROHOME_DEPLOY_CONFIG=" ENVIRON["UPDATE_CONFIG_VALUE"] "\""
                    next
                }
                /^ExecStart=/ {
                    print "ExecStart=:\"" ENVIRON["UPDATE_SCRIPT_PATH"] "\""
                    next
                }
                { print }
            ' "$root/deploy/zerohome-update.service" > /etc/systemd/system/zerohome-update.service
        )
    fi
    if [[ "$timer_state" == not-found ]]; then
        (umask 022; set -o noclobber; cat "$root/deploy/zerohome-update.timer" > /etc/systemd/system/zerohome-update.timer)
    fi
    systemctl daemon-reload
    systemctl enable --now zerohome-update.timer
    printf '%s\n' 'Автообновление включено.'
    exit 0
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
    start|restart|rebuild|backup|stop)
        backup_dir="${ZEROHOME_BACKUP_DIR:-/var/backups/zerohome}"
        mkdir -p -- "$backup_dir"
        exec 9>"$backup_dir/update.lock"
        flock -n 9 || fail 'Another ZeroHome maintenance command is running.'
        ;;
esac

case "$action" in
    start)
        "${compose[@]}" up -d --no-build --no-recreate --wait --wait-timeout 180 app
        ;;
    restart)
        container="$("${compose[@]}" ps -aq app)"
        [[ -n "$container" ]] || fail 'Application container not found. Run installation first.'
        "${compose[@]}" restart -t 60 app
        "${compose[@]}" up -d --no-deps --no-build --no-recreate --pull never --wait --wait-timeout 180 app
        ;;
    update)
        case "$mode" in
            builtin) external=0; migrate="${ZEROHOME_MIGRATE:-1}" ;;
            external) external=1; migrate="${ZEROHOME_MIGRATE:-0}" ;;
            host) fail 'This host uses a local image. Run ./control.sh rebuild to deploy local code.' ;;
        esac
        exec env ZEROHOME_DEPLOY_CONFIG="$config" ZEROHOME_EXTERNAL_DB="$external" ZEROHOME_MIGRATE="$migrate" "$root/deploy/update.sh"
        ;;
    rebuild)
        origin="$(git remote get-url origin)"
        remote_build="$(mktemp -d /tmp/zerohome-rebuild.XXXXXXXX)"
        trap 'rm -r -- "$remote_build" </dev/null' EXIT
        git clone --bare --no-local --depth=1 --single-branch --branch main --no-tags -- \
            "$origin" "$remote_build/repository"
        commit="$(git -C "$remote_build/repository" rev-parse HEAD)"
        mkdir "$remote_build/source"
        git -C "$remote_build/repository" archive "$commit" | tar -xf - -C "$remote_build/source"
        printf 'Сборка origin/main, коммит %s\n' "$commit"
        version="$(python3 - "$remote_build/source/app/version.py" <<'PY'
import ast
from pathlib import Path
import sys

for assignment in ast.parse(Path(sys.argv[1]).read_text()).body:
    if isinstance(assignment, ast.Assign) and any(
        isinstance(target, ast.Name) and target.id == "APP_VERSION" for target in assignment.targets
    ):
        version = ast.literal_eval(assignment.value)
        if isinstance(version, str) and version:
            print(version)
            break
else:
    sys.exit("APP_VERSION missing from remote source")
PY
)"
        printf '{"services":{"app":{"image":"zerohome-rebuild:%s","build":{"context":"%s","dockerfile":"Dockerfile"}}}}\n' \
            "$commit" "$remote_build/source" > "$remote_build/build.json"
        compose+=(-f "$remote_build/build.json")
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
