# Server replays for Assetto Corsa

Records whole sessions on the Retro Auto Club race servers and publishes them as `.acreplay` files that
the game and Content Manager open, at `https://www.retroauto.club/media/replays/`.

## How it works

```
 drivers' games ──UDP car updates──▶ race server (ACSM instance)
        │                                  │ race-control websocket: sessions, drivers, laps
        │                                  ▼
        │                     recorder.py (one per server, systemd)
        │                       · reads the car updates passively off the network (30 Hz)
        │                       · writes a journal per session (journal.py)
        │                       · adds splits, cuts, damage, tyres, pit from ACSM's session log (acsm_log.py)
        └─CSP script uploads─▶  · stores own-car detail uploads in the journal (detail.py)
          (client/rac_replay_detail.lua,      │ session ends
           via Apache /replay-detail/<label>) ▼
                              publish.py ─▶ make_replay.py + acreplay.py + cardata.py ─▶ zipped .acreplay
                                                                                         + index.html
```

* **Every car** gets what the game protocol carries: position, rotation, speed, gear, rpm, steering,
  throttle, brake lights, wheel slip flags.
* **Drivers whose game runs the CSP script** (on by default, they choose Full / No pedals / Off in the chat
  app's extras menu, "Replay detail") also get their real wheels and suspension, pedals, tyre load and slip
  (scrub sound, dust), damage and dirt.

## Files

| Path | What |
|---|---|
| `acreplay.py` | `.acreplay` reader and writer. Its docstring is the format reference. |
| `cardata.py` | Reads wheel positions, tyre radius, steering ratio and wing count from a car's `data.acd` or `data/`. |
| `journal.py` | The recording journal format (`rac-replay-journal/1`): writer and reader. |
| `acsm_log.py` | Reads ACSM's session log: splits, laps with cuts, damage, tyre changes, pit, push-to-pass. |
| `detail.py` | The CSP script's upload format (version 3; version 2 still read) and its storage in `detail.bin`. |
| `make_replay.py` | Journal → `.acreplay` files (clock alignment, steering decode, own-car detail, hourly split). |
| `recorder.py` | Records one ACSM server instance (Linux, root: packet capture). |
| `publish.py` | Converts, zips and publishes a finished session (`publish.json` in the journal says how it went); daily retention; rebuilds the index page. |
| `client/rac_replay_detail.lua` | The CSP online script the race server hands to drivers' games. |
| `client/servers.json` | The recorder labels a viewer's Replay Scrubber may ask for live windows (see "Live windows for viewers"); installed next to the script by `push.sh`. |
| `client/RacDetailTest/` | Offline CSP app that runs the same script and saves its uploads to a file (testing only). |
| `tools/` | Calibration and test helpers; each file says what it does. `perf-log.sh` logs recorder load once a minute. `csp_replay_data.py` decodes the CSP section of any replay; `replay_fields_match.py` matches it against a log from the RacReplayFieldLogger test app. |
| `docs/site/` | The public guide (`index.html`) and CSP data tables, deployed to `https://www.retroauto.club/media/replay-docs/`. Keep them in step with this README and `docs/csp-replay-data.md`. |
| `docs/csp-replay-data.md` | What CSP stores in replays (per frame, per car, app streams) and what a driver's game sends to the server, with how sure each field is. |
| `tests/` | `run_all.py` runs them all. `test_replay.py` (writer), `test_standings.py` (leaderboard snapshots), `test_client.py` (CSP script in LuaJIT), `test_test_app.py` (the offline app), `test_recorder.py` (which uploads the recorder accepts, which journal a session goes to), `test_publish.py` (the replay page, failed republishes), `test_split.py` (how a session is split into files), `test_crew.py` (car names after a driver swap), `test_acsm_log.py` (the session log, laps from both feeds), `test_time.py` (time of day), `test_live.py` (the recorder's GET /info and /live for viewers). |
| `deploy/` | `push.sh` and `rollback.sh`, and copies of the server's systemd units, env files, Apache config and wrapper, at their server paths. |
| `docs/history/` | The hand-off notes written while this was built (findings, dead ends, calibration results): dated evidence, not instructions. What to do now is in this README. |

## Running the tests

```
python -m venv venv && venv/Scripts/pip install -r requirements.txt      # Linux: venv/bin/pip
venv/Scripts/python tests/run_all.py                                       # each test also runs on its own
```

`run_all.py` skips the two LuaJIT tests when `lupa` is missing (the server has no lupa). Passed on 28 Nov 2026
with: Windows 11, Python 3.14, numpy 2.5.5, websockets 17.4, lupa 2.8; and on the server (Ubuntu 24.04,
Python 3.12.3, apt's python3-numpy 1.26.4 and python3-websockets 10.4, no lupa).

A full check of a change to the converter: run `make_replay.py` on a few journals before and after and
compare the files (`cmp`); anything that differs has to be explained. For anything about how the game or
CSP shows a replay, the only real test is opening it in game, on both an old (0.2.11) and a current CSP.

## Deploying

```
deploy/push.sh                       # the committed HEAD: code, the CSP script, the guide pages
ssh root@<server> systemctl restart rac-replay-recorder@RAC5     # only if recorder/journal/detail changed, between sessions
```

`push.sh` (see its header) unpacks the commit into a new release folder on the server, checks that it imports
and compiles there, and only then switches `/opt/server-replay` (a link) to it; a failed check changes
nothing. Uncommitted changes are never deployed. The last four releases stay on the server.

Rolling back: `deploy/rollback.sh` goes back to the release before the live one (code, CSP script and guide
pages); `deploy/rollback.sh <host> --list` shows the releases, `deploy/rollback.sh <host> <release folder>`
picks one. Restart the recorders afterwards if the recorder changed.

Republishing finished sessions with new converter code:
`ssh root@<server> /usr/local/sbin/rac-replay-publish /var/lib/server-replay/journals/RAC5/<session folder> RAC5`.
A failed publish leaves the files published before in place, and the journal's `publish.json` says what went
wrong. `rac-replay-publish --unpublished` lists finished sessions whose publish failed or never ran, and the
daily prune warns about them in its log (`journalctl -u rac-replay-prune`) before their journals are 14 days old.

### Live windows for viewers

A viewer running the Replay Scrubber (Racing Suite, `apps/lua/RacingSuite/ReplayScrubber`) can take its rolling clips
from the server instead of pressing CSP's save-clip hotkey (Settings > Clips > Source > "From the server"). The app
reads `https://www.retroauto.club/replay-detail/servers.json`, asks each label's `/replay-detail/<label>/info` and
picks the recorder whose `udp_port` is the server it is on (and whose track agrees), then every 20 s downloads
`/replay-detail/<label>/live?seconds=60`: the last minute of the running session as an `.acreplay` (every entry-list
slot, 60 ms frames, generic wheels, no CSP section) with headers `X-Replay-End-Age-Ms`, `X-Replay-Frames` and
`X-Replay-Interval-Ms`. The recorder builds it from the journal on disk in a worker thread, one at a time (429 while
busy, 503 when nothing is recorded). Every entry-list slot is written (the app matches the file to its own car list), so a 60 s window is about 0.3 MB per slot: 8 MB for a 28-slot server, built in 0.3 s (measured 30 Nov on a RAC1 race journal). At the default 20 s cadence that is about 0.4 MB/s per viewer. No Apache change: the existing
`<Location>` proxies GETs as well. A new label needs a line in `client/servers.json` and a deploy (`push.sh` installs
it). `tests/test_live.py` checks the endpoints; `apps/lua/RacingSuite/tools/check_sources.py` the app side.

### Server layout

| Server path | What |
|---|---|
| `/opt/server-replay` | A link to the live release, `/opt/server-replay.releases/<time>-<version>/` (`VERSION` says which commit, `PREVIOUS` which release it replaced). Until the first deploy with releases it was a plain folder; that one is kept as `before-releases`. |
| `/etc/systemd/system/rac-replay-recorder@.service` | One recorder per server label: `systemctl enable --now rac-replay-recorder@RAC5`. |
| `/etc/server-replay/<label>.env` | `SERVER_DIR` (the ACSM instance folder; `SERVER_04` is RAC5) and recorder options. |
| `/etc/systemd/system/rac-replay-prune.{service,timer}` | Daily retention at 05:15: journals 14 days, published replays up to 20 GB. |
| `/usr/local/sbin/rac-replay-publish` | Wrapper the recorder runs when a session ends. |
| `/etc/apache2/conf-available/rac-replay-detail.conf` | Proxies `/replay-detail/<label>` to the recorder's `--detail-port`; one `<Location>` per server. The site config also has `CustomLog ${APACHE_LOG_DIR}/replay-detail.log rac_replay_detail env=rac_replay_detail`. |
| `/var/www/html/replay-detail/rac_replay_detail.lua` | The CSP script as drivers' games download it. |
| `/var/www/html/replay-detail/servers.json` | The recorder labels (from `client/servers.json`); a viewer's Replay Scrubber reads it first, then `/replay-detail/<label>/info`. |
| `/var/lib/server-replay/journals/<label>/` | Recordings, one folder per session; `session.json` gets `finished_unix` when the session ends, and the publisher writes `publish.json`. |
| `/var/lib/server-replay/cars/` | Replay-only car data (`data.acd`) for cars the race servers carry without one, e.g. `ks_lotus_3_eleven`. Never put these in the race servers' own content: a `data.acd` there turns on checksums for that car. |
| `/var/www/html/media/replays/` | Published replays and `index.html`. |

### Adding a server

1. `/etc/server-replay/<label>.env` with its `SERVER_DIR` and `--detail-port 1840N`, N being the `SERVER_0N` number (RAC1 = 18400, RAC5 = 18404, RAC6 = 18405).
2. A `<Location "/replay-detail/<label>">` block in the Apache config, then `systemctl reload apache2`.
3. `systemctl enable --now rac-replay-recorder@<label>`.
4. In each ACSM event that should collect detail: set "Required Minimum CSP Version" (2144 or later; the club
   uses 2651) and add to the CSP extra options, header written literally as `[SCRIPT_...]`:

   ```ini
   [SCRIPT_...]
   SCRIPT = 'https://www.retroauto.club/replay-detail/rac_replay_detail.lua?v=24'
   UPLOAD_URL = 'https://www.retroauto.club/replay-detail/<label>'
   ```

   Without the required CSP version, CSP never runs the script; with any other section name, neither.
   Restart the event in ACSM for changes to apply.

### A new host, or rebuilding this one

The recorder runs on the machine that runs the ACSM instances (it reads their folders and session logs and
captures the game traffic on its network interface, `eth0` here), as root. Apache serves the replay page and
proxies the uploads; Cloudflare sits in front of it (the recorder takes the sender's address from
`CF-Connecting-IP`, else `X-Forwarded-For`, else the connection).

1. Packages (Ubuntu 24.04): `apt install python3 python3-numpy python3-websockets tcpdump apache2`, then
   `a2enmod proxy proxy_http`.
2. From the PC: `deploy/push.sh root@<host>`. It creates the release, the `/opt/server-replay` link and the
   web folders for the CSP script and the guide.
3. The files under `deploy/` at their paths, with these modes:

   ```
   install -m 644 deploy/etc/systemd/system/rac-replay-*  /etc/systemd/system/
   install -d -m 755 /etc/server-replay && install -m 644 deploy/etc/server-replay/<label>.env /etc/server-replay/
   install -m 755 deploy/usr/local/sbin/rac-replay-publish /usr/local/sbin/
   install -m 644 deploy/etc/apache2/conf-available/rac-replay-detail.conf /etc/apache2/conf-available/
   install -d -m 755 /var/lib/server-replay/cars /var/www/html/media/replays
   a2enconf rac-replay-detail
   ```

   and in the site config (`000-default.conf`) next to its own `CustomLog`:
   `CustomLog ${APACHE_LOG_DIR}/replay-detail.log rac_replay_detail env=rac_replay_detail`.
   Copy replay-only car data into `/var/lib/server-replay/cars/` from the old host or a backup.
4. `apache2ctl configtest && systemctl reload apache2`, then
   `systemctl daemon-reload && systemctl enable --now rac-replay-prune.timer rac-replay-recorder@<label>`.

Smoke test, before anyone drives:

| Check | Expected |
|---|---|
| `journalctl -u rac-replay-recorder@<label> -n 20` | `capturing car updates on eth0, UDP port …`, `detail uploads on 127.0.0.1:1840N`, `connected to ws://127.0.0.1:…/api/race-control`, then `new session …` or `resuming session …` |
| `curl -s -o /dev/null -w '%{http_code}' -X POST --data-binary '' https://www.retroauto.club/replay-detail/<label>` | `400`, and the recorder logs `detail upload … rejected: bad upload size 0` (the recorder answered). `404`: the `<Location>` is missing; `502`/`503`: the recorder is not listening on its port |
| `curl -sI https://www.retroauto.club/replay-detail/rac_replay_detail.lua` | `200` |
| `rac-replay-publish --index`, then the replay page | the page, with whatever is published |
| after the first session someone drove | its folder in `/var/lib/server-replay/journals/<label>/` has `publish.json` with `"ok": true`, the page lists it, and `rac-replay-publish --unpublished` prints nothing |

When something goes wrong:

* **A bad deploy:** `deploy/rollback.sh`, then restart the recorders between sessions if the recorder changed.
* **The recorder stopped or crashed during a session:** `systemctl restart rac-replay-recorder@<label>`; it
  resumes that session's journal (a finished journal is never reopened; a session that starts again gets a
  new folder, `…-2` if the start time is the same).
* **A publish failed:** `rac-replay-publish --unpublished` shows it and why; fix the cause, then
  `rac-replay-publish <journal folder> <label>`.
* **The replay page is wrong or missing:** `rac-replay-publish --index` rebuilds it from what is published.
* **The disk fills up:** the daily prune prints a warning at 80 %; published replays are capped at 20 GB and
  journals kept 14 days (`publish.py`, `KEEP_JOURNAL_DAYS`, `MAX_PUBLISHED_BYTES`).

## Things that are easy to get wrong

* CSP 0.2.11 crashes on a replay with a CSP section unless the standings table has one more group than
  its count field implies (see `acreplay.py`). Club drivers run CSP 0.2.11, 0.3.0 and 0.3.2.
* Lua UI text for older CSP must be plain strings: a `{title, tooltip}` table shows as `table: 0x...`.
* Tyre dust needs an `EXT_PERCAR_v7` record per car; timeline lap marks need status bit 2048 on the
  lap's frame; both were found by editing copies of a real replay and watching which lost the effect.
* The game's session clock restarts each time a driver joins, so own-car detail is tied to the server's
  clock per stint (`make_replay.prepare_detail`).
* The "Practice" under a driver's name when switching cars in a race replay is the game's own: its own
  race recordings show it too.
* CSP reads a replay's time of day from `EXT_PERFRAME_v1`, not from AC's sun angle. Each session opens
  at the server's `SUN_ANGLE` (a race WaitTime before lights out) and runs at the weather string's
  `_mult=`, not `TIME_OF_DAY_MULT`; the recorder stores the result in `session.json` (since 24 Nov 2026).
* Many drivers' uploads come from another address than their game (IPv6 through Cloudflare). The recorder
  matches the first such upload by position and then remembers the address until the car disconnects;
  matching every upload by position rejected some while racing (21 Nov 2026), and the script then
  pauses for a minute.
* ACSM's race-control websocket has laps but no cuts; until 27 Nov 2026 every lap in a replay counted as
  clean. The cuts now come from the session log's lap lines, and laps the websocket missed from there too
  (`make_replay.car_laps`). Its damage lines
  name the driver, not the car, and its times are whole seconds.
* A replay holds one driver name per car, and the game's own recordings keep a single name through a
  driver swap. A file names everyone who drove the car in it for 60 s or more, in order and shortened
  (`make_replay.crew_name`: "D. Czemmel / G. Smith"); the info file's driver list keeps the full names.
