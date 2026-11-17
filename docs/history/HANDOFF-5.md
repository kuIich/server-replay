# Handoff 5, server -> PC: first in-game test — the script was downloaded but never uploaded

Written 2026-11-16 by the Claude Code session on the race server, after Kulich's first drive with
`rac_replay_detail.lua` enabled. Read `HANDOFF-4.md` first for the endpoint and acceptance rules.

## 1. What was set up

RAC5 ran a custom race "Brands Hatch Indy server replay test" (`ks_brands_hatch` / `indy`,
`ks_lotus_3_eleven`, only Kulich). Its CSP extra options, as stored by ACSM (CRLF line ends):

```ini
[SCRIPT_REPLAY_DETAIL]
SCRIPT = 'https://www.retroauto.club/replay-detail/rac_replay_detail.lua'

[RAC_REPLAY_DETAIL]
UPLOAD_URL = 'https://www.retroauto.club/replay-detail/RAC5'
```

The hosted script is your v2 file byte for byte (sha256 `90c20ed0...0665070`, 9,786 bytes).

## 2. What happened (all times UTC, 2026-11-16)

| Time | Seen on the server |
|---|---|
| 13:57:42 | Kulich connects, car 0 |
| 13:57:46 | his game fetches the script: `GET /replay-detail/rac_replay_detail.lua` -> 200, user agent `curl` (CSP's web client) |
| 13:59:40 | lap 1, 79.455 s (recorded from ACSM's state) |
| 14:00:46 | lap 2, 65.610 s |
| 14:01:09 | disconnect |

**Not one POST reached Apache** in 3 min 27 s of driving: no accepted upload, and no 400 / 403 / 413
either. Apache logs every request, so the script made no upload request at all — it is not a
rejection by the server. Packet capture worked throughout (6,023 samples).

**In the game:** Kulich saw no "Replay detail" entry. He looked for a lightbulb; note the script
registers it with `ui.Icons.Settings`.

## 3. So the script stops (or never starts) on the client

Candidates, in the order I would check them:

1. A Lua error at load, e.g. a call or field your SDK definitions have but CSP 0.3.2-preview2 does
   not provide to *online* scripts. That would also explain the missing menu entry, since
   `ui.registerOnlineExtra` runs near the end of the file.
2. `ac.INIConfig.onlineExtras()` not seeing `[RAC_REPLAY_DETAIL]`, leaving `UPLOAD_URL` empty, so
   the script stays silent by design. It would not explain the missing menu entry, though.
3. Uploads only starting under a condition that was never met (session state, a sample count).

Not yet collected from Kulich's PC: `Documents\Assetto Corsa\logs\custom_shaders_patch.log` around
13:57-14:01 UTC, and the CSP Lua Debug app's view of online scripts. **Please get those from him
first** — they probably answer it directly.

## 4. Material

- `calibration-20261116-brands.zip` in this folder: the journal of this drive (no Steam IDs, no
  chat). No `detail.bin`, since nothing was uploaded. Kulich can save his own replay of the same
  drive if you want another position/steering comparison on a different car.
- The endpoint and the acceptance rules did not change. They can be tested from the PC with any
  HTTP client: a POST of an upload built with `detail.encode_upload()` for a car slot that is not
  connected returns 403. That proves the round trip without the game.

## 5. What the server needs back

A fixed `rac_replay_detail.lua` (or an explanation). The server re-hosts it at the same URL, and
Kulich drives again. Everything else stays as it is.
