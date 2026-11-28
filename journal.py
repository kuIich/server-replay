"""Recording journal: what a recorder on the server writes while a session runs, and what
make_replay.py turns into .acreplay files afterwards. Format name: rac-replay-journal/1.

A journal is a folder with three files:

session.json   one JSON object, written when recording starts (rewrite it if more becomes known):
    format       "rac-replay-journal/1"
    track, layout
    session      name such as "RACE"; is_race true/false (decides how standings are sorted)
    start_unix   unix time of the session start (lights out for a race); only a reference point
    start_estimated  true when ACSM sent no start time and the recorder worked it out (optional)
    finished_unix    when the session ended; the recorder never appends to a finished journal (optional)
    weather      the server's weather GRAPHICS string, copied as is (optional)
    sun_angle    degrees at start_unix on AC's scale, 0 = 13:00, 16 per hour (optional). The recorder
                 takes the server's SUN_ANGLE, which is the time of day when each session opens (a race
                 opens WaitTime before lights out).
    time_mult    time-of-day multiplier (optional; default: the weather string's "_mult=", else 1)
    ambient_c, road_c   the session's air and road temperature in °C (optional)
    steer_unit   "byte" (default: raw network byte, 127 = centre) or "deg" (see samples)
    cars         [{"id": 0, "model": "...", "skin": "...", "team": "", "nation": ""}, ...]  every slot

events.jsonl   one JSON object per line, appended as things happen, "t" is unix time in seconds:
    {"t": .., "type": "connect",    "car": 3, "driver": "Name", "nation": "CZE", "team": ""}
    {"t": .., "type": "disconnect", "car": 3}
    {"t": .., "type": "lap",        "car": 3, "lap_ms": 101234, "cuts": 0}
  A car is drawn only between a connect and the next disconnect. Drivers already connected when the
  recording starts need a connect event too.
  From ACSM's session log (acsm_log.py; optional, whole-second times):
    {"t": .., "type": "split",   "car": 3, "index": 0, "split_ms": 44736, "cuts": 0}   cuts so far in the lap
    {"t": .., "type": "lap_log", "car": 3, "lap_ms": 101234, "cuts": 2, "splits_ms": [44736, 30120, 26378]}
    {"t": .., "type": "damage",  "car": 3, "driver": "Name", "zones": [front, rear, left, right, max]}
    {"t": .., "type": "tyres",   "car": 3, "compound": "SV"}
    {"t": .., "type": "pit",     "car": 3, "in_pit": true}
    {"t": .., "type": "p2p",     "car": 3, "left": 4, "active": false}
  make_replay.py (car_laps) takes a lap's cuts from the lap_log event of the same lap, and adds lap_log laps
  the websocket missed.

samples.bin    fixed 64-byte little-endian records, appended in arrival order, all cars mixed:
    f64 t          unix time in seconds when the update was received
    u32 client_ts  the sender's own timestamp from the update, ms (0 if the feed does not carry one)
    u8  car        slot id
    u8  gear       0 reverse, 1 neutral, 2 first, ...
    u8  steer      raw steering byte: whole degrees around 127, stops at +-127 (ignored when
                   steer_unit is "deg")
    u8  gas        0..255
    u16 rpm
    u8  wheel_angle  raw front-wheel-angle byte: half degrees around 127; 0 if the feed has none
    u8  reserved
    u32 status     raw status flags: 1, 2, 4, 8 = wheel FL, FR, RL, RR locked or spinning; 0x10 = brake light
    f32 pos[3]     world position
    f32 rot[3]     rotation as the game sends it (yaw, pitch, roll in radians)
    f32 vel[3]     world velocity, m/s
    f32 steer_deg  steering wheel angle in degrees when steer_unit is "deg", else 0

Writing needs only the standard library (JournalWriter); reading needs numpy.
"""
import json
import os
import struct

FORMAT = 'rac-replay-journal/1'
RECORD = struct.Struct('<dIBBBBHBBI3f3f3ff')
assert RECORD.size == 64

