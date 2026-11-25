#!/bin/bash
# 确保 1.2T 严格配额镜像存在并挂载（幂等，可重复执行）
set -u
BASE=/data/nvr
IMG="$BASE/.store/store.img"
M="$BASE/recordings"

mkdir -p "$BASE/.store" "$M" "$BASE/bin" "$BASE/etc" "$BASE/web" "$BASE/webcache" "$BASE/.logs"

if [ ! -f "$IMG" ]; then
  fallocate -l 1200G "$IMG"
fi
if ! blkid "$IMG" >/dev/null 2>&1; then
  mkfs.ext4 -q -F -m 1 -L NVR "$IMG"
fi
if ! mountpoint -q "$M"; then
  mount -o loop "$IMG" "$M"
fi
if ! grep -q "$IMG" /etc/fstab; then
  echo "$IMG $M ext4 loop,nofail 0 2" >> /etc/fstab
fi
exit 0
