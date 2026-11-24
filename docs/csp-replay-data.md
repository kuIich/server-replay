# What CSP records in replays and sends to the server

Decoded from Kulich's own recording of the RAC1 race at 6thgpmexico67 on 2026-11-21 (19:03–19:33 UTC,
CSP 0.3.2-preview2, 9 drivers on CSP 0.2.11 to 0.3.2; copy kept as
`Documents/Assetto Corsa/replay/FIELDTEST_RAC1_race_21nov.acreplay`), the server journal of the same race
and Kulich's detail uploads. On 2026-11-24 the RacReplayFieldLogger test app logged, in game, what CSP
hands apps for every car on every 5th frame of that replay (`ac.getCar`, wheels, `ac.getSim`).
`tools/replay_fields_match.py` matched each value against the file's bytes. Decoder:
`tools/csp_replay_data.py <replay> [--csv DIR]`.

Confidence: **verified** = matched a known value (EXACT = same number on every logged frame);
**likely** = strong pattern, name not proven; **unknown** = seen, meaning open.

## 1. What an app can read

| Where | How |
|---|---|
| In game, live | `ac.getCar(i)` (field list in `extension/internal/lua-sdk/ac_apps/lib.lua`, `ac.StateCar` / `ac.StateWheel`). Other drivers' cars carry only what the network brings (section 3). |
| In game, replay | The same `ac.getCar(i)` and `ac.getSim()`, filled as in the table below. `sim.replayCurrentFrame` is the frame; `ac.setReplayPosition(frame, 0)` jumps there (it took effect within two graphics frames on all 5,990 jumps). |
| An app's own data | `ac.ReplayStream(layout)` (per frame, up to 256 B, 32 B for car scripts) and `ac.writeReplayBlob` / `ac.readReplayBlob` (once per file). Both are stored in the file (2.6). |
| Outside the game | `tools/csp_replay_data.py`, or `acreplay.Replay` plus the dtypes in that tool. |

### What `ac.getCar(i)` gives in a replay (measured)

| | Recording driver's car (index 0) | Other drivers' cars |
|---|---|---|
| Position, speed, `rpm`, `steer`, `gas`, `brake`, `engagedGear`, `drivetrainSpeed`, wheel `angularSpeed`, `slipRatio`, `load`, `contactPoint` | from the base frame, EXACT | same |
| `gear` (selected gear, no neutral between shifts) | per-car record byte 93 − 2, EXACT | same |
| `damage[0..4]` | base frame bytes 239–243, EXACT | same |
| `dirt` | CSP's dirt stream (≈) | dirt stream / 127, EXACT |
| `hornActive`, `isGearGrinding` | base status bits 3 and 9, EXACT | horn the same |
| `clutch` | per-car byte 95 / 255, EXACT | 0 |
| `fuel`, `engineLifeLeft`, wheel `tyreDirty` | base bytes × 0.7098 (this car; probably maxFuel/255), × 1000/255, × 20/255, EXACT | fuel meaningless, life 1000, dirt 0 |
| `lapCount`, `lapTimeMs`, `previousLapTimeMs` | base frame, EXACT | `lapTimeMs` only |
| `waterTemperature` | 80 + per-car byte 100 / 4.25, EXACT | 80 |
| `collidedWith`, `collisionDepth`, `collisionPosition` | set during contacts: `collidedWith` follows per-car byte 80 (r 0.98), `collisionDepth` byte 101 (r 0.86); the position's encoding was not found | none |
| `extraD` (other extras not used in this race) | per-car byte 88 bit 7 | same, EXACT on the one car that used it |
| Wheel `surfaceType` | per-car wheel byte 10 | same |
| Wheel `contactNormal` | per-car wheel bytes 12–15, packed | same |
| Wheel surface grip, dirt, section, extended type, valid track, pit lane; `isInPitlane`, `isInPit`, `wheelsOutside`, `splinePosition`, `racePosition` | worked out by CSP from the track during playback; not stored | same |
| `acceleration`, `localVelocity` | worked out during playback | same |
| Oil and exhaust temperature, oil pressure, battery voltage | constant | simulated by CSP during playback (they follow rpm) |
| **Tyre wear, grain, blister, flat spot, virtual km, temperatures, pressures, brake temperatures, camber, suspension travel, tyre forces (`dx dy fx fy mz`), `slipAngle`, `resetCounter`, `bestLapTimeMs`, wipers, lights, `isLastLapValid`** | **0 or a constant (temperatures = ambient, pressures garbage)** | same |

