"""Assetto Corsa .acreplay (version 16): reader and writer.

Everything here was checked against two replays the game itself wrote (28 and 37 cars, CSP 0.3.2).
Format facts first came from github.com/abchouhan/acreplay-parser and github.com/mishan/assetto-ts.

File layout (little endian, str = i32 length + bytes):

    i32 version (16), f64 frame interval in ms, str weather, str track, str layout
    i32 numCars, i32 recordingIndex, i32 numFrames, i32 numTrackObjects
    numFrames * (f16 sun angle in degrees, u16 standings index [, 12 bytes per track object])
    per car:
        str model, str driver, str nation, str team, str skin, i32 numFrames, i32 numWings
        numFrames * (20 zero bytes + 256 byte body + f32 * numWings)
        u32 lapCount, lapCount * (u32 lap time ms, u32 flag)      the game fills it for the recording
                     player's car only (flag 1 on every clean lap seen so far); the replay's lap list
                     comes from here. This writer fills it for every car.
    u32 groups + 1, groups * numCars * (u32 car, f32 best lap ms, u32 isRace, u32 laps, f32 total ms)
                     (CSP 0.2.11 reads groups + 1 groups when a CSP section follows and crashes if the
                     last one is missing, so this writer then writes one more: a copy of the last)
    optional Custom Shaders Patch section: entries (u32 name length, name, u32 data length, data), then
                     "__AC_SHADERS_PATCH_v1__", u32 offset of the first entry, u32 1. This writer puts in
                     EXT_SESSIONDATA_v1 and an empty EXT_PERCAR_v7:<car> per car (needed for tyre dust).

Car frames are stored oldest first. The per-frame sun/standings block is NOT: when the game's replay
buffer had wrapped (recordingIndex != numFrames) that block is still in buffer order, so car frame k
belongs to block entry (k + recordingIndex) % numFrames. A writer avoids the question by setting
recordingIndex = numFrames.

Needs numpy.
"""
import mmap
import os
import struct
import zlib

import numpy as np

VERSION = 16
CSP_POSTFIX = b'__AC_SHADERS_PATCH_v1__'
# CSP's per-car record (108 bytes a frame: four 20-byte wheel blocks, then 28 bytes for the car) as
# the game writes it for a car it has no data about. CSP draws tyre dust and smoke in a replay only
# when the car has such a record at all; with this empty one it takes everything from the base frames
# (tested on a gravel oval, 2026-11-16).
CSP_PERCAR_EMPTY = bytes.fromhex(
    '00000000000000000000ff000000000000000000' * 4 +
    '00000000000000000000000000020000000001000000000000000000')
assert len(CSP_PERCAR_EMPTY) == 108

BODY = np.dtype([
    ('pos', '<f4', 3),            # 0   world position of the car body, y is up
    ('rot', '<f2', 3),            # 12  yaw, pitch, roll in radians (see euler_to_matrix)
    ('pad0', '<u2'),              # 18
    ('wsp', '<f4', (4, 3)),       # 20  wheel hub positions (parts that do not spin), FL FR RL RR
    ('wsr', '<f2', (4, 3)),       # 68  wheel hub rotations
    ('wp', '<f4', (4, 3)),        # 92  wheel positions
    ('wr', '<f2', (4, 3)),        # 140 wheel rotations, including spin
    ('vel', '<f2', 3),            # 164 m/s, world
    ('rpm', '<f2'),               # 170
    ('wav', '<f2', 4),            # 172 wheel angular speed, rad/s
    ('slipAngle', '<f2', 4),      # 180
    ('slipRatio', '<f2', 4),      # 188
    ('ndSlip', '<f2', 4),         # 196
    ('load', '<f2', 4),           # 204 N; the game writes 100 for cars of other drivers
    ('steer', '<f2'),             # 212 steering wheel, degrees
    ('bodyNoise', '<f2'),         # 214
    ('drivetrain', '<f2'),        # 216 rad/s
    ('pad1', '<u2'),              # 218
    ('lapTime', '<u4'),           # 220 ms into the current lap
    ('lastLap', '<u4'),           # 224
    ('bestLap', '<u4'),           # 228
    ('fuel', 'u1'),               # 232 255 for cars of other drivers
    ('fuelPerLap', 'u1'),         # 233
    ('gear', 'u1'),               # 234 0 = reverse, 1 = neutral, 2 = first
    ('tyreDirt', 'u1', 4),        # 235
    ('dmgFrontDeform', 'u1'),     # 239
    ('dmgRear', 'u1'),            # 240
    ('dmgLeft', 'u1'),            # 241
    ('dmgRight', 'u1'),           # 242
    ('dmgFront', 'u1'),           # 243
    ('gas', 'u1'),                # 244
    ('brake', 'u1'),              # 245 0 or 255 for cars of other drivers
    ('lap', 'u1'),                # 246 laps completed
    ('unk247', 'u1'),             # 247
    ('status', '<u2'),            # 248 bit 3 horn, bit 12 lights; 1024 for cars of other drivers
    ('unk250', '<u2'),            # 250
    ('dirt', 'u1'),               # 252
    ('engineHealth', 'u1'),       # 253
    ('boost', 'u1'),              # 254
    ('present', 'u1'),            # 255 1 while a driver is connected to the car; 0 hides it
])
assert BODY.itemsize == 256

