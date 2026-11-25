#!/bin/bash
# NVR 一键安装（在服务器上执行）：幂等
set -u
BASE=/data/nvr

echo "== 1. 目录与镜像 =="
bash "$BASE/bin/store-mount.sh"

echo "== 2. 权限 =="
chmod +x "$BASE/bin/"*.sh
chmod 600 "$BASE/etc/cameras.list"

echo "== 3. Web 环境 =="
if [ ! -x "$BASE/web/venv/bin/python" ]; then
  python3 -m venv "$BASE/web/venv"
  "$BASE/web/venv/bin/pip" install -q flask
fi

echo "== 4. systemd 单元 =="
cp "$BASE/etc/systemd/"*.service "$BASE/etc/systemd/"*.timer /etc/systemd/system/
systemctl daemon-reload
systemctl enable --now nvr-store-ready.service
sleep 1
systemctl enable --now nvr-repair.service
systemctl enable --now nvr-cleanup.timer nvr-health.timer nvr-web.service

echo "== 5. 录制实例 =="
n=0
while read -r num pw; do
  [ -z "$num" ] && continue
  case "$num" in '#'*) continue;; esac
  systemctl enable --now "nvr-rec@$num.service" && n=$((n+1))
done < <(grep -v '^\s*$' "$BASE/etc/cameras.list")
echo "enabled $n recorders"

echo "== 6. 防火墙 =="
ufw allow 8081/tcp comment 'NVR web' >/dev/null 2>&1 && ufw reload >/dev/null 2>&1
echo done
