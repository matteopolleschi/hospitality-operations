#!/usr/bin/env bash
# Restore into an EMPTY database. Usage: BACKUP_PASSPHRASE=... scripts/restore.sh <backup file> <DATABASE_URL>
set -euo pipefail
: "${BACKUP_PASSPHRASE:?set BACKUP_PASSPHRASE}"
tables=$(psql "$2" -Atc "SELECT count(*) FROM pg_tables WHERE schemaname = 'public'")
[ "$tables" = 0 ] || { echo "Refusing: the target database is not empty" >&2; exit 1; }
openssl enc -d -aes-256-cbc -pbkdf2 -iter 600000 -pass env:BACKUP_PASSPHRASE -in "$1" | pg_restore --no-owner --exit-on-error --dbname "$2"
echo "Restored. Run 'python manage.py migrate --check' and sign in to verify."
