#!/bin/sh
# Goes back to an earlier release that deploy/push.sh left on the server: the code, the CSP script
# drivers download and the guide pages, all as they were in that release.
#
#   deploy/rollback.sh [user@host] [release folder]     default: the release the live one replaced (PREVIOUS)
#   deploy/rollback.sh [user@host] --list               the releases kept, newest first
#
# Restart the recorders afterwards (between sessions) if the recorder changed.
set -e
HOST=${1:-${RAC_SERVER:-root@192.168.1.242}}
TO=${2:-}
KEY=${RAC_SSH_KEY:-$HOME/.ssh/rac_server}
ssh -i "$KEY" "$HOST" "set -e
  R=/opt/server-replay.releases
  cur=\$(readlink /opt/server-replay)
  if [ '$TO' = --list ]; then
    for d in \$(ls -dt \$R/*/); do d=\${d%/}; echo \"\$d  \$(cat \$d/VERSION 2>/dev/null)\$([ \$d = \$cur ] && echo '  (live)')\"; done
    exit 0
  fi
  to='$TO'
  [ -n \"\$to\" ] || to=\$(cat \$cur/PREVIOUS)
  [ -f \$to/recorder.py ] || { echo \"no release at \$to\" >&2; exit 1; }
  ln -sfn \$to /opt/server-replay.switch
  mv -T /opt/server-replay.switch /opt/server-replay
  [ -f \$to/client/rac_replay_detail.lua ] && install -m 644 \$to/client/rac_replay_detail.lua /var/www/html/replay-detail/rac_replay_detail.lua
  [ -d \$to/docs/site ] && install -m 644 \$to/docs/site/*.html /var/www/html/media/replay-docs/
  echo \"live: \$to (\$(cat \$to/VERSION 2>/dev/null)), was \$cur\""
