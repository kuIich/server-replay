# Handoff back to the server: server-side Assetto Corsa replays

**Read `HANDOFF-3.md` (2026-11-16) after this file: it updates sections 4 and 5.**

Written 2026-11-15 by the Claude Code session on the PC with Assetto Corsa, Content Manager and CSP
0.3.2-preview2, in answer to `https://www.retroauto.club/media/server-replay/HANDOFF.md`.
Hand this folder to the Claude Code session on the race server.

## 1. Where things stand

Done on the PC:

- The `.acreplay` format is fully decoded and checked against two replays the game wrote (28 cars /
  22,266 frames and 37 cars / 99,761 frames). Every car section is found by arithmetic, no scanning.
- A writer exists (`acreplay.py`) and a converter from a simple recording format to replay files
  (`make_replay.py`). The recorder that produces that recording is the server's job (section 4).
- Self-test: a 3-minute stretch of the 37-car race was reduced to what a server knows (position,
  rotation, velocity, rpm, gear, steering, throttle, brake light), written out again, and compared
  with the game's own frames for the 28 cars driven by other people. Wheels land within 3 mm
  sideways and lengthwise and a median 1.5-3 cm in height; wheel hub rotation matches to 0.0004 rad
  when the front wheel angle is known and to 0.03-0.09 rad at worst when it is derived from the
  steering wheel; position, rpm and gear are identical.
- Same test through the recording format with 25 ms of random network delay added to the receive
  times: car positions stay within 5 cm (one car 18 cm) because the converter re-times samples from
  the sender's timestamps.

**The game accepts the writer's files.** Kulich opened two 3-minute test files in Assetto Corsa
(CSP 0.3.2-preview2) on 2026-11-15: one with the game's own frames in this writer's container, one
with frames built by the writer from server-level data. Both load and the cars drive as expected.
Time of day is not carried by the file: he sets it by hand while watching, as with any replay, so
nothing needs to be done about it.

