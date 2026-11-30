#!/usr/bin/env bash
# Internal helper. The caller holds the deployment lock and provides the Compose command.
set -euo pipefail
umask 077

backups=$1
shift
partial="$(mktemp "$backups/$(date -u +%Y%m%dT%H%M%SZ)-XXXXXX.sql.gz.partial")"
backup="${partial%.partial}"

if ! "$@" exec -T db sh -c 'MYSQL_PWD="$MYSQL_ROOT_PASSWORD" exec mysqldump --protocol=socket -uroot --single-transaction --routines --events --triggers --no-tablespaces --set-gtid-purged=OFF --databases "$MYSQL_DATABASE"' | gzip > "$partial" ||
   ! gzip -t -- "$partial"; then
    printf 'Database backup failed. Partial file: %s\n' "$partial" >&2
    exit 1
fi
mv -- "$partial" "$backup"
printf 'Database backup saved to %s\n' "$backup"
