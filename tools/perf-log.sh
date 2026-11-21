#!/bin/sh
# One line a minute per recorder (every /etc/server-replay/<label>.env) until the given UTC time:
# recorder CPU and memory, connected drivers, replay-detail uploads and the bytes they took (request
# line and headers included, as Apache received them from Cloudflare), journal size, host load.
# Next to it, pidstat writes every busy process each minute, to explain load peaks.
#
#   perf-log.sh 2359          (run detached: systemd-run --unit rac-perf-log perf-log.sh 2359)
#
# Output: /var/lib/server-replay/perf-<UTC date>.csv and pidstat-<UTC date>.txt. Needs the
# replay-detail log format with %I %O at the end (deploy/etc/apache2/conf-available/rac-replay-detail.conf).
until=$1
day=$(date -u +%Y%m%d)
out=/var/lib/server-replay/perf-$day.csv
log=/var/log/apache2/replay-detail.log
[ -f "$out" ] || echo "utc,label,recorder_cpu_s,recorder_rss_mb,publish_procs,load1,cpu_busy_pct,clients,journal_mb,detail_mb,uploads_min,upload_bytes_min" > "$out"
LC_ALL=C S_TIME_FORMAT=ISO pidstat -u -r -h 60 > /var/lib/server-replay/pidstat-$day.txt &
pidstat_pid=$!
trap 'kill $pidstat_pid 2>/dev/null' EXIT INT TERM
prev_total=0; prev_idle=0
while [ "$(date -u +%H%M)" -lt "$until" ]; do
  set -- $(head -1 /proc/stat); total=$(( $2+$3+$4+$5+$6+$7+$8 )); idle=$5
  busy=$( [ $prev_total -gt 0 ] && echo $(( 100*((total-prev_total)-(idle-prev_idle))/(total-prev_total) )) || echo "")
  prev_total=$total; prev_idle=$idle
  now=$(date -u +%H:%M); minute=$(date -u -d "-1 min" +%d/%b/%Y:%H:%M)
  load=$(cut -d" " -f1 /proc/loadavg)
  pub=$(pgrep -fc "make_replay.py|publish.py")
  for env in /etc/server-replay/*.env; do
    label=$(basename "$env" .env)
    pid=$(systemctl show -p MainPID --value "rac-replay-recorder@$label")
    cpu=$(awk '{printf "%.1f", ($14+$15)/100}' /proc/$pid/stat 2>/dev/null)
    rss=$(awk '/VmRSS/{printf "%.0f", $2/1024}' /proc/$pid/status 2>/dev/null)
    dir=$(sed -n 's/^SERVER_DIR=//p' "$env")
    port=$(sed -n 's/^HTTP_PORT=//p' "$dir/assetto/cfg/server_cfg.ini" | tr -d '\r')
    clients=$(curl -s -m5 "http://127.0.0.1:$port/INFO" | python3 -c "import json,sys;print(json.load(sys.stdin)['clients'])" 2>/dev/null)
    j=$(ls -td /var/lib/server-replay/journals/$label/*/ 2>/dev/null | head -1)
    jmb=$( [ -n "$j" ] && du -sm "$j" | cut -f1 ); dmb=$( [ -n "$j" ] && du -sm "$j/detail.bin" 2>/dev/null | cut -f1 )
    set -- $(grep -F "[$minute" "$log" | grep -F "POST /replay-detail/$label " | awk '{n++; b+=$(NF-1)} END {print n+0, b+0}')
    echo "$now,$label,$cpu,$rss,$pub,$load,$busy,$clients,${jmb:-0},${dmb:-0},$1,$2" >> "$out"
  done
  sleep 60
done
