#!/bin/sh
# Deploys a commit of this repository to the race server.
#
#   deploy/push.sh [user@host] [revision]     default host: $RAC_SERVER or root@192.168.1.242, key $RAC_SSH_KEY
#                                             or ~/.ssh/rac_server; default revision: HEAD
#
# What is deployed is the commit (git archive), never uncommitted changes. On the server:
#   1. the commit is unpacked into a new release folder, /opt/server-replay.releases/<time>-<version>/,
#      with VERSION and PREVIOUS (the release it replaces), and checked there: every module imports and
#      every Python file compiles. If that fails, the release is removed and nothing live has changed.
#   2. /opt/server-replay, a link, is switched to the new release in one step (rename of a link);
#   3. client/rac_replay_detail.lua -> /var/www/html/replay-detail/ (what drivers' games download) and
#      docs/site/*.html -> /var/www/html/media/replay-docs/ (the public guide) are installed from it.
# The last four releases are kept; deploy/rollback.sh goes back to an earlier one (code and web files).
#
# The publisher and converter pick up changes with the next session. The recorder keeps running the old
# code until it is restarted; do that between sessions, it resumes a running session's journal:
#   ssh root@<server> systemctl restart rac-replay-recorder@RAC5
# Files under deploy/etc and deploy/usr are not copied by this script; see README.md.
set -e
HOST=${1:-${RAC_SERVER:-root@192.168.1.242}}
REV=${2:-HEAD}
KEY=${RAC_SSH_KEY:-$HOME/.ssh/rac_server}
cd "$(dirname "$0")/.."
COMMIT=$(git rev-parse --verify "$REV^{commit}")
VERSION=$(git describe --always "$COMMIT")
STAMP=$(date -u +%Y%m%d-%H%M%S)
if [ "$REV" = HEAD ] && [ -n "$(git status --porcelain -- '*.py' tools client docs/site)" ]; then
  echo "note: uncommitted changes are not deployed; deploying $VERSION" >&2
fi

git archive --format=tar "$COMMIT" -- ':(glob)*.py' tools client/rac_replay_detail.lua client/servers.json docs/site |
ssh -i "$KEY" "$HOST" "set -e
  R=/opt/server-replay.releases
  new=\$R/$STAMP-$VERSION
  trap 'rm -rf \$new; echo \"deploy failed: nothing was changed\" >&2' EXIT     # until the switch
  mkdir -p \$new
  tar xf - --no-same-owner -C \$new
  echo '$VERSION' > \$new/VERSION
  if ! (cd \$new && python3 -c 'import acreplay, acsm_log, cardata, detail, journal, make_replay, publish, recorder' &&
        python3 -m compileall -q . >/dev/null); then
    echo 'the release does not import or compile' >&2
    exit 1
  fi
  if [ -d /opt/server-replay ] && [ ! -L /opt/server-replay ]; then     # once: the folder becomes a link
    mv /opt/server-replay \$R/before-releases
    ln -s \$R/before-releases /opt/server-replay
  fi
  readlink /opt/server-replay > \$new/PREVIOUS
  ln -sfn \$new /opt/server-replay.switch
  mv -T /opt/server-replay.switch /opt/server-replay
  trap - EXIT
  install -d -m 755 /var/www/html/replay-detail /var/www/html/media/replay-docs
  install -m 644 \$new/client/rac_replay_detail.lua /var/www/html/replay-detail/rac_replay_detail.lua
  install -m 644 \$new/client/servers.json /var/www/html/replay-detail/servers.json
  install -m 644 \$new/docs/site/*.html /var/www/html/media/replay-docs/
  ls -dt \$R/*/ | tail -n +5 | xargs -r rm -rf                            # keep the last four
  echo \"live: \$new (was \$(cat \$new/PREVIOUS))\""

echo "deployed $VERSION to $HOST"