So in a replay an app has no tyre state at all, even for the recording driver. The per-wheel bytes that
look like tyre state (2.4) are used by CSP itself and never reach `ac.getCar`. Anything more has to be
written into the file by an app while driving (`ac.ReplayStream`), or read by a tool from the bytes.

### The same in a server replay (measured 24 Nov 2026 on the 21 Nov race rebuilt from its journal)
Every car is built the same way, so every car gets what the table gives the recording driver's car from
the base frame: pedals, steer, rpm, wheel speed, slip, load, damage, `dirt`, `tyreDirty`, `lapCount`,
`lapTimeMs`, `previousLapTimeMs`, `hornActive`. For drivers with the detail script these are their real
values; for the others, what the network carries (brake on/off, slip flags). Differences from the game's
own recordings:
- Before 24 Nov the per-car records were empty, so `gear` read 0 (neutral) and `clutch` 0 for every car.
  The writer now fills gear, throttle and extra D for every car and the clutch from the detail uploads
  (released for drivers without them). It matched Kulich's own recording on 99.4% of frames (gear) and
  r = 0.985 (clutch); not yet checked in game.
- `fuel` is read from the file for car 0 only; CSP simulates it for the others. `bestLapTimeMs` is the
  other way round (0 for car 0).
- Water temperature (80 °C), collisions, engine life (1000) and the "internal" bytes stay empty.
- `sim.timeTotalSeconds` follows the written time of day exactly (since 24 Nov).

## 2. The replay file's CSP section

