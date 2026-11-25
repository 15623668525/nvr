#!/bin/bash
# 健康巡检：每路最新分段的年龄；结果写 health.json 供回放页展示
set -u
BASE=/data/nvr
M="$BASE/recordings"
OUT="$BASE/.logs/health.json"
now=$(date +%s)
first=1
{
  echo -n "{"
  for d in "$M"/cam-*; do
    [ -d "$d" ] || continue
    n=${d##*/cam-}
    latest=$(ls -t "$d"/*.mkv 2>/dev/null | head -1)
    if [ -z "$latest" ]; then
      state="no_data"; age=999999; last=""
    else
      age=$(( now - $(stat -c %Y "$latest") ))
      last=$(basename "$latest")
      if   [ "$age" -le 900 ];  then state="ok"
      elif [ "$age" -le 1800 ]; then state="warn"
      else                           state="error"
      fi
    fi
    [ $first -eq 0 ] && echo -n ","
    first=0
    printf '"cam-%s":{"state":"%s","age_sec":%s,"last":"%s"}' "$n" "$state" "$age" "$last"
  done
  printf ',"ts":%s}' "$now"
} > "$OUT.tmp" 2>/dev/null && mv "$OUT.tmp" "$OUT"
