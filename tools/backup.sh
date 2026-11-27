#!/bin/bash
# Nightly backup of PulseMatrix to the NAS: a consistent copy of every database (SQLite online
# backup, safe while PulseMatrix runs: pulse.db, accounts.db and users/<id>/pulse.db) plus every
# original FIT file of every account. Keeps 14 daily database snapshots.
# Install on the server: cp tools/backup.sh ~/bin/pulse-backup.sh; cron: 40 3 * * * ~/bin/pulse-backup.sh
set -euo pipefail
# Settings (environment): PULSE_DATA_DIR = the data folder on the host, PULSE_BACKUP_DIR = where the
# backup goes, PULSE_BACKUP_MOUNT = optional mount point that must be mounted (e.g. a NAS share).
SRC="${PULSE_DATA_DIR:-$HOME/pulsematrix/data}"
DEST="${PULSE_BACKUP_DIR:-/mnt/backup/pulsematrix}"
CONTAINER="${PULSE_CONTAINER:-pulsematrix}"
DAY=$(date +%F)

if [ -n "${PULSE_BACKUP_MOUNT:-}" ]; then
  mountpoint -q "$PULSE_BACKUP_MOUNT" || { echo "$(date -Is) $PULSE_BACKUP_MOUNT not mounted, no backup"; exit 1; }
fi
mkdir -p "$DEST/db" "$DEST/fit"

# online backup inside the container (it has Python + sqlite; the host may not)
docker exec "$CONTAINER" python -c "
import glob, os, shutil, sqlite3
out = '/data/.backup'
shutil.rmtree(out, ignore_errors=True)
dbs = ['/data/pulse.db', '/data/accounts.db'] + sorted(glob.glob('/data/users/*/pulse.db'))
for db in dbs:
    if not os.path.exists(db):
        continue
    dst_path = os.path.join(out, os.path.relpath(db, '/data'))
    os.makedirs(os.path.dirname(dst_path), exist_ok=True)
    src = sqlite3.connect(db); dst = sqlite3.connect(dst_path)
    src.backup(dst); dst.close(); src.close()
    ok = sqlite3.connect(dst_path).execute('PRAGMA integrity_check').fetchone()[0]
    print(db, ok)
" > /tmp/pulse-backup-check.txt
grep -qv ' ok$' /tmp/pulse-backup-check.txt && { echo "$(date -Is) integrity check failed:"; cat /tmp/pulse-backup-check.txt; exit 1; }
N=$(wc -l < /tmp/pulse-backup-check.txt); rm -f /tmp/pulse-backup-check.txt
tar -C "$SRC/.backup" -czf "$DEST/db/pulse-$DAY.tar.gz.tmp" . && mv "$DEST/db/pulse-$DAY.tar.gz.tmp" "$DEST/db/pulse-$DAY.tar.gz"
rm -rf "$SRC/.backup"

# original FIT files never change: copy new ones, never delete
rsync -a --ignore-existing "$SRC/fit/" "$DEST/fit/"
for u in "$SRC"/users/*/fit; do
    [ -d "$u" ] || continue
    id=$(basename "$(dirname "$u")")
    mkdir -p "$DEST/users/$id/fit"
    rsync -a --ignore-existing "$u/" "$DEST/users/$id/fit/"
done

# keep 14 days of database snapshots (also the older single-file ones)
find "$DEST/db" \( -name 'pulse-*.tar.gz' -o -name 'pulse-*.db.gz' \) -mtime +14 -delete
echo "$(date -Is) ok: $N databases, $(du -h "$DEST/db/pulse-$DAY.tar.gz" | cut -f1), $(ls "$DEST/fit" | wc -l) fit files"