STANDING = np.dtype([('car', '<u4'), ('best', '<f4'), ('race', '<u4'), ('laps', '<u4'), ('total', '<f4')])
GLOBAL = np.dtype([('sun', '<f2'), ('standing', '<u2')])

# The game draws the wheels of every car it does not simulate with this camber, whatever the car.
REMOTE_CAMBER_RAD = 0.0262
STATUS_REMOTE = 1024
STATUS_HORN, STATUS_LIGHTS = 1 << 3, 1 << 12
STATUS_LAP_DONE = 1 << 11       # set on the one frame where a lap is completed: CSP puts its timeline lap marks there
DETAIL_MAX_GAP_S = 2.6          # the driver's game samples a parked car every 2 s
SLIP_RATIO_FLAGGED, ND_SLIP_FLAGGED = 1.6, 3.6


def frame_dtype(wings):
    fields = [('hdr', 'u1', 20), ('b', BODY)]
    if wings:
        fields.append(('wings', '<f4', (wings,)))
    return np.dtype(fields)


# ---------------------------------------------------------------------------------------------------
# Rotations. World: y up. Car body: x to the car's left, y up, z forward. R = Yaw * Pitch * Roll maps
# body to world. Measured: with this convention the wheels of a real replay sit still on the body.

def euler_to_matrix(yaw, pitch, roll):
    yaw, pitch, roll = np.broadcast_arrays(*(np.asarray(a, dtype='f8') for a in (yaw, pitch, roll)))
    cy, sy, cp, sp, c, s = np.cos(yaw), np.sin(yaw), np.cos(pitch), np.sin(pitch), np.cos(roll), np.sin(roll)
    m = np.empty(yaw.shape + (3, 3))
    m[..., 0, 0] = cy * c - sy * s * sp
    m[..., 0, 1] = cy * s + sy * c * sp
    m[..., 0, 2] = -sy * cp
    m[..., 1, 0] = -s * cp
    m[..., 1, 1] = c * cp
    m[..., 1, 2] = sp
    m[..., 2, 0] = sy * c + cy * s * sp
    m[..., 2, 1] = sy * s - cy * c * sp
    m[..., 2, 2] = cy * cp
    return m


def matrix_to_euler(m):
    """Returns an (..., 3) array of yaw, pitch, roll with pitch within +-90 degrees, as the game stores it."""
    out = np.empty(m.shape[:-2] + (3,))
    out[..., 1] = np.arcsin(np.clip(m[..., 1, 2], -1, 1))
    out[..., 0] = np.arctan2(-m[..., 0, 2], m[..., 2, 2])
    out[..., 2] = np.arctan2(-m[..., 1, 0], m[..., 1, 1])
    return out


def wrap_angle(a):
    return np.arctan2(np.sin(a), np.cos(a))


# ---------------------------------------------------------------------------------------------------
# Reader

