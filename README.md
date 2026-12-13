# RAC spectator

Lets people watch the sessions of ACSM race servers in their own game, without joining the race server, and
keeps recordings of the sessions you choose. Linux, Python standard library only.

For someone who wants to **run** it: [package/README.md](package/README.md) is the guide that ships in the
package. This file is for working on it.

## What is here

```
drivers' games ──UDP car updates──▶ race server (ACSM)            viewers' games
        │                              │ race-control feed              ▲
        └──read passively──▶ recorder.py ◀┘                             │ the game's own protocol
                               │ ──every update, as it arrives──▶ mirror.py
                               ▼                                        ▲
                            journal ──the state so far, at start──────┘
```

| File | What it is |
|---|---|
| `spectator.py` | The program people run: finds the servers of an ACSM folder, runs a recorder and a mirror for each as the settings say, serves the status page and the settings page. |
| `recorder.py` | Records one server into journals: car updates off the network (30 a second), sessions, drivers and laps from ACSM's race-control websocket, splits and cuts from ACSM's session log (`acsm_log.py`). Also takes own-car detail uploads (`detail.py`) and serves live windows, for those who make replay files from the journals. |
| `journal.py` | The journal format (`rac-replay-journal/1`): `session.json`, `events.jsonl`, `samples.bin`. |
| `mirror.py` | A server the viewers' games join: plays them a journal as it is written (or a finished one). Its docstring holds what the game taught us about the protocol. |
| `miniws.py` | A small WebSocket client, used when the `websockets` package is not installed. |
| `relay.py` | Optional TLS publisher and remote game endpoint. See [Remote spectator hosting](package/README.md#remote-spectator-hosting). |
| `package/` | What ships with the code: the admin's README, `install.sh` (systemd), `docker-compose.yml`, `spectator.ini.example`. |
| `tools/build_spectator.py` | Packs the package: `dist/rac-spectator-<version>.zip`. |
| `tests/` | `python tests/run_all.py`. Needs numpy (one recorder test reads detail uploads back with it); running the spectator does not. |

## Settings: two kinds

- **Fixed, per installation**: `spectator.ini` next to `spectator.py` (ports, paths, password, hooks). Read at
  start.
- **Switches, per server**: the settings page `http://<host>:<port_base+99>/admin`, stored in
  `data/settings.json`. Applied at once.
  - *Spectate*: run the mirror.
  - *Delay for viewers* (all servers): 0 = live. The recorder hands each update to the mirror in memory
    (`spectator.DirectJournal` -> `Mirror.push_sample`); the journal's files are read only once, for the state
    so far, when the mirror opens a journal. `mirror.py --live` on its own still follows the files.
  - *Record* and the session types: keep the recordings of those sessions when they end (a file `recorded`
    in the journal folder) and hand each to `on_recorded` if set. A recording that is not kept is marked
    `not-recorded` and removed after `keep_hours`.
  - Neither: the server is left alone, nothing is captured.

## Hooks for a replay tool

The journals are complete recordings, and a separate tool can turn them into replay files:
`on_recorded = <command>` is run as `<command> <journal folder> <label>` when a recorded session has ended;
`journals_dir` puts the journals where that tool wants them (the spectator then removes only what it marked
itself); a `[SERVER_nn]` section gives a server its `label`; `python_path` adds module folders for add-ons the
recorder imports lazily (live windows). The Retro Auto Club's own replay publishing uses these and lives
outside this repository.

## What has been tried, and what has not

In the game (CSP 0.3.2, 30 Nov 2026): joining a mirror through Content Manager, cars moving from a recorded
race, the viewer parked in a free pit box, one car more than the track has pit boxes.

On the Retro Auto Club server (ACSM multiserver in Docker with host networking, Python 3.12): installed with
`install.sh` as the service `rac-spectator`, seven servers, with the built-in WebSocket client and packet
filter tried in a separate run.

Not tried yet: the Docker compose file, an ACSM container with mapped ports, a single-server ACSM, Python
older than 3.12, starting it from ACSM's `plugins:` list.

Known limits: a session change disconnects the viewers (they join again); a viewer's own car is visible to
that viewer and solid in its pit box; wheel rotation is worked out from speed; each car is shown late by its
driver's ping.