def weather_time_mult(weather):
    """Time-of-day multiplier from a WeatherFX weather string such as
    "sol_01_clear_type=15_time=0_mult=1_start=1750496400" (ACSM writes these), or None. Drivers' games
    follow this one, not the server's TIME_OF_DAY_MULT (21 Nov 2026: 1 in qualifying and races, 0 in the
    practice server, matching the time of day in the drivers' own replays)."""
    import re
    m = re.search(r'_mult=([0-9]+(?:\.[0-9]+)?)', weather or '')
    return float(m.group(1)) if m else None


STATUS_BRAKE_LIGHTS = 0x10      # checked against a driver's own replay: agrees on 99% of frames
STATUS_LIGHTS = 0x20            # from AssettoServer's flag list; not yet seen in a recording


class JournalWriter:
    """For the recorder. Not thread safe; call flush() now and then (it is cheap)."""

    def __init__(self, folder, track, layout, cars, session='RACE', is_race=True, start_unix=None, **extra):
        os.makedirs(folder, exist_ok=True)
        self.folder = folder
        self.meta = dict(format=FORMAT, track=track, layout=layout, session=session, is_race=bool(is_race),
                         start_unix=start_unix, cars=list(cars), **extra)
        self.write_session()
        self._events = open(os.path.join(folder, 'events.jsonl'), 'a', encoding='utf8')
        self._samples = open(os.path.join(folder, 'samples.bin'), 'ab')

    def write_session(self):
        tmp = os.path.join(self.folder, 'session.json.tmp')
        with open(tmp, 'w', encoding='utf8') as f:
            json.dump(self.meta, f, indent=1)
        os.replace(tmp, os.path.join(self.folder, 'session.json'))

    def event(self, t, type, car, **fields):
        self._events.write(json.dumps(dict(t=t, type=type, car=car, **fields), ensure_ascii=False) + '\n')

    def sample(self, t, car, pos, rot, vel, rpm, gear, steer=127, gas=0, status=0, client_ts=0, wheel_angle=0,
               steer_deg=0.0):
        self._samples.write(RECORD.pack(t, client_ts & 0xFFFFFFFF, car, gear & 0xFF, int(steer) & 0xFF,
                                        int(gas) & 0xFF, min(max(int(rpm), 0), 65535), wheel_angle & 0xFF, 0,
                                        status & 0xFFFFFFFF, *pos, *rot, *vel, steer_deg))

    def flush(self):
        self._events.flush()
        self._samples.flush()

    def close(self):
        self._events.close()
        self._samples.close()


def read_journal(folder):
    """Returns (meta, events, samples): events is a list of dicts sorted by time, samples a numpy
    structured array (memory mapped, arrival order)."""
    import numpy as np
    dtype = np.dtype([('t', '<f8'), ('client_ts', '<u4'), ('car', 'u1'), ('gear', 'u1'), ('steer', 'u1'),
                      ('gas', 'u1'), ('rpm', '<u2'), ('wheel_angle', 'u1'), ('reserved', 'u1'), ('status', '<u4'),
                      ('pos', '<f4', 3), ('rot', '<f4', 3), ('vel', '<f4', 3), ('steer_deg', '<f4')])
    assert dtype.itemsize == RECORD.size
    with open(os.path.join(folder, 'session.json'), encoding='utf8') as f:
        meta = json.load(f)
    if meta.get('format') != FORMAT:
        raise ValueError('%s is not a %s journal' % (folder, FORMAT))
    events = []
    path = os.path.join(folder, 'events.jsonl')
    if os.path.isfile(path):
        with open(path, encoding='utf8') as f:
            for line in f:
                line = line.strip()
                if line:
                    try:
                        events.append(json.loads(line))
                    except ValueError:
                        pass                    # a line cut off by a crash
    events.sort(key=lambda e: e['t'])
    path = os.path.join(folder, 'samples.bin')
    count = os.path.getsize(path) // dtype.itemsize if os.path.isfile(path) else 0
    samples = np.memmap(path, dtype=dtype, mode='r', shape=(count,)) if count else np.zeros(0, dtype=dtype)
    return meta, events, samples