class Replay:
    """Memory mapped reader. `cars[i]` are dicts; `frames(i)` gives a structured array (fields hdr, b, wings)."""

    def __init__(self, path):
        self.path = path
        self._f = open(path, 'rb')
        self.m = mmap.mmap(self._f.fileno(), 0, access=mmap.ACCESS_READ)
        self.size = self.m.size()
        self._p = 0
        self.version = self._i32()
        if self.version != VERSION:
            raise ValueError('only .acreplay version 16 is supported, this is version %d' % self.version)
        self.interval_ms = struct.unpack_from('<d', self.m, self._p)[0]
        self._p += 8
        self.weather, self.track, self.layout = self._s(), self._s(), self._s()
        self.num_cars, self.rec_index, self.num_frames, self.num_track_objects = (self._i32() for _ in range(4))
        self.global_off = self._p
        self.global_stride = 4 + 12 * self.num_track_objects
        self._p += self.global_stride * self.num_frames
        self.cars = []
        for i in range(self.num_cars):
            c = dict(index=i, offset=self._p)
            for k in ('model', 'driver', 'nation', 'team', 'skin'):
                c[k] = self._s()
            c['frames'], c['wings'] = self._i32(), self._i32()
            c['data'] = self._p
            c['dtype'] = frame_dtype(c['wings'])
            self._p += c['frames'] * c['dtype'].itemsize
            n = self._i32()
            c['laps'] = np.frombuffer(self.m, dtype='<u4', count=2 * n, offset=self._p).reshape(n, 2)
            self._p += 8 * n
            self.cars.append(c)
        self.after_cars = self._p
        self.csp_off = None
        if self.size >= len(CSP_POSTFIX) + 8:
            tail = self.m[self.size - len(CSP_POSTFIX) - 8:self.size]
            if tail[:len(CSP_POSTFIX)] == CSP_POSTFIX:
                self.csp_off = struct.unpack('<I', tail[len(CSP_POSTFIX):len(CSP_POSTFIX) + 4])[0]
        end = self.csp_off if self.csp_off is not None else self.size
        self.standings = np.zeros((0, self.num_cars), dtype=STANDING)
        if end - self.after_cars >= 4:
            groups = (end - self.after_cars - 4) // (STANDING.itemsize * self.num_cars)
            self.standings = np.frombuffer(self.m, dtype=STANDING, count=groups * self.num_cars,
                                           offset=self.after_cars + 4).reshape(groups, self.num_cars)

    def _i32(self):
        v = struct.unpack_from('<i', self.m, self._p)[0]
        self._p += 4
        return v

    def _s(self):
        n = self._i32()
        if not 0 <= n < 65536:
            raise ValueError('bad string length %d at offset %d' % (n, self._p - 4))
        v = self.m[self._p:self._p + n].decode('utf8', 'replace')
        self._p += n
        return v

    def frames(self, car):
        c = self.cars[car] if isinstance(car, int) else car
        return np.frombuffer(self.m, dtype=c['dtype'], count=c['frames'], offset=c['data'])

    def global_frames(self):
        """Sun angle and standings index per frame, put into the same (oldest first) order as car frames."""
        if self.num_track_objects:
            raise NotImplementedError('replays with track objects')
        g = np.frombuffer(self.m, dtype=GLOBAL, count=self.num_frames, offset=self.global_off)
        return np.roll(g, -(self.rec_index % self.num_frames)) if self.num_frames else g


# ---------------------------------------------------------------------------------------------------
# Writer

