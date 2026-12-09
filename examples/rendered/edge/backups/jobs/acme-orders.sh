#!/bin/sh
set -eu
AYE_BACKUP_OUTPUT="/var/backups/acme-orders/acme-orders-$(date -u +%Y%m%dT%H%MZ).dump"
export AYE_BACKUP_OUTPUT
exec /bin/sh /opt/ayeops/edge/backups/backup_run.sh -d /var/lib/ayeops/textfile -o "$AYE_BACKUP_OUTPUT" acme-orders docker compose -f /opt/ayeops/edge/compose.yaml exec -T backup-dumps sh /backups/db_dump.sh "$AYE_BACKUP_OUTPUT" 10.8.0.1 5432 acme acme_dump AYE_ACME_DUMP_PASSWORD prefer 14
