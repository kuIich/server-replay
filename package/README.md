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

## Remote spectator hosting

By default the race machine hosts every mirror. To move the game and Content Manager listeners to a second
machine, unpack this same version on both. The race machine keeps the recorder, status and admin pages,
replay hooks and delay settings. The second machine needs Python and the package. It can run as an
unprivileged user without ACSM. Use the same `port_base` on both.

1. Generate a shared token once with `python3 -c "import secrets; print(secrets.token_hex(32))"`.
   Put the same value in both files below. Restrict read access to the service users.
2. Give the relay a TLS certificate valid for its hostname and create `relay.ini` beside `relay.py`.

   ```ini
   [relay]
   bind = 0.0.0.0
   port = 9899
   port_base = 9700
   cert = /etc/rac/fullchain.pem
   key = /etc/rac/privkey.pem
   token = <generated token>
   ```

3. Start `python3 relay.py --config relay.ini` in that directory. Allow the race host to reach TCP 9899.
   Forward the spectator ports to the relay, e.g. TCP and UDP 9700 and TCP 9780 for the first mirror.
   Keep the status page on the race host. On a shared machine, use a free set of spectator ports.
4. Add this section to the race machine's `spectator.ini` and restart the spectator service between sessions.

   ```ini
   [relay]
   enabled = true
   host = watch.example.org
   port = 9899
   token = <generated token>
   ```

   The host must match the certificate. For a private CA add `ca_file = /path/to/ca.pem`.
   Add `public_host` inside `[relay]` if viewers reach the relay at a different address.
5. Check `/status.json` on the race host. The **Spectate** links point to the relay after it acknowledges
   the session. **Join** still goes to the race host. Set `enabled = false` and restart to return to local hosting.

Each enabled mirror opens one outbound TLS connection. The publisher sends session state and events, then
streams one copy of position data while viewers are connected. Viewer counts can take a second to update.
On a connection loss the relay closes that mirror and viewers rejoin after automatic reconnection.
Recordings continue on the race host. A session change also requires viewers to rejoin.

## The servers page

`http://<your host>:9799/servers` is a page to show people: a card for every server with two buttons,
**Join** (the race server itself) and **Spectate** (its mirror, when a session is under way). Each card shows
what ACSM last set the server up for: the event name, track, drivers and up to three of its cars. It updates
itself every 15 seconds.

Everything the page loads is under `/servers/`, so it can sit on your own site as `https://club.example/servers`:
have your web server or tunnel pass the path `/servers` (and what is below it) on to port 9799, unchanged.
Nothing else on that port, the settings page included, is reachable that way. It is on at first; the
**Servers page** box on the settings page switches it off (everything under `/servers` then answers "not
found").

- **Car pictures** are the skin previews (`preview.jpg`) of the cars uploaded to ACSM, the skin of the first
  entry of each car. A car without previews on the server (most Kunos cars) is left out. If no pictures show,
  set `content_dir` in `spectator.ini` to the folder that holds `cars/`.
- **Logo**: the picture your ACSM pages use for the navigation bar, when Server Options, Custom CSS has
  `.navbar-brand { background-image: url(https://...) }`. Or set `logo = https://...` in the server's section
  of `spectator.ini`. Without one the card shows the server's label. The page is dark: use a logo that reads on
  a dark background.
- **Names**: a server name like `[RAC1] Race - https://club.example - Pacers at Tremblant` is shown as the
  group "Race" and the title "Pacers at Tremblant"; the bracket and the link are dropped.
- **Title**: `page_title` in `spectator.ini` (default "Race servers").
- **Join** uses the race server's own HTTP port, which viewers must be able to reach as drivers already do.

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
- A viewer's own car is visible to that viewer only, and race cars pass through it (needs Custom Shaders Patch
  in the viewer's game; without it a race car that pits into the same box touches it).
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
