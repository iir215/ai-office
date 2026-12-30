#!/usr/bin/env bash
# Daily backup of everything that is not in git: the database, uploaded media and the POS reader
# session. Keeps 14 days on the server; the copy that matters is the one pulled OFF the server
# (scripts/server/pull_backup.ps1 on the owner's PC, or rclone to cloud storage).
#
# Install (as the app user):   crontab -e   and add
#   30 3 * * * /home/ubuntu/ai-office/scripts/server/backup.sh >> /home/ubuntu/backups/backup.log 2>&1
set -euo pipefail

APP_DIR="${APP_DIR:-$HOME/ai-office}"
OUT_DIR="${OUT_DIR:-$HOME/backups}"
KEEP_DAYS="${KEEP_DAYS:-14}"
STAMP="$(date -u +%Y-%m-%d_%H%M)"
mkdir -p "$OUT_DIR"
cd "$APP_DIR"

# 1. Database (consistent dump, compressed).
docker compose exec -T postgres pg_dump -U aion -d aion --no-owner --clean --if-exists \
  | gzip -9 > "$OUT_DIR/db_$STAMP.sql.gz.part"
mv "$OUT_DIR/db_$STAMP.sql.gz.part" "$OUT_DIR/db_$STAMP.sql.gz"

# 2. Files written by the app (photo library, videos, uploads, camera data, POS session).
tar -czf "$OUT_DIR/files_$STAMP.tar.gz.part" --ignore-failed-read \
  backend/app/static/assets backend/app/static/videos backend/app/static/images \
  backend/employee_photos backend/employee_sightings backend/pos_session \
  backend/.env .env 2>/dev/null || true
mv "$OUT_DIR/files_$STAMP.tar.gz.part" "$OUT_DIR/files_$STAMP.tar.gz"
chmod 600 "$OUT_DIR"/*_"$STAMP".*

# 3. Sanity check: an empty or tiny dump means something is wrong.
size=$(stat -c %s "$OUT_DIR/db_$STAMP.sql.gz")
if [ "$size" -lt 10000 ]; then echo "$(date -u) WARNING: db dump only $size bytes"; fi

find "$OUT_DIR" -name 'db_*.sql.gz' -mtime +"$KEEP_DAYS" -delete
find "$OUT_DIR" -name 'files_*.tar.gz' -mtime +"$KEEP_DAYS" -delete
echo "$(date -u) backup ok: db $size bytes, $(du -sh "$OUT_DIR" | cut -f1) total"
