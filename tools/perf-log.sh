#!/bin/sh
# One line a minute until the given UTC time: recorder CPU/memory, publish jobs, load, drivers, data size.
until=$1; out=/var/lib/server-replay/perf-$(date -u +%Y%m%d).csv
[ -f "$out" ] || echo "utc,recorder_cpu_s,recorder_rss_mb,publish_procs,load1,cpu_busy_pct,clients,journal_mb,detail_mb,uploads_min" > "$out"
prev_total=0; prev_idle=0
while [ "$(date -u +%H%M)" -lt "$until" ]; do
  pid=$(systemctl show -p MainPID --value rac-replay-recorder@RAC5)
  cpu=$(awk "{printf \"%.1f\", (\$14+\$15)/100}" /proc/$pid/stat 2>/dev/null)
  rss=$(awk "/VmRSS/{printf \"%.0f\", \$2/1024}" /proc/$pid/status 2>/dev/null)
  pub=$(pgrep -fc "make_replay.py|publish.py")
  set -- $(head -1 /proc/stat); total=$(( $2+$3+$4+$5+$6+$7+$8 )); idle=$5
  busy=$( [ $prev_total -gt 0 ] && echo $(( 100*((total-prev_total)-(idle-prev_idle))/(total-prev_total) )) || echo "")
  prev_total=$total; prev_idle=$idle
  clients=$(curl -s -m5 http://127.0.0.1:9085/INFO | python3 -c "import json,sys;print(json.load(sys.stdin)[\"clients\"])" 2>/dev/null)
  j=$(ls -td /var/lib/server-replay/journals/RAC5/*/ | head -1)
  jmb=$(du -sm "$j" | cut -f1); dmb=$(du -sm "$j/detail.bin" 2>/dev/null | cut -f1)
  ups=$(grep -c "$(date -u -d "-1 min" +%d/%b/%Y:%H:%M).*POST /replay-detail/RAC5" /var/log/apache2/access.log)
  echo "$(date -u +%H:%M),$cpu,$rss,$pub,$(cut -d" " -f1 /proc/loadavg),$busy,$clients,$jmb,${dmb:-0},$ups" >> "$out"
  sleep 60
done
