"""Writes a small replay from made-up cars and reads it back: checks the container details that the game
and CSP are picky about (each was found by a replay that failed to load or lacked something in game).

    python tests/test_replay.py          (needs numpy)
"""
import os
import struct
import sys
import tempfile
import zlib

import numpy as np

sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)), '..'))
import acreplay as ar   # noqa: E402


def car(model, x0, laps, absent=()):
    t = np.arange(0.0, 60.0, 1 / 30)
    pos = np.stack([x0 + 20 * t, np.zeros_like(t), np.zeros_like(t)], axis=1)
    rot = np.zeros((len(t), 3))
    vel = np.tile([20.0, 0, 0], (len(t), 1))
    n = len(t)
    s = dict(t=t, pos=pos, rot=rot, vel=vel, rpm=np.full(n, 5000.0), gear=np.full(n, 4.0), steer=np.zeros(n),
             gas=np.full(n, 200.0), brake=np.zeros(n))
    return ar.Car(model, 'skin', model.upper(), samples=s, laps=laps, absent=absent)


def csp_entries(r):
    blob = bytes(r.m[r.csp_off:r.size - len(ar.CSP_POSTFIX) - 8])
    out, i = [], 0
    while i < len(blob):
        n = struct.unpack_from('<I', blob, i)[0]
        name = blob[i + 4:i + 4 + n].decode()
        ln = struct.unpack_from('<I', blob, i + 4 + n)[0]
        out.append((name, blob[i + 8 + n:i + 8 + n + ln]))
        i += 8 + n + ln
    return out


tmp = tempfile.mkdtemp()
cars = [car('a', 0, [(20.0, 20000), (40.0, 19500, 2)]),
        car('b', 5, [(21.0, 21000), (30.0, 9000), (42.0, 12000)], absent=[(30.01, 50.0)])]   # b leaves on its lap frame
path = os.path.join(tmp, 'test.acreplay')
summary = ar.write_replay(path, 'track', 'layout', cars, 0.0, 1000, 60.0, session='RACE')
r = ar.Replay(path)

# shape
assert (r.num_cars, r.num_frames, r.rec_index) == (2, 1000, 1000)
assert [c['driver'] for c in r.cars] == ['A', 'B']

# standings: the count field says groups + 1, and with a CSP section that many groups must be present
count = struct.unpack_from('<I', r.m, r.after_cars)[0]
assert count == len(r.standings) == summary['standings_groups'] + 1, (count, len(r.standings))
assert (r.standings[-1] == r.standings[-2]).all()

# CSP section: session record first, then one per-car record per car: the empty record with the car's
# gear (+1), throttle, clutch (released without own-car detail) and extras where the car is shown
entries = csp_entries(r)
assert [n for n, _ in entries] == ['EXT_SESSIONDATA_v1', 'EXT_PERCAR_v7:0', 'EXT_PERCAR_v7:1'], entries
assert entries[0][1] == ar.csp_session_data('RACE', 3)
for k in (0, 1):
    pc = np.frombuffer(zlib.decompress(entries[1 + k][1]), ar.PERCAR)
    b = r.frames(k)['b']
    assert len(pc) == 1000
    assert (pc['car']['gear'] == b['gear'] + 1).all() and (pc['car']['gas'] == b['gas']).all()
    assert (pc['car']['clutch'] == ar.CLUTCH_RELEASED).all() and not pc['car']['extras'].any()
    rest = pc.copy()
    rest['car']['gear'], rest['car']['gas'], rest['car']['clutch'] = 2, 1, 0      # the empty record's values
    assert rest.tobytes() == ar.CSP_PERCAR_EMPTY * 1000, 'only those three fields differ from the empty record'