class Car:
    """One car of a replay to write.

    samples: dict of arrays, one entry per position update received from that car:
        t      seconds, any clock shared by all cars (float64)
        pos    (n, 3) world position
        rot    (n, 3) yaw, pitch, roll in radians
        vel    (n, 3) world velocity, m/s
        rpm, gear (0 reverse, 1 neutral, 2 first ...), steer (steering wheel degrees),
        gas (0..255), brake (0..255)
      optional:
        wheel_angle  front wheel steering angle in radians (default: steer / the car's steering ratio)
        slip         (n, 4) 0/1 per wheel: the wheel is locked or spinning (status flags 1, 2, 4, 8)
    laps: (t when the lap was completed, lap time in ms[, cuts]) for every lap of the session, also those before
        the part that is written, so lap counters are right.
    absent: (t from, t to) spans in which no driver was connected: the car stays where it was, hidden.
    geometry: dict as cardata.car_geometry() returns, or None for a generic car.
    detail: what the driver's own game reported about the car (see detail.py), or None. Dict of arrays,
        one entry per detail sample, used for the frames that have a sample within 2.6 s on both sides:
        t       seconds, same clock as samples
        offset  (n, 4, 3) wheel centres in the body frame (x left, y up, z forward), metres
        hub     (n, 4, 3, 3) rotation of each wheel hub relative to the body
        wav     (n, 4) wheel angular speed, rad/s
        steer   steering wheel degrees
        gas, brake  0..255, used where has_pedals is true
        dirt (n, 4) 0..255, damage (n, 5) 0..255, fuel 0..255, body_dirt 0..255, lights, horn (0/1)
        body_noise  what the game plays bodywork rattle from (see make_replay.prepare_detail)
        load (n, 4) N, nd_slip (n, 4), slip_ratio (n, 4): tyre load and slip, used where has_slip is true;
            the game plays tyre scrub and squeal from these
    """

    def __init__(self, model, skin, driver='', nation='', team='', samples=None, laps=(), absent=(),
                 geometry=None, wings=None, detail=None):
        self.model, self.skin, self.driver, self.nation, self.team = model, skin, driver, nation, team
        laps = sorted((float(l[0]), int(l[1]), int(l[2]) if len(l) > 2 else 0) for l in laps)
        self.laps = [(t, ms) for t, ms, _ in laps]
        self.lap_cuts = [c for _, _, c in laps]
        self.absent = sorted((float(a), float(b)) for a, b in absent)
        self.geometry = geometry
        self.wings = wings if wings is not None else (geometry or {}).get('wings', 0)
        self.s = _clean_samples(samples)
        self.detail = detail if detail is not None and len(detail['t']) >= 2 else None


DEFAULT_GEOMETRY = dict(
    wheels=[(0.72, -0.12, 1.3), (-0.72, -0.12, 1.3), (0.72, -0.12, -1.2), (-0.72, -0.12, -1.2)],
    radius=(0.32, 0.32), steer_ratio=16.0)

_SAMPLE_FIELDS = (('pos', 3), ('rot', 3), ('vel', 3), ('rpm', 0), ('gear', 0), ('steer', 0), ('gas', 0), ('brake', 0))


def _clean_samples(samples):
    if samples is None or len(samples['t']) == 0:
        return None
    t = np.asarray(samples['t'], dtype='f8')
    s = {'t': t}
    for name, width in _SAMPLE_FIELDS:
        a = np.asarray(samples[name], dtype='f8')
        if a.shape != ((len(t), width) if width else (len(t),)):
            raise ValueError('samples[%r] has shape %r for %d samples' % (name, a.shape, len(t)))
        s[name] = a
    if samples.get('wheel_angle') is not None:
        s['wheel_angle'] = np.asarray(samples['wheel_angle'], dtype='f8')
    if samples.get('slip') is not None:
        s['slip'] = np.asarray(samples['slip'], dtype='f8').reshape(len(t), 4)
    # The game teleports a car far away for one update when a driver takes it over: drop such samples.
    good = np.isfinite(t) & np.isfinite(s['pos']).all(axis=1) & np.isfinite(s['rot']).all(axis=1) \
        & np.isfinite(s['vel']).all(axis=1) & (np.abs(s['pos']) < 1e5).all(axis=1) \
        & (np.abs(s['vel']) < 500).all(axis=1)
    order = np.argsort(t[good], kind='stable')
    s = {k: v[good][order] for k, v in s.items()}
    keep = np.concatenate([[True], np.diff(s['t']) > 0]) if len(s['t']) else np.zeros(0, bool)
    s = {k: v[keep] for k, v in s.items()}
    return s if len(s['t']) else None


def _lstr(text):
    b = (text or '').encode('utf8')
    return struct.pack('<i', len(b)) + b


