"""csp_replay_data.py <replay> [--csv DIR]: what Custom Shaders Patch stored in an .acreplay, decoded.

Prints every entry of the CSP section and what is known about it. With --csv it also writes
perframe.csv (time of day, weather), raceframe.csv (session clock), car_<i>.csv (CSP's per-car record,
cars with data only), stream_<key>.bin (raw app/CSP streams) and blob_<key>.bin.

Field meanings and how sure each one is: docs/csp-replay-data.md. Names ending in a byte offset
(f00, u89, ...) are fields whose meaning is not settled.
"""
import argparse
import collections
import os
import struct
import sys
import zlib

import numpy as np

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
import acreplay as ar  # noqa: E402

# EXT_PERFRAME_v1, 56 bytes a frame: time of day (= sim.timeTotalSeconds in the replay), weather type,
# temperatures. Defined in acreplay.py, which also writes it into server replays.
PERFRAME = ar.PERFRAME
# EXT_PERRACEFRAME_v1, 16 bytes a frame: session clock.
RACEFRAME = np.dtype([
    ('msToStart', '<f4'),        # = sim.timeToSessionStart, ms; negative once started
    ('msToEnd', '<f4'),          # = sim.sessionTimeLeft, ms
    ('raceFlag', 'u1'),          # = sim.raceFlagType (ac.FlagType: 0 none, 1 start, 2 caution, 13 finished, ...)
    ('u9', 'u1'),                # always 1 so far
    ('pad', 'u1', 6),
])
# EXT_PERCAR_v7:<car>, 108 bytes a frame: 4 x 20-byte wheel blocks (FL FR RL RR) + 28 bytes for the car.
# Defined (with what each field is) in acreplay.py, which also writes it into server replays.
WHEEL, CARPART, PERCAR = ar.PERCAR_WHEEL, ar.PERCAR_CAR, ar.PERCAR
assert RACEFRAME.itemsize == 16


def entries(replay):
    """[(name, data)] of the CSP section, in file order; [] if the replay has none."""
    if replay.csp_off is None:
        return []
    blob = bytes(replay.m[replay.csp_off:replay.size - len(ar.CSP_POSTFIX) - 8])
    out, i = [], 0
    while i + 8 <= len(blob):
        n = struct.unpack_from('<I', blob, i)[0]
        name = blob[i + 4:i + 4 + n]
        ln = struct.unpack_from('<I', blob, i + 4 + n)[0]
        out.append((name.decode('ascii', 'replace'), blob[i + 8 + n:i + 8 + n + ln]))
        i += 8 + n + ln
    return out


def session_data(d):
    """EXT_SESSIONDATA_v1: per session (name, spawn, type 1/2/3, index, laps, minutes, -1, -1)."""
    out, p = [], 0
    while p < len(d):
        n = struct.unpack_from('<i', d, p)[0]; name = d[p + 4:p + 4 + n].decode(); p += 4 + n
        n = struct.unpack_from('<i', d, p)[0]; spawn = d[p + 4:p + 4 + n].decode(); p += 4 + n
        typ, idx, laps, minutes, x, y = struct.unpack_from('<BHIffi', d, p); p += 19
        out.append(dict(name=name, spawn=spawn, type=typ, index=idx, laps=laps, minutes=minutes, unk=(x, y)))
    return out


def decode(path):
    r = ar.Replay(path)
    es = entries(r)
    res = dict(replay=r, entries=es, text={}, perframe=None, raceframe=None, percar={}, streams=[], blobs=[])
    for name, d in es:
        if name in ('CONFIG_RACE', 'CONFIG_TRACK', 'WFX_IMPLEMENTATION', 'WFX_CONTROLLER'):
            res['text'][name] = d.decode('utf8', 'replace')
        elif name == 'EXT_SESSIONDATA_v1':
            res['sessions'] = session_data(d)
        elif name == 'EXT_PERFRAME_v1':
            res['perframe'] = np.frombuffer(zlib.decompress(d), PERFRAME)
        elif name == 'EXT_PERRACEFRAME_v1':
            res['raceframe'] = np.frombuffer(zlib.decompress(d), RACEFRAME)
        elif name.startswith('EXT_PERCAR_v7:'):
            res['percar'][int(name.split(':')[1])] = np.frombuffer(zlib.decompress(d), PERCAR)
        elif name == 'EXT_EXTRASTREAM_v1':
            res['streams'].append((d[:8], zlib.decompress(d[8:])))
        elif name == 'EXT_EXTRABLOB_v1':
            res['blobs'].append((d[:8], zlib.decompress(d[8:])))
    # Streams that belong to one car each share the last 7 key bytes and come in car order.
    groups = collections.defaultdict(list)
    for k, (key, _) in enumerate(res['streams']):
        groups[key[1:]].append(k)
    res['stream_car'] = {}
    for ks in groups.values():
        if len(ks) == r.num_cars:
            for car, k in enumerate(ks):
                res['stream_car'][k] = car
    return res


def car_has_data(rec):
    return bool(np.any(rec['wheels']['normalA'] != rec['wheels']['normalA'][0]) or np.any(rec['car']['gas'] != rec['car']['gas'][0]))