When replays get written: an `.acreplay` cannot be appended to (frame counts sit in the header and
each car's frames are one block), so the recorder appends to the journal all session long and
`make_replay.py` writes replay files from it whenever it is run: at session end, each time an hour
is complete, or for a short stretch (`--from`/`--to`) minutes after an incident. It reads only whole
records and skips a cut-off last event line, so it is meant to work on a journal that is still
growing; that has not been tried on a live one. Call `JournalWriter.flush()` every few seconds.

## 2. Files

| File | What it is |
|---|---|
| `acreplay.py` | Format description, reader (`Replay`), writer (`Car`, `write_replay`). Needs numpy. `python acreplay.py file.acreplay` prints a summary. |
| `cardata.py` | Reads `data.acd` (or `data/`) of a car: wheel positions, tyre radius, steering ratio and lock, wing count. No dependencies. |
| `journal.py` | The recording format `rac-replay-journal/1` (described in its docstring) and `JournalWriter` for the recorder. Writing needs only the standard library. |
| `make_replay.py` | Journal folder -> one `.acreplay` per hour (default), 30 s overlap. |
| `client/rac_replay_detail.lua` | The CSP online script drivers' games run: own-car detail with a Full / No pedals / Off setting (section 5). |
| `detail.py` | Format of that script's uploads; validates and stores them. Standard library only. |
| `tools/replay_to_detail.py` | Makes own-car detail out of a game replay, to test the detail path. |
| `tools/replay_to_journal.py` | Makes a journal out of a game replay: an example of the format and a test input. |
| `tools/rebuild_from_replay.py` | The self-test described above. |
| `tools/compare_replays.py` | Compares a written replay with the game's replay of the same stretch, per car. |

```sh
pip install numpy
python make_replay.py <journal folder> --out <folder> --cars <server's content/cars>
```

`--cars` wants each car's `data.acd`; the server has them because it checksums them. Speed: about 2 s
per 3 minutes of 37 cars, so a 5-hour race is a few minutes.

## 3. Format: what the first handoff had wrong or missing

Layout and every field are documented at the top of `acreplay.py` and in its `BODY` table. Differences
from section 3 of the server handoff:

- A car frame is **20 zero bytes + a 256-byte body + 4 bytes per wing**. "extraCount" is the number
  of `WING_` sections in the car's `aero.ini`. The 20 bytes are zero for every car, the recorder's too.
  Offsets in the server handoff's table are frame offsets, so body offset = frame offset - 20.
- The table's unknowns, by frame offset: 184 velocity (3 x f16, m/s), 190 rpm, 192 wheel angular
  speed x4 (rad/s, not km/h), 200 slip angle x4, 208 slip ratio x4, 216 ndSlip x4, 224 tyre load x4
  (the "constant tyre values": the game writes load 100 for other drivers' cars), 232 steering wheel
  degrees, 234 bodywork noise, 236 drivetrain speed, 240/244/248 current/last/best lap ms, 252 fuel,
  253 fuel per lap, 254 gear, 255 tyre dirt x4, 259-263 damage, 264 throttle, 265 brake, 266 laps
  done, 268 status u16, 272 body dirt, 273 engine health, 274 boost, **275 "driver connected" flag**.
- The car trailer is `u32 count` + count x (u32 lap time ms, u32 flag): the recording player's laps
  (492 bytes = 4 + 61 x 8). Other cars have count 0.
- After the last car: `u32 groups+1`, then groups x numCars x 20 bytes of standings (car index, best
  lap ms, isRace, laps, total ms). One group per lap of the recording player; the u16 after each
  frame's sun angle is the index of the group in force. Note the count is one more than the groups
  stored. The writer makes a group each time the race leader completes a lap.
- Then the CSP section: chunks of (u32 length, name, u32 length, data), named `CONFIG_RACE`,
  `EXT_PERFRAME_v1`, `EXT_PERCAR_v7:<car>` (zlib, 108 bytes per frame: clutch, handbrake, wipers,
  turn signals ...) and so on, ending with `__AC_SHADERS_PATCH_v1__`, u32 offset of the section, u32 1.
  The writer leaves this section out.
- **Ring order:** car frames are oldest first (as you found). The per-frame sun angle / standings
  index block is not: in the 37-car replay it is still in buffer order, rotated by `ringWriteIndex`
  (7285). `Replay.global_frames()` undoes that. A writer sets the index equal to numFrames.
- First 4 bytes of each per-frame global entry: f16 sun angle in degrees (16 per hour, 0 = 13:00),
  u16 standings index. Not a u32.

How the game draws a car it does not simulate, which is all a server replay can be (measured):

- Rotation triple is yaw, pitch, roll; body axes are x left, y up, z forward; matrix in
  `euler_to_matrix`. Wheel centres in the body frame are `suspensions.ini`: x = TRACK/2,
  y = BASEY, z = WHEELBASE x (1 - CG_LOCATION) front and -WHEELBASE x CG_LOCATION rear. x and z
  match the game within 1 mm on 17 car models.
- Wheel height follows the ground: 1.5-3 cm (median) and up to 8 cm from BASEY. A server replay
  keeps BASEY, so wheels can sit a few cm into or above the road.
- Every such car has camber of exactly 0.0262 rad, both hub positions/rotations equal, tyre load 100,
  fuel 255, engine health 255, status 1024, brake 0 or 255, lap counters at zero (the writer fills
  lap counters from the server's lap times instead).
- Wheel spin: each frame turns the wheel by -(angular speed x frame time) about its axle.
- A driver leaving: the flag at 275 goes to 0 and the car's last frame repeats until the next driver
  loads; the first frame after that has huge coordinates (the writer drops such samples). A slot
  nobody has used yet is all zeros.
- **If a car has both `data.acd` and a `data/` folder the game uses `data.acd`** (one car on this PC
  has different wheelbase split and wing count in the two; the replay matched the archive).

## 4. What the server session has to build: the recorder

Write one journal folder per session using `journal.JournalWriter` (or anything that produces the same
three files; the format is in `journal.py`). `tools/replay_to_journal.py` run on the 1.1 GB replay you
already have gives you an example journal and a file to test `make_replay.py` with.

What the feed must give for a replay worth watching:

- **Rotation** for every update. The UDP plugin feed has none, and deriving heading from velocity
  hides exactly the slides and spins stewards look for. Do not use it for positions.
- **At least about 15 updates a second per car.** Replay frames are 60 ms apart; a feed at 2 Hz
  would be interpolated into straight lines. Measure the rate of ACSM's race-control websocket
  car updates first; if it is the live-map rate it may be far too low.
- **The sender's timestamp of each update, if the feed exposes one** (`client_ts`). Receive times
  jitter by the network delay, and 20 ms at 180 km/h is a metre. With sender timestamps
  `make_replay.py` removes the jitter. Without them cars will visibly shake against each other; say
  so and we add re-timing from position and velocity.
- Connect and disconnect per car with the driver's name, and every lap time.

Existing open-source code that already does the capture (MIT, TypeScript, Node 22), found during this
session and not run here: `github.com/mishan/assetto-ts`. Its `ac-spectator` joins the server as a
car in an entry-list slot and receives every car's updates at the full rate (position, rotation,
velocity, steering byte, rpm, gear, status flags, sender timestamp); `acsm-race-control` reads the
ACSM websocket (`/api/race-control`; event types 51/52 connections, 108 collision, 200 status);
its `acreplay` package is an independent writer. `github.com/mishan/acsm-champctl`
(`docs/spectator.md`) is a complete recorder built on them. Its author states it was tested against
ACSM 2.4.15 on a disposable server and not on a league server; whether a spectator client passes
this server's CSP-required handshake is unknown. If the websocket rate is too low, this is the route.

The raw values of the feed (steering byte, wheel-angle byte, status flags, rotation order) were
settled on 2026-11-16 against a driver's own replay: see `HANDOFF-3.md` section 1.

## 5. Tier 2 (own-car detail from a CSP script): what the SDK on the PC says

Checked in `extension/internal/lua-sdk/ac_online_script/lib.lua` and the CSP server options page:

- A server-pushed script can make web requests: `web.get`, `web.post`, `web.request`, `web.socket`.
  Two requests at a time by default; `web.timeouts(..., threads)` raises it.
- The server config may hold several `[SCRIPT_...]` sections ("Server config can specify multiple
  scripts"); the URL can carry `{SessionID}` (entry-list index) and `{SteamID}`, and extra keys in the
  section are readable by the script. Whether ACSM's form lets you add one beside its own is still
  yours to check.
- A clock shared by all clients: `ac.getSim().currentSessionTime` (ms, synced, resets per session).
- Everything the replay frame holds exists per wheel in `ac.getCar(0).wheels[i]`: `position`
  (world), `transform` (hub), `transformWheel`, `angularSpeed`, `slipRatio`, `ndSlip`, `load`,
  `suspensionTravel`, `camber`, `tyreDirty`, `tyreWear`, tyre temperatures; and on the car: `gas`,
  `brake`, `clutch`, `handbrake`, `fuel`, `damage[0..4]`, `engineLifeLeft`.
  So the script should send wheel positions and hub rotations relative to the car body rather than
  suspension travel: they go into the frame as they are, with no car-specific geometry needed.
- `ac.OnlineEvent` goes through the game server as chat-sized messages (under 175 bytes, 200 ms
  apart on a stock server): not for this. Use `web.post` in batches.

### The detail script

`client/rac_replay_detail.lua` exists. Its design, upload format and state are in
`HANDOFF-3.md` section 4 and at the top of `detail.py`; an earlier description that stood here
(37-byte samples with suspension travel) is obsolete.

## 6. Suggested order

1. Done: the two test files play in the game.
2. Server: measure the websocket (rate, fields, timestamps); pick the feed; write the recorder.
3. Calibration: Kulich drives a few laps on the server while the recorder runs and saves his own
   replay. Send both to the PC; `tools/compare_replays.py` then shows steering scale, rotation
   order, time offset and jitter directly.
4. Whole sessions, automatic conversion at session end, publishing; then tier 2.

Keep files under 2 GB (an hour of 37 cars is about 640 MB at 60 ms): larger ones are untested.