# extra D from the samples; a slot that never appears keeps the empty record
ed = car('c', 0, [])
ed.s['extra_d'] = (ed.s['t'] > 30).astype('f8')
nobody = ar.Car('d', 'skin', 'D')
edp = os.path.join(tmp, 'extra.acreplay')
ar.write_replay(edp, 'track', '', [ed, nobody], 0.0, 1000, 60.0)
ee = csp_entries(ar.Replay(edp))
pc = np.frombuffer(zlib.decompress(ee[1][1]), ar.PERCAR)
on = (np.arange(1000) * 0.06) > 30
assert (pc['car']['extras'][on] == ar.EXTRA_D).all() and not pc['car']['extras'][~on][1:].any()
assert zlib.decompress(ee[2][1]) == ar.CSP_PERCAR_EMPTY * 1000

# lap table: (ms, 1 for a clean lap)
assert r.cars[0]['laps'].tolist() == [[20000, 1], [19500, 0]]
assert r.cars[1]['laps'].tolist() == [[21000, 1], [9000, 1], [12000, 1]]

# timeline lap marks: one flagged frame per lap that a present car completes
for k, want in ((0, 2), (1, 2)):         # car b's third lap falls while it is away
    b = r.frames(k)['b']
    marks = int(((b['status'] & ar.STATUS_LAP_DONE) != 0).sum())
    assert marks == want, (k, marks)
    assert not (b['status'][b['present'] == 0] & ar.STATUS_LAP_DONE).any(), 'a hidden frame carries a lap mark'

# time of day: EXT_CONDITIONSVERSION_v1 + EXT_PERFRAME_v1 after the session record, one record per frame
timed = os.path.join(tmp, 'timed.acreplay')
weather = 'sol_01_clear_type=15_time=0_mult=1_start=1750496400'
ar.write_replay(timed, 'track', '', cars, 0.0, 1000, 60.0, weather=weather, session='RACE',
                time_of_day=(46860.0, 46860.0 + 999 * 0.06), ambient=24, road=30)
tr = ar.Replay(timed)
te = csp_entries(tr)
assert [n for n, _ in te] == ['EXT_SESSIONDATA_v1', 'EXT_CONDITIONSVERSION_v1', 'EXT_PERFRAME_v1',
                              'EXT_PERCAR_v7:0', 'EXT_PERCAR_v7:1'], [n for n, _ in te]
assert te[1][1] == struct.pack('<I', 1)
pf = np.frombuffer(zlib.decompress(te[2][1]), ar.PERFRAME)
assert len(pf) == 1000
assert abs(pf['timeOfDay'][0] - 46860.0) < 1e-6 and abs(pf['timeOfDay'][-1] - (46860.0 + 59.94)) < 1e-6
assert (pf['weatherCurrent'] == 15).all() and (pf['weatherUpcoming'] == 15).all()
assert (pf['ambientC'] == 24).all() and (pf['roadC'] == 30).all() and not pf['b16'].any() and not pf['clock'].any()
count = struct.unpack_from('<I', tr.m, tr.after_cars)[0]
assert count == len(tr.standings), 'the 0.2.11 standings group must still be there'
# past midnight the time of day wraps
assert abs(np.frombuffer(zlib.decompress(ar.csp_conditions([86400.0 + 5])), ar.PERFRAME)['timeOfDay'][0] - 5) < 1e-9

# weather names
for name, want in (('sol_01_clear_type=15_time=0_mult=1_start=1', 15), ('sol_24_light_rain', 6), ('sol_25_rain', 7),
                   ('3_clear', 15), ('7_heavy_clouds', 19), ('1_heavy_fog', 20), ('2_light_fog', 21),
                   ('sol_33_heavy_thunderstorm', 2), ('sol_06_overcast', 19), ('something', 15), ('', 15),
                   ('x_type=7_time=0', 7)):
    assert ar.weather_type(name) == want, (name, ar.weather_type(name), want)
assert ar.sun_angle_to_time_of_day(0) == 13 * 3600 and ar.sun_angle_to_time_of_day(80) == 18 * 3600

# without CSP: no extra group, no section
plain = os.path.join(tmp, 'plain.acreplay')
ar.write_replay(plain, 'track', '', cars, 0.0, 100, 60.0, csp=False)
p = ar.Replay(plain)
assert p.csp_off is None and struct.unpack_from('<I', p.m, p.after_cars)[0] == len(p.standings) + 1

print('ALL OK')
