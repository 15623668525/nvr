#!/bin/bash
# 断电恢复：修复/丢弃损坏的末段分段（mkv 尾部截断保护）
# 注意：正在写入的分段在创建瞬间为 0 字节、写入中 ffprobe 也可能失败，
#       故所有删除动作都加 -mmin 守卫，只处理 5 分钟以上未变动的文件（避免删掉活跃段）
set -u
BASE=/data/nvr
M="$BASE/recordings"
LOG="$BASE/.logs/repair.log"
for d in "$M"/cam-*; do
  [ -d "$d" ] || continue
  # 0 字节且 5 分钟未变动 → 残件，删除
  find "$d" -name '*.mkv' -size 0 -mmin +5 -delete 2>/dev/null
  latest=$(ls -t "$d"/*.mkv 2>/dev/null | head -1)
  [ -z "$latest" ] && continue
  # 活跃段（5 分钟内仍在写入）不校验、不删除
  find "$latest" -mmin -5 | grep -q . && continue
  if ! ffprobe -v error -i "$latest" >/dev/null 2>&1; then
    echo "[$(date '+%F %T')] removed corrupt tail: $latest" >> "$LOG"
    rm -f -- "$latest"
  fi
done
