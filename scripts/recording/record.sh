#!/bin/bash
# NVR 录制器：<n> 为摄像头标识（默认即 IP 尾号）
# 配置从 etc/cameras.list 读取：尾号 密码 [子码流URL模板] [主码流URL模板] [备注]
# URL 模板中 {cam}=尾号、{pw}=密码；两列旧格式自动套用默认海康子码流模板
set -u
N="$1"
BASE=/data/nvr
CONF="$BASE/etc/cameras.list"

CFG=$(awk -v n="$N" '$1==n && $0 !~ /^[[:space:]]*#/{print; exit}' "$CONF" 2>/dev/null)
[ -z "$CFG" ] && { echo "[record] no config for cam-$N"; exit 1; }
read -r _ PW SUB MAIN NOTE <<< "$CFG"
[ "$PW" = "-" ] && PW=""
[ "$SUB" = "-" ] && SUB=""

if [ -z "$SUB" ]; then
  [ -z "$PW" ] && { echo "[record] no password for cam-$N"; exit 1; }
  SUB='rtsp://admin:{pw}@<CAM_IP_PREFIX>.{cam}:554/Streaming/Channels/102'
fi
URL=${SUB//'{pw}'/$PW}
URL=${URL//'{cam}'/$N}

DIR="$BASE/recordings/cam-$N"
mkdir -p "$DIR"
exec /usr/bin/ffmpeg -nostdin -hide_banner -loglevel warning \
  -rtsp_transport tcp -timeout 15000000 -use_wallclock_as_timestamps 1 \
  -i "$URL" \
  -map 0 -c copy \
  -f segment -segment_time 600 -segment_format matroska \
  -reset_timestamps 1 -strftime 1 \
  "$DIR/%Y%m%d-%H%M%S.mkv"
