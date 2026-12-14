#!/usr/bin/env bash
# PostPilot restore from a backup made by deploy/backup.sh.
#
#   deploy/restore.sh BACKUP_DIR [--yes]
#
# Target database: $PGURL if set, otherwise the compose `postgres` service. Existing tables are
# replaced (pg_restore --clean). Stop the api/worker/beat services first so nothing writes
# meanwhile:  docker compose stop api worker beat
# Media: restored into $MEDIA_DIR if the backup has media.tgz and MEDIA_DIR is set.
# Use the same TOKEN_ENCRYPTION_KEYS as the backed-up install.
set -euo pipefail

dir="${1:?usage: restore.sh BACKUP_DIR [--yes]}"
[[ -f "$dir/db.dump" ]] || { echo "no db.dump in $dir" >&2; exit 1; }

if [[ -f "$dir/MANIFEST" ]] && grep -q "db.dump" "$dir/MANIFEST"; then
  (cd "$dir" && grep -E '  (db.dump|media.tgz)$' MANIFEST | sha256sum --check --quiet) \
    || { echo "checksum mismatch: backup is damaged" >&2; exit 1; }
fi

if [[ "${2:-}" != "--yes" ]]; then
  read -r -p "This replaces the current PostPilot database. Type 'restore' to continue: " ok
  [[ "$ok" == "restore" ]] || { echo "aborted"; exit 1; }
fi

if [[ -n "${PGURL:-}" ]]; then
  pg_restore --clean --if-exists --no-owner --no-privileges --exit-on-error \
    --dbname "$PGURL" "$dir/db.dump"
else
  docker compose exec -T postgres pg_restore -U "${POSTGRES_USER:-postpilot}" \
    --clean --if-exists --no-owner --no-privileges --exit-on-error \
    --dbname "${POSTGRES_DB:-postpilot}" < "$dir/db.dump"
fi

if [[ -f "$dir/media.tgz" && -n "${MEDIA_DIR:-}" ]]; then
  mkdir -p "$MEDIA_DIR"
  tar -C "$MEDIA_DIR" -xzf "$dir/media.tgz"
fi

echo "restored from $dir"