After AC's own data (frames, lap tables, standings) CSP appends entries `u32 name length, name, u32 data
length, data`, then `__AC_SHADERS_PATCH_v1__`, `u32 offset of the first entry`, `u32 1` (`acreplay.py`).

| Entry | Size here | Content |
|---|---|---|
| `CONFIG_RACE` | 1.4 KB | The recording game's whole `race.ini` as text (see 4.5) |
| `WFX_IMPLEMENTATION`, `WFX_CONTROLLER` | text | Weather FX style and controller names (`Pure LCS`, `pureCtrl static`) |
| `EXT_PERRACE_v1`, `EXT_PERRACE_v2` | 8 / 16 B | Zeros, plus a u32 1 at byte 8 of v2. Unknown. |
| `EXT_SESSIONDATA_v1` | 73 B | Session list (2.1) |
| `EXT_CONDITIONSVERSION_v1` | 4 B | u32 1 |
| `EXT_PERFRAME_v1` | zlib, 56 B a frame | Time of day and weather (2.2) |
| `EXT_PERRACEFRAME_v1` | zlib, 16 B a frame | Session clock and race flag (2.3) |
| `EXT_PERCAR_v7:<car>` | zlib, 108 B a frame, one per car slot | Per-car state (2.4) |
| `EXT_EXTRASTREAM_v1` | u64 key + zlib, many | Per-frame streams: CSP's own and apps' (2.5, 2.6) |
| `EXT_EXTRABLOB_v1` | u64 key + zlib | App blobs (2.6) |

The CSP DLL also knows `CONFIG_TRACK`, `CONFIG_TEXTURES` and `EXT_PERCAR_v1`..`v6` (older recordings).

**Frame timing.** CSP samples its records, and app streams, on the graphics frame at which the game stores
a replay frame. In this VR session those instants are 52–68 ms apart (median 58.9 ms), not the nominal
60 ms. `msToStart` (2.3) gives each frame's real time; it agreed with the probe's `sim.time` to within
21 ms on every frame.

### 2.1 EXT_SESSIONDATA_v1 (verified)
Per session: `str name, str spawn, u8 type (1 practice, 2 qualify, 3 race), u16 index, u32 laps,
f32 minutes, f32 -1, i32 -1`. Here: `Qualify` (PIT, 60 min) and `Race` (START, 25 min).

### 2.2 EXT_PERFRAME_v1, 56 bytes a frame

| Bytes | Type | Content | |
|---|---|---|---|
| 0 | f64 | Time of day in seconds = `sim.timeTotalSeconds` in the replay. It jumps with the base sun angle at the session switch (frame 237: 14:02 → 13:00). | verified, EXACT |
| 8, 9 | u8 | Weather type now and next (`ac.WeatherType`, 15 = Clear) | verified |
| 10 | f16 | 24 °C: the live ambient (tyres sat at 24 °C). The replay's `sim.ambientTemperature` shows 26, race.ini's value, instead. | likely |
| 12 | f16 | Road temperature, 30 °C = `sim.roadTemperature` | verified |
| 14 | f16 | 21 throughout; not humidity (0.5) or pressure | unknown |
| 16–47 | | Zeros in this dry race; probably rain, wetness and wind | unknown |
| 48 | f64 | Clock running at real speed, read as unix seconds = 2022-06-03 11:00 at the start. Not what `sim.timestamp` shows in the replay (that uses the day the replay is watched). | unknown |

A server-made replay lacks this entry, and CSP then logs "Replay does not contain time data, switching to
fallback mode" (4.1).

### 2.3 EXT_PERRACEFRAME_v1, 16 bytes a frame (verified, EXACT)

| Bytes | Type | Content |
|---|---|---|
| 0 | f32 | ms until the session starts = `sim.timeToSessionStart`; negative after the start (`sim.currentSessionTime` = −this) |
| 4 | f32 | ms until the session time runs out = `sim.sessionTimeLeft` |
| 8 | u8 | Race flag = `sim.raceFlagType` (`ac.FlagType`). This race: 0 before the start, 1 green at lights out, 2 yellow twice for about 2 s (179.6 s, 216.6 s), 0 at time up, 13 chequered. |
| 9 | u8 | 1 (unknown) |

### 2.4 EXT_PERCAR_v7:&lt;car&gt;, 108 bytes a frame
There is one record per entry-list slot, empty ones included. Bytes 0–79 hold four 20-byte wheel blocks
(FL, FR, RL, RR) and bytes 80–107 the car. The recording driver's car (index 0) has everything; other
drivers' cars carry only the fields marked "others". `acreplay.CSP_PERCAR_EMPTY` is what the game writes
for a slot with no data. "Internal" = no `ac.getCar` field follows it: CSP uses it itself (visuals, sound).

Wheel block (offset within the block):

| Byte | Type | Content | Others | |
|---|---|---|---|---|
| 0 | f16 | Rises in steps (0 → 0.011), back to 0 when the car is reset | no | internal |
| 2 | f16 | Builds while sliding in the first laps, then wears off (up to 0.14) | no | internal |
| 4 | u16 | 0 (this car has no brake temperatures) | no | unknown |
| 6 | f16 | 0..0.0005, rises with tyre load | no | internal |
| 8 | f16 | ±0.02, follows −wheel speed (r 0.94) | no | internal |
| 10 | u8 | Agrees with `surfaceType` (`ac.SurfaceType`: 0 grass, 1 dirt, 2 snow, 255 default), but CSP looks that up from the track itself: server replays, with 255 here throughout, still show grass | yes | likely internal |
| 11 | u8 | 16 whenever the car is in the pit lane, and at some other times | yes | internal |
| 12, 14 | f16 × 2 | World-space `contactNormal`, packed: nx ≈ 2.8 × (b12 − 0.5), nz ≈ −5.9 × (b14 − 0.853). The packing is not linear (fit error 0.002–0.006). | yes | verified (source of `contactNormal`) |
| 16 | f16 | Follows lateral g (r 0.95) | no | internal |
| 18 | f16 | Follows longitudinal g and braking (r 0.89) | no | internal |

Car part (offset in the record):

| Byte | Type | Content | Others | |
|---|---|---|---|---|
| 80–87 | u8 | Collision data, nonzero only while touching something; `collidedWith` follows byte 80 (r 0.98) | no | likely |
| 88 | u8 | Car extras: bit 7 = `extraD`, also network status bit 0x4000000 (one driver used it from 1146 s) | yes | verified for bit 7 |
| 89 | u8 | Bit flags (1, 2, 3, 16 seen); 1 and 2 mirror network status bits 0x40000 and 0x1000000 | yes | internal |
| 93 | u8 | `gear` + 2 (1 R, 2 N, 3 first) | yes | verified, EXACT |
| 95 | u8 | `clutch` × 255; 255 = pedal released (4.3) | no | verified, EXACT |
| 96 | u16 | Short pulses while cornering | yes | internal |
| 98 | u8 | Throttle, the base frame's gas within ±1 (`car.gas` is read from the base frame) | yes | verified |
| 100 | u8 | `waterTemperature` = 80 + byte / 4.25 | no | verified, EXACT |
| 101 | u8 | Follows `collisionDepth` (r 0.86) | no | likely |
| 104–107 | u8 | Per wheel 42 + 0.272 × \|angular speed, rad/s\| | no | internal |

### 2.5 CSP's own streams (EXT_EXTRASTREAM_v1 written by CSP)
- **Body dirt, one stream per car slot** (verified). These are the 60 entries whose keys share their last
  7 bytes. They come in car order and hold 1 byte every 16 frames. Other drivers' `car.dirt` in a replay
  is exactly this byte / 127. The base frame's own `dirt` byte is `car.dirt` × 255 live (r = 0.9996
  against the uploads).
- **Seven streams with keys ending `39911b52ea19bd`**, 1 byte every 2nd frame (unknown). They are almost
  all zero. Their three nonzero moments (161 s, 1658 s, 1707 s) coincide with teleports (status bit
  0x20000000). A practice recording had three of them.

### 2.6 App streams and blobs (verified with the probe)
- `EXT_EXTRASTREAM_v1` = u64 key + zlib(one record per frame, or per N frames with `frameDivisor`). The
  record is the layout's fields packed with no padding, largest type first. The probe's
  `{t = double, sec = uint8, ramp = float, wheels = float[4]}` was stored as `t, ramp, wheels, sec`,
  29 bytes. The key is a 64-bit hash, not plain FNV of the key string. Find a stream by its size, or
  read it in game with the same layout.
- `EXT_EXTRABLOB_v1` = u64 key + zlib(last data written). The probe's 2068-byte blob came back intact.
- Every stream an app opens is saved for the whole session. The probe's stream added 0.9 MB to each
  recording.

### 2.7 Base frame notes (AC's own 256-byte frame, `acreplay.BODY`)
The in-game log also pinned these (EXACT): `car.damage[0..4]` = bytes 239–243 in order, so `acreplay.py`'s
names `dmgFrontDeform` (239) and `dmgFront` (243) are really damage zones 0 and 4. `fuel` byte = fuel /
maxFuel × 255, `engineHealth` = life / 1000 × 255, `tyreDirt` = `tyreDirty` (0..20) × 12.75. Status bit 3
= horn, bit 9 = gear grinding.

## 3. What a driver's game sends to the server

Names below come from AssettoServer (open source, `master` branch) and were checked against the 21 Nov
journal.

### 3.1 Car update, UDP 0x46, about 31 a second (62 bytes)
`u8 0x46, u8 sequence, u32 sender ms, f32 pos[3], f32 rot[3], f32 vel[3], u8 tyre angular speed[4],
u8 steer, u8 wheel angle, u16 rpm, u8 gear, u32 status, i16 performance delta, u8 gas, f32 normalised
track position`. This is nearly all of the 2.7 KB/s a driver sends.

Status bits:

| Bit | Name (AssettoServer) | Seen 21 Nov |
|---|---|---|
| 0x1–0x8 | (wheel FL..RR locked/spinning) | rare, as expected |
| 0x10 | BrakeLightsOn | 14–23% of a racing driver's samples |
| 0x20 | LightsOn | never (day race) |
| 0x40 | Horn | a few presses |
| 0x800 / 0x1000 / 0x2000 | IndicateLeft / IndicateRight / HazardsOn | never |
| 0x4000 | HighBeamsOff | once |
| 0x200000 / 0x400000 | WiperLevel1 / 2 | never |
| 0x8000 + 0x10000 | not in AssettoServer | a 2-bit counter (phase 0..3) that steps every update, on every client. Some higher bits are multiplexed by it (below): such a flag is only valid in its phase, so it must be held for the other three updates. |
| 0x20000000 | not in AssettoServer | at session start, the race-over teleport and Kulich's reset: likely "teleported" |
| 0x100 | not in AssettoServer | once |
| 0x20000, 0x800000 | not in AssettoServer | in every phase; short episodes, 0x800000 mostly near gear changes |
| 0x40000, 0x1000000 | not in AssettoServer | **phase 3 only**; they show up as per-car byte 89 bits 1 and 2 in the recording game's replay |
| 0x4000000 | not in AssettoServer | **phase 0 only: `extraD`** (verified: held over the other phases it matches the driver's `ac.getCar().extraD` in the replay to one frame in 8,795) |

### 3.2 CSP's extended messages (0xAB)
These go over TCP or UDP: `u8 0xAB, u8 kind, u8 session id, u16 type, data`. AssettoServer handles only
the handshake and a few Lua events itself and relays everything else unparsed to the other clients.
The club's servers run ACSM with Kunos's acServer, not AssettoServer, so which of these get through
there is not checked. Message types:
`HandshakeIn/Out 0/1` (the client sends CSP version, WeatherFX on, input method, RainFX on, a unique
key), signature 2–5, `ConditionsV1/V2 1000/1001`, `ChatSharedSetup 2000`, `TrackSharedTrigger
10000/10001`, `DriverNameChange 14000`, `CarColorChange 15000`, **`CarTyreState 15001`**, **`CarPartsState
15002`**, chase mode 30000/30001, `AdminPenalty 50000`, **`LuaMessage 60000–60003`** (`ac.OnlineEvent`:
any online script or app can send its own struct, broadcast, to one car, or in range). Which of these
our clients actually send is not measured: the recorder captures only 0x46 and 0x4E.

### 3.3 What ends up in other drivers' replays
For another driver's car, the recording game stores what the network carried: the base frame (position,
rotation, velocity, wheel speed, steer, rpm, gear, gas, brake light and slip bits, damage, body dirt),
gear and throttle in the per-car record, the extras byte, the per-wheel surface and contact-normal
bytes, byte 89, and the dirt stream. Pedal travel (beyond the brake light), clutch, tyre load/slip,
collisions and anything about the tyres exist only in the driver's own recording. That is the gap the
detail script fills.

## 4. Findings that matter

1. **Server replays now carry the time of day and weather type** (24 Nov 2026, `EXT_PERFRAME_v1`;
   in game `sim.timeTotalSeconds` follows it exactly). Each session opens at the server's `SUN_ANGLE`
   and runs at the weather string's `_mult=`. Rebuilt from its journal, the 21 Nov race matched Kulich's
   own recording within 0.2–18 s: the drivers' games ran the clock at 0.99×. Writing an `EXT_PERRACEFRAME_v1` too would give apps the
   session clock and the race flags (yellow, chequered); not done.
2. **No app gets tyre data in a replay**, not even from the driver's own recording (section 1). To show
   tyre temperatures, pressures or wear in replays, an app has to record them itself with
   `ac.ReplayStream` while driving and read them back.
3. **Per-frame time is uneven** (2, frame timing). An app converting frame numbers to times should use
   `sim.timeToSessionStart`, not `frame × 60 ms`.
4. **`car.clutch` is 1 with the pedal released.** The SDK says the opposite. In this race the value was 1
   for 70% of the time and 0 on the grid. `detail.py`'s comment ("255 = pedal fully pressed") follows the
   SDK and has the sense reversed; the bytes themselves are fine.
5. **A shared replay contains its recorder's `race.ini`**: driver name, server name, IP and ports, CM's
   driven distance. Worth knowing before posting replays.
6. **The RacReplayDataProbe stream sits in every recording made while the app runs** (about 0.9 MB per
   30 min). Remove the app when its test is done.

## 5. Open

- Internal per-car bytes (wheel 0–8, 11, 16–18; car 89, 96, 104–107) are not exposed to apps, so their
  names matter only for writing them (for example in server replays). They could be settled by editing
  copies of a replay and watching what changes on screen.
- Status bits 0x20000, 0x40000, 0x800000, 0x1000000, and what the other phases of the counter carry
  (lights, indicators and the other extras are probably among them): need a live drive with the
  driver's own `ac.getCar(0)` logged next to the journal, switching each one on in turn.
- Other extras bits in byte 88, lights, wipers and rain fields (`EXT_PERFRAME_v1` bytes 16–47): need a
  recording where they are used.
- Which CSP extended messages pass through ACSM's acServer: needs a short packet capture of one client.
