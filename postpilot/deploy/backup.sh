#!/usr/bin/env bash
# PostPilot backup: database (pg_dump custom format) + local media + a manifest with checksums.
#
#   deploy/backup.sh [BACKUP_DIR]          # default ./backups
#
# Database source: $PGURL (libpq URL, e.g. postgresql://user:pass@host:5432/postpilot) if set,
# otherwise the `postgres` service of this docker compose project.
# Media: $MEDIA_DIR (local storage) is archived if set. With S3/R2/MinIO, back up the bucket with
# the provider's versioning/replication (MinIO: `mc mirror`); it is not copied here.
#
# NOT in the backup, on purpose: .env. Keep TOKEN_ENCRYPTION_KEYS somewhere safe: without them the
# platform tokens in the dump can't be decrypted (accounts would need reconnecting).
set -euo pipefail

root="${1:-./backups}"
stamp="$(date -u +%Y%m%dT%H%M%SZ)"
dir="$root/postpilot-$stamp"
mkdir -p "$dir"
chmod 700 "$dir"

if [[ -n "${PGURL:-}" ]]; then
  pg_dump --format=custom --no-owner --no-privileges --file "$dir/db.dump" "$PGURL"
else
  docker compose exec -T postgres pg_dump -U "${POSTGRES_USER:-postpilot}" \
    --format=custom --no-owner --no-privileges "${POSTGRES_DB:-postpilot}" > "$dir/db.dump"
fi

if [[ -n "${MEDIA_DIR:-}" && -d "$MEDIA_DIR" ]]; then
  tar -C "$MEDIA_DIR" -czf "$dir/media.tgz" .
fi

{
  echo "created_utc=$stamp"
  echo "host=$(hostname)"
  (cd "$dir" && sha256sum db.dump media.tgz 2>/dev/null || true)
} > "$dir/MANIFEST"

echo "$dir"
