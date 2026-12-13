#!/bin/sh
# Nightly Postgres backups, kept for BACKUP_KEEP_DAYS (default 14) in the db-backups volume.
#
# Restore (stops nothing; overwrites tables in the database):
#   docker compose -f docker-compose-deploy.yml exec db-backup sh -c \
#     'pg_restore -h pgdb -U "$POSTGRES_USER" -d "$POSTGRES_DB" --clean --if-exists /backups/<file>.dump'
# Copy a backup off the server:
#   docker compose -f docker-compose-deploy.yml cp db-backup:/backups/<file>.dump .
set -u

KEEP_DAYS="${BACKUP_KEEP_DAYS:-14}"
INTERVAL="${BACKUP_INTERVAL_SECONDS:-86400}"
export PGPASSWORD="$POSTGRES_PASSWORD"

until pg_isready -h pgdb -U "$POSTGRES_USER" -d "$POSTGRES_DB" >/dev/null 2>&1; do
  echo "Waiting for database..."
  sleep 5
done

while true; do
  file="/backups/aramgo-$(date -u +%Y%m%d-%H%M%S).dump"
  if pg_dump -h pgdb -U "$POSTGRES_USER" -d "$POSTGRES_DB" -Fc -f "$file.partial"; then
    mv "$file.partial" "$file"
    echo "Backup written: $file ($(du -h "$file" | cut -f1))"
  else
    rm -f "$file.partial"
    echo "Backup FAILED at $(date -u)" >&2
  fi
  find /backups -name 'aramgo-*.dump' -mtime +"$KEEP_DAYS" -delete
  sleep "$INTERVAL"
done
