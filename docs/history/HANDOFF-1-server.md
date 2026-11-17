# Handoff: server-side Assetto Corsa replays

Written 2026-11-15 at the end of a Claude Code session on the race server. Hand this to a fresh
Claude Code session on the PC that has Assetto Corsa + Content Manager + Custom Shaders Patch (CSP).
Companion project: `../incident-app/HANDOFF.md` (incident timeline Lua app) - read it too; the
replay-format notes there are corrected by section 3 below.

## Goal

Produce a downloadable `.acreplay` of a whole race **from the server**, so stewards and drivers do
not depend on whichever driver happened to keep a local replay (local replays only cover the time
that driver was connected, and are capped by their replay buffer).

Two data tiers per car:

1. **Basic (always)** - what the server already receives from every car.
2. **Detailed (optional)** - extra own-car data sent by a CSP Lua script that the server pushes to
   every client. Cars whose script is not running fall back to tier 1.

## 1. What the server can see

Server stack: Assetto Corsa Server Manager (ACSM v2, its own acserver implementation) with
CSP required on join (log: `Setting CSP Required Version to 2651`), so every driver runs CSP.

- Clients send position updates at `CLIENT_SEND_INTERVAL_HZ=30`.
- ACSM's live-timing / race-control websocket carries per car (field names from its web client):
  `CarID, Pos, Velocity, Rotation, Gear, EngineRPM, NormalisedSplinePos, SteerAngle, StatusBytes,
  RacePosition, Gap, DeltaToBest, DeltaToSelf, BlueFlag, IsInPits, NumPits, NumLongPits, DRSActive,
  HasCompletedSession, Ping, Ballast, Restrictor`. **Not yet verified**: whether a script can
  subscribe to it, its update rate, its auth.
- The AC protocol carries **throttle as a value** but **brake only as an on/off brake-light flag**
  in the status flags. Analog brake never reaches the server.
- The standard UDP plugin feed (what stracker uses) has only position, velocity, gear, RPM, spline
  position - no rotation or steering. Fallback only.
- ACSM's own "Collision Replays" feature renders top-down GIFs, not `.acreplay`, and only for
  collisions the server registered.

## 2. What a local replay stores (and what the server lacks)

Measured on a real replay (37 cars, 99,761 frames, 1.10 GB, 390 MB zipped). Size =
frames x cars x 288 B - every car every frame, uncompressed, heavily redundant.

**Other cars in a local replay have rigid wheels**: over one lap a remote car's wheel-to-body
distance varied 9 mm, the recording player's own car 43 mm (real suspension). So for every car
except the recorder's own, a local replay holds only data derivable from the network feed. A
server replay can match it; it only loses the recorder's own full-detail car.

## 3. .acreplay format (version 16) - CORRECTED

```text
i32 version (16) | f64 frame interval ms (60.0 -> ~16.7 frames/s) | str weather | str track | str layout
i32 numCars | i32 "ringWriteIndex" | i32 numFrames | i32 numTrackObjects
u32 * numFrames  (track/sun state, not a clock)
per car: str model, str driver, str nation, str team, str skin, i32 numFrames, i32 extraCount,
         numFrames * (276 + 4*extraCount) bytes, then a trailer (4 B; 492 B for the recorder's own car)
str = i32 length + bytes; little endian; file has extra data after the last car
```

**Correction to the incident-app handoff:** car frames are stored in **plain chronological order**
(frame 0 = oldest). `ringWriteIndex` is not where the car timeline starts. Treating it as a ring
buffer shifted every time by ~7 min 18 s. Fixed in `acreplay.py` (both folders).

**Clock (verified):** frame k time = first-frame time + 0.060 s x k. Proven by matching the moments
a car's position freezes (driver disconnected) and moves again (next driver loaded) against 28
logged driver swaps: all agree within ~1 s. The game teleports a disconnecting car into its pit
stall and the replay holds one junk frame (huge coordinates) right after a freeze - skip it.
Car-vs-world-position matching of collisions was tried first and is unreliable (cars pass the same
spot every lap).

Car matching: replay car <-> server car by **(model, skin)**, case-insensitive.

**Frame field map (288-byte frame, remote car; meanings are inferred, verify before writing):**

| bytes | content |
|---|---|
| 0-19 | zero for remote cars (maybe velocity or own-car-only data) |
| 20-31 | body position f32 x,y,z |
| 32-37 | body rotation, 3 x f16 (+2 pad) |
| 40-87 | 4 wheel positions f32 x,y,z |
| 88-111 | 4 wheel orientations, 3 x f16 each (steer / spin / tilt) |
| 112-159 | 4 wheel positions again (identical to 40-87 in samples) |
| 160-183 | 4 more orientations, 3 x f16 |
| 184-191 | varying, unknown |
| 192-199 | 4 x f16 wheel speeds (~140 at ~140 km/h) |
| 200-215 | zero |
| 216-231 | 4 x (f16, f16) tyre values, constant over seconds (maybe temp ~100 and dirt/wear) |
| 232-243 | varying u16s, probably RPM and similar |
| 252 | gear (byte 2; 4 -> 3 on a downshift) |
| 264 | throttle byte, brake byte (254/0 -> 0/255; brake 0/255 only for remote cars) |
| 268-275 | flags (lights etc.) |
| 244-287 rest | mostly zero |

Before writing files AC must accept: compare these regions against the **recorder's own car**
(first car in the file), whose zero regions are probably filled, and against the 492-byte trailer.

## 4. Client-side detail script (tier 2)

- Delivered by the server as a CSP online script (ACSM already pushes its realtime Lua app and
  opens a websocket from each client - log: `Associated CSP WebSocket connection ... CarID`).
- Sends own car only, only what the server lacks: suspension travel x4, analog brake, clutch,
  handbrake, camber x4, tyre temp/wear/dirt x4, damage zones, timestamp + car id.
  ~40-60 B per sample; at 17 Hz ~1 KB/s (~8 kbit/s) per driver, ~0.3 Mbit/s for 37 cars,
  ~680 MB raw per 5 h race. Batch every few seconds, separate from game traffic.
- Self-reported data: positions/contacts stay server-authoritative; client data adds detail only.
- Announce it to drivers (welcome message / event notes).

**Verify on the PC first:** CSP Lua SDK definitions shipped with CSP - can a server-pushed script
make web requests; field names for suspension travel, tyre temps, brake, clutch, damage; a shared
session clock across clients; whether ACSM lets a second server script run beside its own.

## 5. Output size

A server replay is the same size as a local one: 5 h x ~16.7 frames/s x 37 cars x 288 B ~ 3.2 GB
(~1.1-1.2 GB zipped). Consider one file per hour or per stint.

## 6. Suggested order

1. Check ACSM's live feed: can a script connect, update rate, which fields are actually sent.
2. Record a test session on the server.
3. Write a few-minute replay from it; test loading in AC on the PC; iterate on the unknown fields.
4. Add the CSP detail script, then full sessions, auto-save at session end, publishing.

## 7. Background: CSP lag protection on this server

Event CSP options (`[EXTRA_TWEAKS]`): `CUSTOM_MOTION = 1`, `JUMP_LIMIT = 0.1`,
`JUMP_PAUSE_COLLISIONS_FOR = 3`. Per CSP docs, each client disables collisions with a remote car
whose position jumps more than JUMP_LIMIT metres, for that many seconds (longer while contact is
ongoing); the car flashes blue. Nothing about it is logged server-side. 0.1 m is low - it can be
tripped by ordinary network jitter during braking or by hard kerb strikes; docs example is 0.3.
Source: https://cup.acstuff.club/docs/csp/misc/server-extra-options
