#!/usr/bin/env bash
# Encrypted PostgreSQL backup. Usage: BACKUP_PASSPHRASE=... scripts/backup.sh <DATABASE_URL> <output file>
# (D1 has its own point-in-time recovery: `wrangler d1 time-travel`.)
set -euo pipefail
: "${BACKUP_PASSPHRASE:?set BACKUP_PASSPHRASE}"
umask 077
# The tenant policies force RLS on the owner too, so pg_dump needs this flag. It still
# dumps every row: outside a request no organization is set and nothing is hidden.
pg_dump --format=custom --no-owner --enable-row-security "$1" | openssl enc -aes-256-cbc -pbkdf2 -iter 600000 -salt -pass env:BACKUP_PASSPHRASE -out "$2.part"
mv "$2.part" "$2"
echo "Backup written to $2"
