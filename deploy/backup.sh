#!/usr/bin/env bash
# نسخة احتياطية لقاعدة البيانات (التقييمات والإعدادات والسجل) — للنقل إلى مزود آخر أو الاستعادة.
# الاستخدام:  bash deploy/backup.sh            → backups/rased-YYYYmmdd-HHMM.db
# الاستعادة: اتّبع خطوات استعادة قاعدة البيانات في README.md.
set -euo pipefail
cd "$(dirname "$0")"
mkdir -p ../backups
out="../backups/rased-$(date +%Y%m%d-%H%M).db"
docker compose exec -T worker python -c "import sqlite3;s=sqlite3.connect('/data/rased.db');d=sqlite3.connect('/tmp/b.db');s.backup(d);d.close()"
docker compose cp worker:/tmp/b.db "$out"
echo "تم: $out  (الأسرار في /etc/rased تُنقل يدويًا وبأمان، لا تُضمَّن هنا)"
