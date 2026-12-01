#!/usr/bin/env bash
# إعداد خادم Ubuntu 24.04 (Oracle Cloud Always Free أو أي خادم مماثل) لتشغيل راصد اعتماد.
# الاستخدام (على الخادم، من مجلد المشروع):  sudo bash deploy/oracle-setup.sh
set -euo pipefail

echo "== 1) Docker"
if ! command -v docker >/dev/null; then
  apt-get update -y
  apt-get install -y ca-certificates curl
  install -m 0755 -d /etc/apt/keyrings
  curl -fsSL https://download.docker.com/linux/ubuntu/gpg -o /etc/apt/keyrings/docker.asc
  echo "deb [arch=$(dpkg --print-architecture) signed-by=/etc/apt/keyrings/docker.asc] https://download.docker.com/linux/ubuntu $(. /etc/os-release && echo $VERSION_CODENAME) stable" > /etc/apt/sources.list.d/docker.list
  apt-get update -y
  apt-get install -y docker-ce docker-ce-cli containerd.io docker-compose-plugin
fi
systemctl enable --now docker

echo "== 2) ملف swap بحجم 2 ج.ب (يحمي Chromium على الأجهزة الصغيرة)"
if ! swapon --show | grep -q /swapfile; then
  fallocate -l 2G /swapfile && chmod 600 /swapfile && mkswap /swapfile && swapon /swapfile
  grep -q '/swapfile' /etc/fstab || echo '/swapfile none swap sw 0 0' >> /etc/fstab
fi

echo "== 3) فتح المنفذين 80 و443 في الجدار الناري للنظام"
# صور Oracle لـ Ubuntu تحوي قواعد iptables تمنع ما عدا SSH. (افتح المنفذين أيضًا في Security List للشبكة VCN.)
if command -v iptables >/dev/null; then
  for p in 80 443; do
    iptables -C INPUT -p tcp --dport $p -j ACCEPT 2>/dev/null || iptables -I INPUT 5 -p tcp --dport $p -j ACCEPT
  done
  command -v netfilter-persistent >/dev/null && netfilter-persistent save || true
fi

echo "== 4) مجلد الأسرار خارج المستودع"
install -d -m 700 -o 10001 -g 10001 /etc/rased

echo "== 5) المنطقة الزمنية للنظام"
timedatectl set-timezone Asia/Riyadh || true

cd "$(dirname "$0")"
[ -f .env ] || { cp .env.example .env; echo "!! عدّل deploy/.env (RASED_DOMAIN وRASED_PUBLIC_URL) ثم أعد التشغيل"; exit 0; }

echo "== 6) البناء والتشغيل"
docker compose up -d --build
docker compose ps
echo
echo "التالي:"
echo "  docker compose exec web python -m rased set-password"
echo "  docker compose exec web python -m rased vapid --contact mailto:you@example.com"
echo "  docker compose exec worker python -m rased doctor"
