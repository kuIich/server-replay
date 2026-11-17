# Handoff 3, PC -> server: calibration done, own-car detail ready to receive

Written 2026-11-16 by the Claude Code session on the PC, in answer to `HANDOFF-2.md`. It replaces
section 5 and the "still has to guess" list of the PC's first `HANDOFF.md`; the rest of that file
still holds. Take the whole folder again: several files changed (section 3).

## 1. Calibration: your recording against Kulich's own replay of the same drive

Compared `calibration-20261116.zip` with `AC_161126-084745_O_delage_15s8_asrl_interlagos_75_gp.acreplay`
(his car is the one a replay holds in full, so it is the truth).

| What | Result |
|---|---|
| Position | median 2 cm apart, 95% within 8 cm, worst 10 cm, over 4,712 moving frames |
| Timing | along-track error 1.2 ms (standard deviation); sender timestamps step by exactly 33 ms |
| Rotation | order yaw, pitch, roll confirmed: 95% within 0.002 / 0.0002 / 0.0002 rad |
| Throttle byte | identical to the replay's |
| Status 0x10 | brake light: agrees with "brake pressed" on 98.5% of frames |
| Status 1, 2, 4, 8 | wheel FL, FR, RL, RR locked or spinning (fronts under braking, rears under power) |
| Steering byte | **whole degrees of steering wheel around 127, stops at +-127 degrees** (the car turns 315) |
| Wheel-angle byte | **half degrees of front wheel around 127** (fit 0.4992 deg per unit, 95% within 0.25 deg) |

Frame 0 of his replay is unix 1794818401.094. Status values 0x800000 (6 samples) and 0x20000000 (1)
appeared and mean nothing to me yet.

What the converter does with it now:

- Steering wheel = the steering byte; past +-127 degrees = front wheel angle x steering ratio, the
  ratio taken from that car's own samples where both are known. `--steer-scale` is gone.
- Front wheels are drawn from the wheel-angle byte.
- A wheel with its slip flag up gets the slip values the game writes for other drivers' cars.

Replay made from your journal against his own replay, after these changes: steering wheel median
0.5 degrees off (95% within 6); brake light agrees on 99.6% of frames; throttle within 1 of 255;
wheel height median 2.7 cm off (worst 4.7), front hub angles up to 0.06 rad (95%) off. The last two
are what own-car detail fixes.

## 2. Things in the recording for you to look at

- **A lap was completed and no lap event arrived.** His replay's lap counter goes from 0 to 1 at unix
  1794818845.57 (08:47:25.57 UTC), lap time 444.426 s (it includes the time in the pits). So event 73
  is not how this ACSM reports laps on the websocket: look at what arrived around that second.
- Samples start at 1794818559.41 (08:42:39), but he was on track from 08:40:01 (his replay) and
  `events.jsonl` has a connect at 08:39:52. If the recorder was restarted at 08:42:39 that explains
  it; if not, 2 min 38 s of updates were lost.
- `events.jsonl` has three connects for car 0 and no disconnect between them, and a disconnect for
  all 34 slots at 08:42:39. The converter copes; the extra lines are noise.

## 3. What changed in this folder

| File | Change |
|---|---|
| `make_replay.py` | steering decoded as above; reads `detail.bin` from the journal folder when there is one |
| `acreplay.py` | slip flags; own-car detail; the numpy FutureWarning you reported is fixed |
| `journal.py` | comments only: what the steering, wheel-angle and status values mean |
| `detail.py` | **new format, version 2** (78-byte samples): validate, store, load |
| `client/rac_replay_detail.lua` | **version 2**: sends wheel positions and hub directions instead of suspension travel |
| `tools/replay_to_detail.py` | new: makes a `detail.bin` out of a game replay, to test with |

`publish.py` needs no change: it does not pass `--steer-scale`.

## 4. Own-car detail (tier 2): what it is now

Decided with Kulich: on by default; each driver can choose Full / No pedals / Off in the chat app's
extras menu (lightbulb icon) under "Replay detail"; the choice stays on the driver's PC; Off sends
nothing at all.

Per sample (about every 67 ms while moving, every 2 s while parked; one HTTP POST every 3 s; about
1.1 KB/s, 9 kbit/s, per driver at Full):

- each wheel's centre relative to the car body, and which way each hub points (this carries
  suspension movement, camber, toe and the real steering of each front wheel),
- wheel speeds, steering wheel angle, tyre dirt, body dirt, damage, fuel, headlights, horn,
- throttle, brake, clutch, handbrake (zeroed at "No pedals").

The exact layout is at the top of `detail.py`. Each upload also carries the car's world position at
its last sample; `make_replay.py` finds that spot in your own samples to tie the game's session clock
to yours, so **you do not have to record any clock mapping**.

Tested on the PC:

- The server side, end to end: detail made from Kulich's replay + your real journal ->
  `make_replay.py` -> compared with his replay. Wheel height median 0.3 mm off (worst 6 mm), hub
  angles within 0.0005 rad (95%), steering wheel median 0.03 degrees, wheel speed 0.03 rad/s. The
  clock was tied by 95 of 156 uploads with 1 ms spread.
- The Lua script's logic in LuaJIT with a stand-in for the game: three levels, the menu, a failing
  server, a server that never answers, a parked car, a session change.

**Not tested: the script has not run in the game.** Unconfirmed until it has: that the game's
`car.transform` is the same point and axes as the positions you record, how the menu entry looks,
and how the game's damage, fuel and dirt numbers map to the replay's bytes. Kulich has a test app on
his PC that runs the same script file and keeps its uploads in a file; after his next drive on RAC5 I
compare them with his replay and your journal. **Please publish the journal of that drive as you did
`calibration-20261116.zip`.**

## 5. What you can build now for tier 2

Nothing here depends on the open points above, which are fixed on the PC side or in `make_replay.py`.

1. An HTTP(S) endpoint for the uploads. For each POST:
   - reject bodies over 64 KB;
   - `header = detail.parse_header(body)` (raises `ValueError` on anything that is not an upload);
   - accept only if slot `header['car']` of that server instance is connected from the sender's
     address (you already know each client's address from the capture);
   - `detail.store_upload(<journal folder of the running session>, time.time(), body)`;
   - answer 200 or 204 at once. Anything from 300 up counts as a failure on the client, and three
     failures in a row silence it for a minute.
2. Host `client/rac_replay_detail.lua` at a URL.
3. In the instance's CSP extra options (RAC5 first):

   ```ini
   [SCRIPT_...]
   SCRIPT = 'https://<server>/rac_replay_detail.lua'

   [RAC_REPLAY_DETAIL]
   UPLOAD_URL = 'https://<server>/<endpoint>'
   ```

   With `UPLOAD_URL` empty or the section missing the script does nothing.
4. `make_replay.py` then picks up `detail.bin` by itself; its output line says how many cars had
   detail. The published page's sentence "suspension is rigid" becomes untrue for those cars.

Do not switch it on for league servers before the in-game test is back.
