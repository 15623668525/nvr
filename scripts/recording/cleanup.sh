#!/bin/bash
# 清理器：① 删除超过保留期的分段  ② 水位过高时从最旧开始删
# 严格配额的硬上限由回环镜像（1.2T）保证，本脚本保证水位平时不超过 85%
set -u
BASE=/data/nvr
M="$BASE/recordings"
RETENTION_MIN="${RETENTION_MIN:-2880}"   # 默认保留 2 天（2880 分钟）
HIGH=85
LOW=80

# 1) 年龄清理
find "$M" -mindepth 2 -name '*.mkv' -mmin +"$RETENTION_MIN" -delete 2>/dev/null

# 2) 水位清理
pct=$(df --output=pcent "$M" 2>/dev/null | tail -1 | tr -dc 0-9)
if [ -n "$pct" ] && [ "$pct" -ge "$HIGH" ]; then
  echo "[$(date '+%F %T')] watermark ${pct}% >= ${HIGH}%, deleting oldest" >> "$BASE/.logs/cleanup.log"
  find "$M" -mindepth 2 -name '*.mkv' -printf '%T@ %p\n' 2>/dev/null | sort -n | \
  while read -r _ f; do
    rm -f -- "$f"
    pct=$(df --output=pcent "$M" | tail -1 | tr -dc 0-9)
    [ -n "$pct" ] && [ "$pct" -le "$LOW" ] && break
  done
fi

# 3) 落盘磁盘状态（回放页读取）
df -k -P "$M" | tail -1 | awk -v now="$(date +%s)" \
  '{printf "{\"ts\":%s,\"total_kb\":%s,\"used_kb\":%s,\"free_kb\":%s,\"pct\":%s}\n", now, $2, $3, $4, ($3*100)/($2?$2:1)}' \
  > "$BASE/.logs/disk.json"
