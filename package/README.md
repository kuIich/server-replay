# RAC spectator

Lets people watch the sessions of your ACSM race servers **in their own game, without joining the race
server**. A viewer's game joins a "mirror" of the server instead and is shown the cars live, or as far behind
as you set.

- Viewers take no place on the race server and nothing they do reaches the race.
- Any number of viewers per server (30 by default): each sees the entry list plus only its own car, parked in a
  pit box.
- Nothing in ACSM is changed or configured. The spectator only *reads*: the drivers' car updates off the
  network, and ACSM's own race-control feed, logs and settings.

Works with: Assetto Corsa Server Manager (ACSM, single or multiserver) on **Linux**, with or without Docker.
Needs Python 3.8 or newer (no extra packages) or Docker. Viewers need Content Manager, and the track and cars.

## Install

1. Unpack the package inside your ACSM folder, so that you have `<ACSM folder>/rac-spectator/`. The ACSM
   folder is the one that holds `servers/` (multiserver) or `assetto/` and `config.yml` (single server).
2. Start it, one of:
   - **ACSM without Docker, or ACSM in Docker with `network_mode: host`** (host has Python and systemd):
     `sudo sh install.sh` installs and starts a system service.
   - **Docker only** (no Python on the host): `docker compose up -d` in this folder. Read the comments in
     `docker-compose.yml` first if your ACSM container maps its ports instead of using the host network.
   - **By hand**, to try it: `sudo python3 spectator.py`
3. Let viewers in: open or forward the ports it prints (`python3 spectator.py --list` shows them without
   starting anything). By default server 1 uses 9700 (TCP **and** UDP) and 9780 (TCP), server 2 uses 9701 and
   9781, and so on; the status page is on 9799 (TCP).
4. Give viewers the status page, `http://<your host>:9799/`. It lists the servers and has a "Watch in
   Content Manager" link for each one with a session. The link is
   `acmanager://race/online/join?ip=<your host>&httpPort=9780` (9781 for server 2, and so on).

## Switching servers on and off

The settings page is `http://<your host>:9799/admin`. It asks for a password (any user name): the one in
`data/admin_password.txt`, made up at the first start, or the `admin_password` you set in `spectator.ini`.
Per server:

- **Spectate**: people can watch this server. On for every server at first.
- **Record** and the session types (practice, qualifying, race): keep the recordings of those sessions when
  they end. Off at first. A kept recording stays in `data/journals/<server>/` for 14 days (`keep_days`); it
  is the complete session, about 50 to 100 MB for an hour of a full grid. This program does not turn it into a
  replay file; `on_recorded` in `spectator.ini` can hand each one to a tool that does.
- A server with neither ticked is left alone entirely.

Below the table is the **delay for viewers**, in seconds, for all servers: 0 is live; set a few seconds if you
do not want drivers to be fed live information by someone watching.

Changes apply at once and survive a restart. The page is plain HTTP: on the open internet put it behind your
web server's HTTPS, or keep port 9799 to yourself and hand viewers the join links directly.

## What viewers get

The same as a driver sees of the other cars: positions at the full rate, names, skins, laps and standings.
Every car update is passed on the moment the race server receives it, unless you set a delay. Their own car stands in a pit box no driver has used in the session.

- When the session changes (practice, qualifying, race) viewers are told and disconnected; they use the link
  again.
- A viewer's own car is visible to that viewer and solid: a race car that pits into the same box touches it.
- Wheel rotation is worked out from speed, and each car is shown late by its own driver's ping.

## Settings

All optional: copy `spectator.ini.example` to `spectator.ini`. The usual ones are `port_base` (when 9700-9799
is taken) and `public_host` (the address in the join links). Restart after a change
(`sudo systemctl restart rac-spectator`, or `docker compose restart`).

## Updating

Unpack the new package over the old folder and start it again. Your `spectator.ini` and everything in `data/`
(the on/off switches, the delay, the settings page password, recordings) are not part of the package, so they
stay as they are.

1. In the ACSM folder: `unzip -o rac-spectator-<version>.zip` (or `python3 -m zipfile -e <zip> .`).
2. `sudo sh rac-spectator/install.sh` (systemd), or `docker compose restart` in the folder (Docker).

Restarting disconnects whoever is watching, and a session that is being recorded goes on in the same
recording. `cat VERSION` in the folder, and the foot of the status page, say which version runs.

## Checking and removing

| | systemd | Docker |
|---|---|---|
| Log | `journalctl -u rac-spectator -f` | `docker compose logs -f` |
| Stop | `sudo systemctl stop rac-spectator` | `docker compose down` |
| Remove | `sudo sh install.sh --remove`, then delete this folder | `docker compose down`, then delete this folder |

A healthy log shows, per server, `capturing car updates on <interface>, UDP port ...` and
`connected to ws://127.0.0.1:.../api/race-control`, and `showing <session>` once a session runs.
`http://<your host>:9799/status.json` has the same as the status page for scripts.

It keeps its working files in `data/` in this folder: the settings, the password, and the sessions'
recordings (removed a few hours after the session unless recording is on for them). It makes no replay files.

## If it does not work

- **"Reading network packets was refused"**: it must run as root (`sudo`); in Docker the container needs
  `cap_add: NET_RAW` (it is in the compose file).
- **"No ACSM servers found"**: the folder is not inside the ACSM folder; move it, or set `acsm_dir`.
- **A server stays at "no session right now"** while people drive: the log tells why. `feed lost ... retrying`
  means ACSM's feed on 127.0.0.1 is not reachable from where the spectator runs (in Docker: not in the same
  network as ACSM).
- **Viewers cannot join**: the game port must be open for TCP *and* UDP, the HTTP port for TCP.
- **"port ... is taken"**: set another `port_base`.
