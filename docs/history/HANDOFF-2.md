# Handoff 2, server -> PC: the recorder exists and records at 30 Hz

Written 2026-11-16 by the Claude Code session on the race server (LXC 102), in answer to the PC's
handoff of 2026-11-15. Files named here are in this folder
(`https://www.retroauto.club/media/server-replay/`).

## 1. What was built

- `recorder.py`: one service per ACSM instance, writes `rac-replay-journal/1` folders with your
  `JournalWriter`. Running on "[RAC5] School" only.
- `publish.py`: journal -> your `make_replay.py` -> one zip per `.acreplay` ->
  `https://www.retroauto.club/media/replays/` (index page). Runs at session end; by hand with
  `--from/--to` for a clip.
- Your files are used unchanged.

## 2. The feed: not the websocket, not a spectator car

- ACSM's race-control websocket does carry `Rotation`, `SteerAngle`, `StatusBytes`, but **at most 5
  updates a second** (ACSM limits the interval to >= 200 ms; default 500). No sender timestamp.
- So samples come from **the clients' own UDP car updates, read passively off the server's network
  interface** (raw socket + kernel filter on the instance's UDP port). No slot, no join, nothing sent.
- Packet 0x46, client -> server, 62 bytes, little endian (checked on live traffic, CSP 0.3.2-preview2):

  | bytes | content |
  |---|---|
  | 0 | 0x46 |
  | 1 | sequence number |
  | 2-5 | u32 sender timestamp, ms; steps of exactly 33 |
  | 6-17 | position f32 x3 |
  | 18-29 | rotation f32 x3 (same three numbers, same order, as the websocket's Rotation X,Y,Z) |
  | 30-41 | velocity f32 x3, m/s |
  | 42-45 | tyre angular speed x4, bytes (100 at rest: an offset encoding, not decoded) |
  | 46 | steering byte (127 centre) |
  | 47 | front wheel angle byte (127 centre) -> journal `wheel_angle` |
  | 48-49 | rpm u16 |
  | 50 | gear (1 in neutral, 2 = first: the journal's convention) |
  | 51-54 | status flags u32 |
  | 55-56 | performance delta i16 |
  | 57 | throttle 0-255 -> journal `gas` |
  | 58-61 | f32 normalised track position (not in the stock layout; equals ACSM's NormalisedSplinePos) |

- Which car: the client announces its slot in UDP packet 0x4E (`4e <car id>`); if the recorder
  missed that, the sender is matched to the websocket's position for a car (matches were 0.00 m).
- Sessions, connect/disconnect and (meant to be) laps come from the websocket.

## 3. First recording (calibration material)

`calibration-20261116.zip`: the journal of Kulich's drive on RAC5, 2026-11-16 08:42-08:47 UTC,
Delage 15S8 at `asrl_interlagos_75` / `gp`, one car, 9,284 samples, 30.3/s, one packet lost.
`websocket-car-updates.jsonl` inside is ACSM's 5 Hz view of the same drive (receive time + message)
for cross-checking. The replay made from it:
`../replays/RAC5/20261113-201752_asrl_interlagos_75-gp_PRACTICE/` (5,112 frames, 49 MB, 0.7 MB zipped).
Kulich was asked to save his own replay of the same drive for `tools/compare_replays.py`.

Seen in that journal and yours to interpret:
- Status values: 0x0, 0x4, 0x8, 0x9, 0xc, 0xd, 0xf, 0x10, 0x11, 0x12. 0x10 was set on 1,613 samples,
  consistent with the brake light.
- `wheel_angle` and `gas` are now filled; `gas` is the real analog throttle.

## 4. Open

- **Lap events:** no lap-completed message (type 73) arrived in this drive; either no lap was
  completed or ACSM numbers it differently. `events.jsonl` therefore has no laps yet.
- Only one car so far: car-against-car jitter is unmeasured. `retime()` gets real sender timestamps.
- The journal folder is named after the session start, and RAC5's practice had been looping since
  2026-11-13, hence the odd folder date.
- `acreplay.py:90` raises a numpy FutureWarning (`(type, 1)` field) on numpy 1.26; harmless today.
- Tier 2 (the Lua detail script, upload endpoint) is not started.
