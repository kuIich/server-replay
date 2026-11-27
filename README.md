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
| `publish.py` | Converts, zips and publishes a finished session; daily retention; rebuilds the index page. |
| `client/rac_replay_detail.lua` | The CSP online script the race server hands to drivers' games. |
| `client/RacDetailTest/` | Offline CSP app that runs the same script and saves its uploads to a file (testing only). |
| `tools/` | Calibration and test helpers; each file says what it does. `perf-log.sh` logs recorder load once a minute. `csp_replay_data.py` decodes the CSP section of any replay; `replay_fields_match.py` matches it against a log from the RacReplayFieldLogger test app. |
| `docs/site/` | The public guide (`index.html`) and CSP data tables, deployed to `https://www.retroauto.club/media/replay-docs/`. Keep them in step with this README and `docs/csp-replay-data.md`. |
| `docs/csp-replay-data.md` | What CSP stores in replays (per frame, per car, app streams) and what a driver's game sends to the server, with how sure each field is. |
| `tests/` | `test_replay.py` (writer), `test_client.py` (CSP script in LuaJIT), `test_test_app.py` (the offline app), `test_recorder.py` (which uploads the recorder accepts), `test_publish.py` (the replay page), `test_split.py` (how a session is split into files), `test_crew.py` (car names after a driver swap), `test_acsm_log.py` (the session log). |
| `deploy/` | `push.sh`, and copies of the server's systemd units, env file, Apache config and wrapper, at their server paths. |
| `docs/history/` | The hand-off notes written while this was built (findings, dead ends, calibration results). |

## Running the tests (PC)

```
python -m venv venv && venv/Scripts/pip install -r requirements.txt
venv/Scripts/python tests/test_replay.py
venv/Scripts/python tests/test_client.py
venv/Scripts/python tests/test_test_app.py     # needs this folder to sit in the AC folder as server-replay/
venv/Scripts/python tests/test_recorder.py
venv/Scripts/python tests/test_publish.py
venv/Scripts/python tests/test_split.py
venv/Scripts/python tests/test_crew.py
venv/Scripts/python tests/test_acsm_log.py
```

A full check of a change to the converter: run `make_replay.py` on a few journals before and after and
compare the files (`cmp`); anything that differs has to be explained. For anything about how the game or
CSP shows a replay, the only real test is opening it in game, on both an old (0.2.11) and a current CSP.

## Deploying

```
deploy/push.sh                       # code and the CSP script; backs up what was there first
ssh root@<server> systemctl restart rac-replay-recorder@RAC5     # only if recorder/journal/detail changed, between sessions
```

Republishing finished sessions with new converter code:
`ssh root@<server> /usr/local/sbin/rac-replay-publish /var/lib/server-replay/journals/RAC5/<session folder> RAC5`

### Server layout

| Server path | What |
|---|---|
| `/opt/server-replay/` | The code (`VERSION` says which commit). |
| `/etc/systemd/system/rac-replay-recorder@.service` | One recorder per server label: `systemctl enable --now rac-replay-recorder@RAC5`. |
| `/etc/server-replay/<label>.env` | `SERVER_DIR` (the ACSM instance folder; `SERVER_04` is RAC5) and recorder options. |
| `/etc/systemd/system/rac-replay-prune.{service,timer}` | Daily retention at 05:15: journals 14 days, published replays up to 20 GB. |
| `/usr/local/sbin/rac-replay-publish` | Wrapper the recorder runs when a session ends. |
| `/etc/apache2/conf-available/rac-replay-detail.conf` | Proxies `/replay-detail/<label>` to the recorder's `--detail-port`; one `<Location>` per server. The site config also has `CustomLog ${APACHE_LOG_DIR}/replay-detail.log rac_replay_detail env=rac_replay_detail`. |
| `/var/www/html/replay-detail/rac_replay_detail.lua` | The CSP script as drivers' games download it. |
| `/var/lib/server-replay/journals/<label>/` | Recordings, one folder per session. |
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
  clean. The cuts now come from the session log's lap lines (`make_replay.lap_cuts`). Its damage lines
  name the driver, not the car, and its times are whole seconds.
* A replay holds one driver name per car, and the game's own recordings keep a single name through a
  driver swap. A file names everyone who drove the car in it for 60 s or more, in order and shortened
  (`make_replay.crew_name`: "D. Czemmel / G. Smith"); the info file's driver list keeps the full names.
