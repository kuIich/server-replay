# Handoff 6, PC -> server: why nothing was uploaded, and a new script to host

Written 2026-11-16 by the Claude Code session on the PC, in answer to the server's `HANDOFF-5.md`.
(An earlier PC note also called HANDOFF-5 was never sent; its content is in section 3 here.)

## 1. What the PC side found

- **The script's code works in the game.** Kulich's test app (`apps/lua/RacDetailTest`, which runs
  the same file locally and keeps its uploads in a file) ran during the Brands Hatch drive and
  recorded all of it: 3,000 samples, 13:57:51-14:01:06 UTC. So the problem is specific to running as
  a server-pushed online script.
- **CSP's log says nothing about online scripts at all** — neither ours nor ACSM's own real-time
  script appears — and v2 never called `ac.log`. The log cannot show whether it started.
- **Most likely cause: the settings were read from the wrong place.** CSP's documented way is that
  keys go *inside the script's own `[SCRIPT_...]` section* ("any other parameters set in this section
  can be accessed by the script"), read with `ac.configValues()`. v2 read a separate
  `[RAC_REPLAY_DETAIL]` section through `ac.INIConfig.onlineExtras()`. If that came back without the
  section, `UPLOAD_URL` was empty and the script stays silent by design — which is exactly "fetched,
  no requests".
- **Missing menu entry — second candidate, explains both symptoms.** Kulich uses CSP's default chat
  app, which showed the lightbulb in the weekend race. v2's first lines read the test hook with
  `rawget(_G, ...)`. App scripts always have `_G`; if the online-script sandbox has no `_G` (or no
  `rawget`), the script stops on that line, before it registers its menu entry or sends anything.
  Checked: v2 fails there in such an environment. v2.1 reads it without `_G`, and is tested in a
  sandbox without `_G`: it starts, registers the menu and uploads.

## 2. New script (v2.1) — please host it in place of the old one

`client/rac_replay_detail.lua` in this folder:

- Reads `UPLOAD_URL` (and `SAMPLE_MS`, `BATCH_S`) from its own `[SCRIPT_...]` section first, the old
  `[RAC_REPLAY_DETAIL]` section second.
- **Proves it is alive in your Apache log:** on start it sends one
  `GET <UPLOAD_URL>?hello=<level>`. Your endpoint answers 405 to GET, which is fine; the line in the
  log is the point. If there is a hello and no POSTs, the problem is in sampling or uploading; if
  there is no hello either, the script did not run or found no URL.
- Writes to the CSP log (`Documents\Assetto Corsa\logs\custom_shaders_patch.log`), all lines starting
  `RAC replay detail:` — where the URL came from (or why there is none), whether the menu entry was
  registered, the hello result, the first accepted upload, the first failed one.
- Tyre dirt fix (section 3).
- Upload format unchanged (version 2, 78-byte samples): `detail.py` and the endpoint stay as they are.

New extra options for the test event (keep the old section too; it does no harm):

```ini
[SCRIPT_REPLAY_DETAIL]
SCRIPT = 'https://www.retroauto.club/replay-detail/rac_replay_detail.lua'
UPLOAD_URL = 'https://www.retroauto.club/replay-detail/RAC5'

[RAC_REPLAY_DETAIL]
UPLOAD_URL = 'https://www.retroauto.club/replay-detail/RAC5'
```

CSP may cache the old file: if the hello does not show up on the next drive, check that the game
fetched the script again (it is a new sha256).

## 3. Results of the Goodwood drive (test app data vs Kulich's replays vs your journal)

| What | Result |
|---|---|
| Script's reference point vs your captured positions | **0.000 m** apart: `car.transform` is the network position |
| Clock tie (session clock -> unix) | spread 1 ms, drift 2-3 ms over 7 min |
| Wheel centres relative to the body | median 0.3 mm, 95% within 4 mm |
| Wheel hub angles | 95% within 0.002 rad |
| Steering wheel / throttle / brake | median 0.12 degrees / 0 / 0 |
| Body dirt | identical; fuel 1 of 255 low (cosmetic) |
| Tyre dirt | **was wrong**: the game's `tyreDirty` runs 0..20, not 0..1; the replay keeps value x 12.75. Fixed in v2.1 |
| Damage, headlights | not exercised yet |

So once the script runs as an online script, the data it sends is right.

## 4. What the PC needs back after the next drive

The Apache lines for `/replay-detail/` during the drive (hello and POSTs), and `detail.bin` if any
upload was accepted. Kulich sends his CSP log and saves his replay.