def _standings(cars, t0, t_end, is_race):
    """Leaderboard snapshots for the stretch written. Returns (times, groups): groups[i] is in force from
    times[i]; times[0] is -inf."""
    events = sorted((t, ms, i) for i, c in enumerate(cars) for t, ms in c.laps if t <= t_end)
    laps = [0] * len(cars)
    total = [0.0] * len(cars)
    best = [0.0] * len(cars)

    def snapshot():
        if is_race:
            order = sorted(range(len(cars)), key=lambda i: (-laps[i], total[i] if laps[i] else 0.0, i))
        else:
            order = sorted(range(len(cars)), key=lambda i: (best[i] <= 0, best[i], i))
        g = np.zeros(len(cars), dtype=STANDING)
        for row, i in enumerate(order):
            g[row] = (i, -1.0 if is_race else best[i], 1 if is_race else 0, laps[i], total[i] if is_race else -1.0)
        return g

    times, groups = [-np.inf], [snapshot()]
    leader = 0
    for t, ms, i in events:
        laps[i] += 1
        total[i] += ms
        best[i] = ms if best[i] <= 0 else min(best[i], ms)
        if is_race and laps[i] <= leader:
            continue
        leader = max(leader, laps[i])
        if t <= t0:
            groups[0] = snapshot()
        else:
            times.append(t)
            groups.append(snapshot())
    return np.array(times), groups


