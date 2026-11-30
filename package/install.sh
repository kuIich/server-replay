#!/bin/sh
# Installs the RAC spectator as a system service on a Linux host with systemd (ACSM without Docker, or ACSM
# in Docker with "network_mode: host"). Run it from where the package was unpacked, inside the ACSM folder:
#
#     sudo sh install.sh            install and start (again after an update: restarts it)
#     sudo sh install.sh --remove   stop and remove the service (the folder stays)
#
# It writes one file, /etc/systemd/system/rac-spectator.service, which runs spectator.py from this folder.
set -e
DIR=$(cd "$(dirname "$0")" && pwd)
UNIT=/etc/systemd/system/rac-spectator.service
[ "$(id -u)" = 0 ] || { echo "Run this as root: sudo sh $0 $*" >&2; exit 1; }
command -v systemctl >/dev/null || { echo "No systemd here. Start it by hand: sudo python3 $DIR/spectator.py" >&2; exit 1; }
if [ "$1" = "--remove" ]; then
  systemctl disable --now rac-spectator 2>/dev/null || true
  rm -f "$UNIT"
  systemctl daemon-reload
  echo "Removed the service. The folder $DIR is untouched."
  exit 0
fi
PY=$(command -v python3) || { echo "python3 is not installed (any version from 3.8)." >&2; exit 1; }
echo "Servers found:"
"$PY" "$DIR/spectator.py" --list
cat > "$UNIT" <<EOF
[Unit]
Description=RAC spectator: lets viewers watch the ACSM race servers without joining them
Documentation=file:$DIR/README.md
After=network-online.target docker.service

# Not part of ACSM: it only reads the race servers' network traffic, logs and settings.
# Stopping it affects nobody but viewers:   systemctl stop rac-spectator
[Service]
WorkingDirectory=$DIR
Environment=PYTHONUNBUFFERED=1
ExecStart=$PY $DIR/spectator.py
Restart=always
RestartSec=5
# never in the way of the race servers
Nice=10
CPUQuota=100%
MemoryMax=600M

[Install]
WantedBy=multi-user.target
EOF
systemctl daemon-reload
systemctl enable rac-spectator >/dev/null 2>&1
systemctl restart rac-spectator
sleep 3
systemctl --no-pager --lines=12 status rac-spectator || true
echo
echo "Installed. Log: journalctl -u rac-spectator -f"
echo "Open the ports shown above (game ports: TCP and UDP) for your viewers, and the status page port."
