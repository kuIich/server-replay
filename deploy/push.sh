#!/bin/sh
# Copies the code from this folder to the race server, after backing up what is there (the last three
# backups are kept in /var/lib/server-replay/code-backup-<time>):
#   *.py and tools/          -> /opt/server-replay/
#   client/rac_replay_detail.lua -> /var/www/html/replay-detail/ (what drivers' games download)
#   docs/site/*.html         -> /var/www/html/media/replay-docs/ (the public guide and CSP data tables)
# and writes the git version to /opt/server-replay/VERSION.
#
#   deploy/push.sh [user@host]          default: $RAC_SERVER or root@192.168.1.242, key $RAC_SSH_KEY or ~/.ssh/rac_server
#
# The publisher and converter pick up changes with the next session. The recorder keeps running the old
# code until it is restarted; do that between sessions, it resumes a running session's journal:
#   ssh root@<server> systemctl restart rac-replay-recorder@RAC5
# Files under deploy/etc and deploy/usr are not copied by this script; see README.md.
set -e
HOST=${1:-${RAC_SERVER:-root@192.168.1.242}}
KEY=${RAC_SSH_KEY:-$HOME/.ssh/rac_server}
cd "$(dirname "$0")/.."
VERSION=$(git describe --always --dirty 2>/dev/null || echo unversioned)
STAMP=$(date -u +%Y%m%d-%H%M%S)

ssh -i "$KEY" "$HOST" "set -e
  b=/var/lib/server-replay/code-backup-$STAMP
  mkdir -p \$b
  cp -a /opt/server-replay/. \$b/
  cp -p /var/www/html/replay-detail/rac_replay_detail.lua \$b/web-rac_replay_detail.lua
  ls -dt /var/lib/server-replay/code-backup-* | tail -n +4 | xargs -r rm -rf     # keep the last three
  echo backup: \$b"

tar cf - ./*.py tools client/rac_replay_detail.lua docs/site | ssh -i "$KEY" "$HOST" "set -e
  cd /opt/server-replay
  tar xf - --no-same-owner
  echo '$VERSION' > VERSION
  python3 -c 'import acreplay, acsm_log, cardata, detail, journal, make_replay, publish, recorder'
  install -m 644 client/rac_replay_detail.lua /var/www/html/replay-detail/rac_replay_detail.lua
  install -d -m 755 /var/www/html/media/replay-docs
  install -m 644 docs/site/*.html /var/www/html/media/replay-docs/"

echo "deployed $VERSION to $HOST"