def _body_frames(car, geo, T, dt, state, stale_s, max_gap_s):
    """Builds BODY records for frame times T (a chunk). `state` carries wheel spin between chunks."""
    n = len(T)
    out = np.zeros(n, dtype=BODY)
    s = car.s
    if s is None:
        return out
    t = s['t']
    i = np.searchsorted(t, T, side='right') - 1
    seen = i >= 0
    if not seen.any():
        return out
    i0 = np.clip(i, 0, len(t) - 1)
    i1 = np.clip(i + 1, 0, len(t) - 1)
    gap = t[i1] - t[i0]
    moving = seen & (i1 > i0) & (gap <= max_gap_s)
    w = np.where(moving, (T - t[i0]) / np.where(gap > 0, gap, 1.0), 0.0)

    def lerp(name):
        a, b = s[name][i0], s[name][i1]
        ww = w if a.ndim == 1 else w[:, None]
        return a + (b - a) * ww

    pos = lerp('pos')
    rot = wrap_angle(s['rot'][i0] + wrap_angle(s['rot'][i1] - s['rot'][i0]) * w[:, None])
    vel = np.where(moving[:, None], lerp('vel'), 0.0)   # a car that is held in place does not move
    rpm = lerp('rpm')
    steer = lerp('steer')
    gas = lerp('gas')
    near = np.where(w > 0.5, i1, i0)
    gear = s['gear'][near]
    brake = s['brake'][near]

    present = seen & (moving | (T - t[i0] <= stale_s))
    for a, b in car.absent:
        present &= ~((T >= a) & (T < b))

    rb = euler_to_matrix(rot[:, 0], rot[:, 1], rot[:, 2])
    wheels = np.asarray(geo['wheels'], dtype='f8')                        # (4, 3) body frame
    wpos = pos[:, None, :] + np.einsum('nij,wj->nwi', rb, wheels)
    if 'wheel_angle' in s:
        delta = s['wheel_angle'][i0] + (s['wheel_angle'][i1] - s['wheel_angle'][i0]) * w
    else:
        delta = np.radians(steer) / abs(geo.get('steer_ratio') or 16.0)
    forward = np.einsum('ni,ni->n', vel, rb[:, :, 2])                    # speed along the car's nose
    radius = geo.get('radius') or (0.32, 0.32)
    wav = np.stack([forward / radius[0], forward / radius[0], forward / radius[1], forward / radius[1]], axis=1)
    zero = np.zeros(n)
    hub_local = np.empty((n, 4, 3, 3))                                   # hub relative to the body
    for k in range(4):
        camber = -REMOTE_CAMBER_RAD if k % 2 == 0 else REMOTE_CAMBER_RAD
        hub_local[:, k] = euler_to_matrix(delta if k < 2 else zero, 0.0, 0.0) @ euler_to_matrix(0.0, 0.0, camber)

    # Where the driver's own game reported the car, its wheels replace the ones made up above.
    d = car.detail
    detailed = np.zeros(n, dtype=bool)
    if d is not None:
        j = np.searchsorted(d['t'], T, side='right') - 1
        j0 = np.clip(j, 0, len(d['t']) - 1)
        j1 = np.clip(j + 1, 0, len(d['t']) - 1)
        dgap = d['t'][j1] - d['t'][j0]
        detailed = present & (j >= 0) & (j1 > j0) & (dgap <= DETAIL_MAX_GAP_S)
        dw = np.where(detailed, (T - d['t'][j0]) / np.where(dgap > 0, dgap, 1.0), 0.0)

        def dlerp(name):
            a, b = d[name][j0], d[name][j1]
            return a + (b - a) * dw.reshape((n,) + (1,) * (a.ndim - 1))

        dnear = np.where(dw > 0.5, j1, j0)
        if detailed.any():
            m = detailed
            wpos[m] = pos[m, None, :] + np.einsum('nij,nwj->nwi', rb[m], dlerp('offset')[m])
            wav[m] = dlerp('wav')[m]
            h = dlerp('hub')[m]                                           # blended matrices: square them up again
            look = h[..., 2] / np.linalg.norm(h[..., 2], axis=-1, keepdims=True)
            left = np.cross(h[..., 1], look)
            left /= np.linalg.norm(left, axis=-1, keepdims=True)
            hub_local[m] = np.stack([left, np.cross(look, left), look], axis=-1)
            steer[m] = dlerp('steer')[m]
            p = m & (d['has_pedals'][dnear] > 0)
            gas[p] = dlerp('gas')[p]
            brake = brake.astype('f8')
            brake[p] = dlerp('brake')[p]

    # Spin: each frame turns the wheel by -wav * dt about its axle (measured on real replays).
    spin = state['spin'] - np.cumsum(wav, axis=0) * dt
    state['spin'] = np.mod(spin[-1], 2 * np.pi)
    wsr = np.empty((n, 4, 3))
    wr = np.empty((n, 4, 3))
    for k in range(4):
        hub = rb @ hub_local[:, k]
        wsr[:, k] = matrix_to_euler(hub)
        wr[:, k] = matrix_to_euler(hub @ euler_to_matrix(0.0, spin[:, k], 0.0))

    out['pos'] = pos
    out['rot'] = rot
    out['wsp'] = wpos
    out['wp'] = wpos
    out['wsr'] = wsr
    out['wr'] = wr
    out['vel'] = vel
    out['rpm'] = np.clip(rpm, 0, 60000)
    out['wav'] = np.clip(wav, -60000, 60000)
    out['load'] = 100.0
    if 'slip' in s:
        # What the game writes for another driver's wheel while its slip flag is up.
        slipping = (s['slip'][near] > 0) & moving[:, None]
        out['slipRatio'] = np.where(slipping, SLIP_RATIO_FLAGGED, 0.0)
        out['ndSlip'] = np.where(slipping, ND_SLIP_FLAGGED, 0.0)
    if detailed.any():
        m = detailed
        out['bodyNoise'][m] = np.clip(dlerp('body_noise')[m], 0, 100)
        q = m & (d['has_slip'][dnear] > 0)
        if q.any():
            out['load'][q] = np.clip(dlerp('load')[q], 0, 60000)
            out['ndSlip'][q] = np.clip(dlerp('nd_slip')[q], 0, 60000)
            out['slipRatio'][q] = np.clip(dlerp('slip_ratio')[q], -60000, 60000)
    out['steer'] = steer
    out['drivetrain'] = np.clip(np.abs(wav[:, 2:].mean(axis=1)), 0, 60000)
    out['gear'] = np.clip(gear, 0, 255)
    out['gas'] = np.clip(np.rint(gas), 0, 255)
    out['brake'] = np.clip(np.rint(brake), 0, 255)
    out['fuel'] = 255
    out['fuelPerLap'] = 255
    out['engineHealth'] = 255
    out['status'] = STATUS_REMOTE
    out['present'] = present
    if detailed.any():
        m = detailed
        out['tyreDirt'][m] = np.clip(np.rint(d['dirt'][dnear][m]), 0, 255)
        dmg = np.clip(np.rint(d['damage'][dnear][m]), 0, 255)
        for k, name in enumerate(('dmgFrontDeform', 'dmgRear', 'dmgLeft', 'dmgRight', 'dmgFront')):
            out[name][m] = dmg[:, k]
        out['fuel'][m] = np.clip(np.rint(d['fuel'][dnear][m]), 0, 255)
        out['dirt'][m] = np.clip(np.rint(d['body_dirt'][dnear][m]), 0, 255)
        out['status'][m] = (STATUS_REMOTE + STATUS_LIGHTS * (d['lights'][dnear][m] > 0)
                            + STATUS_HORN * (d['horn'][dnear][m] > 0))

    # Lap counters, from the server's own lap times.
    if car.laps:
        lt = np.array([a for a, _ in car.laps])
        lm = np.array([b for _, b in car.laps], dtype='f8')
        done = np.searchsorted(lt, T, side='right')
        since = np.where(done > 0, lt[np.clip(done - 1, 0, None)], t[0])
        best = np.minimum.accumulate(lm)
        out['lastLap'] = np.where(done > 0, lm[np.clip(done - 1, 0, None)], 0)
        out['bestLap'] = np.where(done > 0, best[np.clip(done - 1, 0, None)], 0)
        out['lap'] = np.clip(done, 0, 255)
    else:
        since = np.full(n, t[0])
    out['lapTime'] = np.clip((T - since) * 1000.0, 0, 4e9)
    if car.laps:
        crossed = np.searchsorted(lt, T, side='right') > np.searchsorted(lt, T - dt, side='right')
        out['status'][crossed & present] |= STATUS_LAP_DONE

    # While no driver is connected the game repeats the car's last frame, hidden; the spin stops too.
    frozen = seen & ~present
    if frozen.any():
        last = state.get('last')
        idx = np.where(present, np.arange(n), -1)
        np.maximum.accumulate(idx, out=idx)
        take = frozen & (idx >= 0)
        out[take] = out[idx[take]]
        if last is not None:
            out[frozen & (idx < 0)] = last
        out['present'][frozen] = 0
        out['status'][frozen] &= ~np.uint16(STATUS_LAP_DONE)             # one lap mark, not one per copy
    if present.any():
        state['last'] = out[np.nonzero(present)[0][-1]].copy()
    out[~seen] = np.zeros(1, dtype=BODY)                                  # before the car first appeared
    state['detailed'] = state.get('detailed', 0) + int(detailed.sum())
    return out


