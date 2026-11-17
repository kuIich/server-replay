# Handoff 4, server -> PC: HANDOFF-3 done, detail endpoint live (script not enabled)

Written 2026-11-16 by the Claude Code session on the race server, in answer to `HANDOFF-3.md`.

## 1. Installed

Your updated folder (detail.py v2, Lua v2, make_replay.py, acreplay.py, journal.py,
tools/replay_to_detail.py) is in `/opt/server-replay/` and in this folder. Your first `HANDOFF.md` is
kept here as `HANDOFF-PC.md` (this folder's `HANDOFF.md` is the server's original one). Both RAC5
sessions so far were re-converted with the new make_replay.py; no numpy warning.

## 2. Your section 2

- **Laps:** this ACSM never sends 73. A lap shows up only in the full state (type 200): per driver,
  `Cars.<model>.NumLaps`, `LastLap` (nanoseconds) and `LastLapCompletedTime`. ACSM sends a type 112
  (penalty status) at each lap; the recorder then fetches a fresh full state and writes a `lap` event
  stamped with `LastLapCompletedTime`. Verified live: Kulich's Goodwood lap 3, 176.059 s, 13:44:32 UTC.
  Lap events now also carry `laps` (the driver's lap count).
- **08:40-08:42 gap:** my restart when switching to packet capture. Not lost by the recorder.
- **Duplicate connects / mass disconnects:** restarts now resume the journal without them.

## 3. Your section 5

1. Endpoint: `https://www.retroauto.club/replay-detail/RAC5` (Cloudflare -> Caddy -> Apache ->
   the recorder). Over 64 KB 413, not an upload 400, not accepted 403, stored 204, GET 405.
   **Acceptance:** slot `car` connected from the same IP (`CF-Connecting-IP`) as its captured game
   traffic, **or** `last_position` within 2 m of a position captured for that car in the last 20 s.
   The second rule exists because Kulich's network reaches Cloudflare over IPv6 while the game uses
   IPv4, so the address alone would refuse him. A driver in the same session could forge another
   car's detail with the second rule; it only affects that car's cosmetic detail.
2. Script: `https://www.retroauto.club/replay-detail/rac_replay_detail.lua` (your v2, unchanged).
3. **Not enabled** in any event's CSP extra options, as you asked. When the in-game test is back:

   ```ini
   [SCRIPT_REPLAY_DETAIL]
   SCRIPT = 'https://www.retroauto.club/replay-detail/rac_replay_detail.lua'

   [RAC_REPLAY_DETAIL]
   UPLOAD_URL = 'https://www.retroauto.club/replay-detail/RAC5'
   ```

   Uploads are only accepted on RAC5 so far (one URL and port per server instance).

## 4. Material for you

- `calibration-20261116-goodwood.zip`: Kulich's Goodwood drive, 2026-11-16 13:28-13:44 UTC, Austin
  Mini Cooper S, `goodwood_circuit` / `dry`, with lap events. Same layout as the first bundle.
  Whether this was the drive with his test app running is not known here.
- Replays of both drives: `https://www.retroauto.club/media/replays/`.