def main():
    p = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    p.add_argument('replay')
    p.add_argument('--csv', metavar='DIR')
    a = p.parse_args()
    res = decode(a.replay)
    r = res['replay']
    print('%s: %d frames of %.1f ms, %d car slots, CSP section %s' % (
        os.path.basename(a.replay), r.num_frames, r.interval_ms, r.num_cars,
        'absent' if r.csp_off is None else '%d bytes' % (r.size - r.csp_off)))
    for name, d in res['entries']:
        if not name.startswith('EXT_PERCAR_v7:') and name not in ('EXT_EXTRASTREAM_v1', 'EXT_EXTRABLOB_v1'):
            print('  %-26s %9d bytes' % (name, len(d)))
    for k in ('WFX_IMPLEMENTATION', 'WFX_CONTROLLER'):
        if k in res['text']:
            print('    %s = %s' % (k, res['text'][k]))
    for s in res.get('sessions', []):
        print('    session %(index)d %(name)s, spawn %(spawn)s, type %(type)d, %(laps)d laps, %(minutes).0f min' % s)
    pf = res['perframe']
    if pf is not None:
        tod = pf['timeOfDay']
        hm = lambda s: '%02d:%02d:%02d' % (s // 3600, s % 3600 // 60, s % 60)
        print('    time of day %s -> %s, weather %s, ambient %s C, road %s C' % (
            hm(tod[0]), hm(tod[-1]), sorted(set(pf['weatherCurrent'].tolist())),
            sorted(set(pf['ambientC'].astype(float).tolist()))[:3], sorted(set(pf['roadC'].astype(float).tolist()))[:3]))
    rf = res['raceframe']
    if rf is not None:
        print('    session clock: %.1f s to start at the first frame; race flags %s' % (rf['msToStart'][0] / 1000, sorted(set(rf['raceFlag'].tolist()))))
    with_data = [c for c, rec in res['percar'].items() if car_has_data(rec)]
    print('  EXT_PERCAR_v7: %d cars, with data: %s' % (len(res['percar']), ', '.join('%d %s' % (c, r.cars[c]['driver']) for c in with_data)))
    for k, (key, data) in enumerate(res['streams']):
        car = res['stream_car'].get(k)
        if car is not None and not np.any(np.frombuffer(data, 'u1')):
            continue
        print('  stream %s%s: %d bytes = %.3f a frame' % (key.hex(), '' if car is None else ' (car %d)' % car, len(data), len(data) / r.num_frames))
    for key, data in res['blobs']:
        print('  blob %s: %d bytes, starts %r' % (key.hex(), len(data), data[:16]))
    if not a.csv:
        return
    os.makedirs(a.csv, exist_ok=True)
    if pf is not None:
        with open(os.path.join(a.csv, 'perframe.csv'), 'w') as f:
            f.write('frame,timeOfDay_s,weatherCurrent,weatherUpcoming,ambientC,roadC,f14,clock_unix\n')
            for i, x in enumerate(pf):
                f.write('%d,%.3f,%d,%d,%g,%g,%g,%.3f\n' % (i, x['timeOfDay'], x['weatherCurrent'], x['weatherUpcoming'],
                                                       x['ambientC'], x['roadC'], x['f14'], x['clock']))
    if rf is not None:
        with open(os.path.join(a.csv, 'raceframe.csv'), 'w') as f:
            f.write('frame,msToStart,msToEnd,raceFlag,u9\n')
            for i, x in enumerate(rf):
                f.write('%d,%.1f,%.1f,%d,%d\n' % (i, x['msToStart'], x['msToEnd'], x['raceFlag'], x['u9']))
    for c in with_data:
        rec = res['percar'][c]
        wcols = [n for n in WHEEL.names]
        head = ['frame'] + ['%s_%s' % (n, w) for w in ('fl', 'fr', 'rl', 'rr') for n in wcols]
        ccols = [n for n in CARPART.names]
        for n in ccols:
            sub = CARPART.fields[n][0]
            head += ['%s_%d' % (n, i) for i in range(sub.shape[0])] if sub.shape else [n]
        with open(os.path.join(a.csv, 'car_%d.csv' % c), 'w') as f:
            f.write(','.join(head) + '\n')
            for i, x in enumerate(rec):
                row = [str(i)]
                for w in range(4):
                    row += ['%g' % x['wheels'][w][n] for n in wcols]
                for n in ccols:
                    v = x['car'][n]
                    row += ['%g' % e for e in np.atleast_1d(v)]
                f.write(','.join(row) + '\n')
    for key, data in res['streams']:
        if not np.any(np.frombuffer(data, 'u1')):
            continue
        with open(os.path.join(a.csv, 'stream_%s.bin' % key.hex()), 'wb') as f:
            f.write(data)
    for key, data in res['blobs']:
        with open(os.path.join(a.csv, 'blob_%s.bin' % key.hex()), 'wb') as f:
            f.write(data)
    print('written to', a.csv)


if __name__ == '__main__':
    main()