SESSION_TYPES = {'PRACTICE': (1, 'Practice'), 'QUALIFY': (2, 'Qualify'), 'RACE': (3, 'Race')}


def csp_session_data(session, laps=0, minutes=0.0):
    """CSP's EXT_SESSIONDATA_v1 record, which names the session in the replay (without it CSP says
    Practice): str name, str spawn set, u8 type, u16 0, u32 laps, f32 minutes, f32 -1, i32 -1."""
    kind, name = SESSION_TYPES.get(str(session).upper(), (1, str(session).title() or 'Practice'))
    spawn = b'START' if kind == 3 else b'PIT'
    name = name.encode()
    return (struct.pack('<I', len(name)) + name + struct.pack('<I', len(spawn)) + spawn +
            struct.pack('<BHIffi', kind, 0, int(laps), float(minutes), -1.0, -1))


def _csp_section(num_cars, num_frames, session_data=None):
    """A CSP section holding an empty per-car record for every car (see CSP_PERCAR_EMPTY)."""
    def entry(name, data):
        name = name.encode()
        return struct.pack('<I', len(name)) + name + struct.pack('<I', len(data)) + data

    blob = zlib.compress(CSP_PERCAR_EMPTY * num_frames, 9)
    out = entry('EXT_SESSIONDATA_v1', session_data) if session_data else b''
    return out + b''.join(entry('EXT_PERCAR_v7:%d' % ci, blob) for ci in range(num_cars))


def write_replay(path, track, layout, cars, t0, num_frames, interval_ms=60.0, weather='', sun_angle=0.0,
                 is_race=True, standings=True, stale_s=3.0, max_gap_s=1.0, chunk=16384, progress=None,
                 csp=True, session=None):
    """Writes a replay of `num_frames` frames starting at time `t0` (same clock as the cars' samples).

    sun_angle: degrees, one number or (at the first frame, at the last frame). AC's scale: 0 is 13:00,
        16 degrees per hour.
    Returns a small summary dict. The file is written under a .part name and renamed when complete.
    """
    if not cars:
        raise ValueError('no cars')
    num_frames = int(num_frames)
    if num_frames < 1:
        raise ValueError('no frames')
    dt = interval_ms / 1000.0
    t_end = t0 + (num_frames - 1) * dt
    frame_times = t0 + np.arange(num_frames) * dt

    glob = np.zeros(num_frames, dtype=GLOBAL)
    a, b = (sun_angle, sun_angle) if np.isscalar(sun_angle) else sun_angle
    glob['sun'] = np.linspace(a, b, num_frames)
    if standings:
        times, groups = _standings(cars, t0, t_end, is_race)
        glob['standing'] = np.clip(np.searchsorted(times, frame_times, side='right') - 1, 0, len(groups) - 1)
    else:
        groups = []

    part = path + '.part'
    summary = dict(path=path, frames=num_frames, cars=[])
    with open(part, 'wb') as f:
        f.write(struct.pack('<id', VERSION, float(interval_ms)))
        f.write(_lstr(weather) + _lstr(track) + _lstr(layout))
        f.write(struct.pack('<iiii', len(cars), num_frames, num_frames, 0))
        glob.tofile(f)
        for ci, car in enumerate(cars):
            geo = dict(DEFAULT_GEOMETRY)
            geo.update({k: v for k, v in (car.geometry or {}).items() if v is not None})
            dtype = frame_dtype(car.wings)
            f.write(_lstr(car.model) + _lstr(car.driver) + _lstr(car.nation) + _lstr(car.team) + _lstr(car.skin))
            f.write(struct.pack('<ii', num_frames, car.wings))
            state = {'spin': np.zeros(4)}
            shown = 0
            for start in range(0, num_frames, chunk):
                T = frame_times[start:start + chunk]
                rec = np.zeros(len(T), dtype=dtype)
                rec['b'] = _body_frames(car, geo, T, dt, state, stale_s, max_gap_s)
                shown += int(rec['b']['present'].sum())
                rec.tofile(f)
            done = [(ms, 1 if cuts == 0 else 0) for (t, ms), cuts in zip(car.laps, car.lap_cuts) if t <= t_end]
            f.write(struct.pack('<I', len(done)) + b''.join(struct.pack('<II', ms, ok) for ms, ok in done))
            summary['cars'].append(dict(model=car.model, driver=car.driver, frames_present=shown,
                                        frames_detailed=state.get('detailed', 0),
                                        own_geometry=car.geometry is not None))
            if progress:
                progress(ci + 1, len(cars))
        f.write(struct.pack('<I', len(groups) + 1))
        for g in groups:
            g.tofile(f)
        if csp:
            # The count above is groups + 1, and CSP 0.2.11 reads that many: without one more group here it
            # reads the start of the CSP section as standings and crashes (0.3.2 does not). Found 2026-11-16.
            if groups:
                groups[-1].tofile(f)
            else:
                last = np.zeros(len(cars), dtype=STANDING)
                last['car'] = np.arange(len(cars))
                last.tofile(f)
            at = f.tell()
            if session is None:
                session = 'RACE' if is_race else 'PRACTICE'
            most = max([sum(1 for t, _ in c.laps if t <= t_end) for c in cars] or [0])
            f.write(_csp_section(len(cars), num_frames, csp_session_data(session, most if is_race else 0)))
            f.write(CSP_POSTFIX + struct.pack('<II', at, 1))
        summary['size'] = f.tell()
    os.replace(part, path)
    summary['standings_groups'] = len(groups)
    return summary


if __name__ == '__main__':
    import sys
    r = Replay(sys.argv[1])
    print('%s: version %d, %.3f ms/frame, %d frames (%.1f min), %d cars, track %s %s' % (
        os.path.basename(r.path), r.version, r.interval_ms, r.num_frames,
        r.num_frames * r.interval_ms / 60000, r.num_cars, r.track, r.layout))
    print('weather %r, recording index %d, standings groups %d, CSP section %s' % (
        r.weather, r.rec_index, len(r.standings), 'at %d' % r.csp_off if r.csp_off else 'none'))
    for c in r.cars:
        shown = int(r.frames(c)['b']['present'][::25].mean() * 100)
        print('%3d %-40s %-28s %-24s wings %d, laps %d, present %d%%' % (
            c['index'], c['model'], c['driver'], c['skin'], c['wings'], len(c['laps']), shown))
