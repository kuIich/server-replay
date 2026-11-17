"""Test of the writer: takes a replay the game wrote, keeps only what a server knows about each car
(position, rotation, velocity, rpm, gear, steering, throttle, brake light), writes a new replay from
that, and reports how far the rebuilt frames are from the game's own.

    python tools/rebuild_from_replay.py <in.acreplay> <out.acreplay> --cars <assettocorsa/content/cars>
                                         [--from <frame>] [--frames <count>] [--control <out2.acreplay>]

--control also writes the same stretch with the game's own frames copied byte for byte, in the container
this writer produces. If the game opens the control but not the rebuilt file, the frame content is at fault.
"""
import argparse
import os
import struct
import sys

import numpy as np

sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)), '..'))
import acreplay as ar          # noqa: E402
from cardata import car_geometry   # noqa: E402
from compare_replays import compare   # noqa: E402


def car_from_frames(r, ci, a, b, cars_dir, measured_wheel_angle):
    c = r.cars[ci]
    dt = r.interval_ms / 1000.0
    f = r.frames(ci)['b']
    geo = car_geometry(cars_dir, c['model']) if cars_dir else None
    # samples: every frame in which a driver was in the car, from a little before the stretch
    lo = max(0, a - 50)
    seg = f[lo:b]
    vel = seg['vel'].astype('f8')
    good = (seg['present'] == 1) & np.isfinite(vel).all(axis=1)
    k = np.nonzero(good)[0]
    s = seg[k]
    samples = dict(t=(lo + k) * dt, pos=s['pos'], rot=s['rot'], vel=s['vel'], rpm=s['rpm'], gear=s['gear'],
                   steer=s['steer'], gas=s['gas'], brake=s['brake'])
    if measured_wheel_angle and len(k):
        rb = ar.euler_to_matrix(s['rot'][:, 0], s['rot'][:, 1], s['rot'][:, 2])
        hub = ar.euler_to_matrix(s['wsr'][:, 0, 0], s['wsr'][:, 0, 1], s['wsr'][:, 0, 2])
        samples['wheel_angle'] = ar.matrix_to_euler(np.swapaxes(rb, 1, 2) @ hub)[:, 0]
    # spans without a driver
    absent = []
    pr = seg['present']
    edges = np.nonzero(np.diff(np.concatenate([[1], pr, [1]]).astype('i1')))[0]
    for x, y in zip(edges[::2], edges[1::2]):
        absent.append(((lo + x) * dt, (lo + y) * dt))
    # laps: the lap clock of a car falls back to zero when it crosses the line
    full = f[:b]
    lt = full['lapTime'].astype('i8')
    drop = np.nonzero((np.diff(lt) < -5000) & (full['present'][1:] == 1) & (full['present'][:-1] == 1))[0]
    laps = [((j + 1) * dt, int(lt[j])) for j in drop]
    return ar.Car(c['model'], c['skin'], c['driver'], c['nation'], c['team'], samples=samples, laps=laps,
                  absent=absent, geometry=geo, wings=c['wings'])


def write_control(r, path, a, n):
    """The game's own frames for the stretch, in this writer's container."""
    glob = np.zeros(n, dtype=ar.GLOBAL)
    src = r.global_frames()[a:a + n]
    glob['sun'] = src['sun']
    first = int(src['standing'][0])
    groups = r.standings[first:int(src['standing'].max()) + 1]
    glob['standing'] = np.clip(src['standing'].astype('i4') - first, 0, max(len(groups) - 1, 0))
    with open(path + '.part', 'wb') as f:
        f.write(struct.pack('<id', ar.VERSION, r.interval_ms))
        f.write(ar._lstr(r.weather) + ar._lstr(r.track) + ar._lstr(r.layout))
        f.write(struct.pack('<iiii', r.num_cars, n, n, 0))
        glob.tofile(f)
        for c in r.cars:
            f.write(ar._lstr(c['model']) + ar._lstr(c['driver']) + ar._lstr(c['nation']) + ar._lstr(c['team'])
                    + ar._lstr(c['skin']))
            f.write(struct.pack('<ii', n, c['wings']))
            r.frames(c)[a:a + n].tofile(f)
            f.write(struct.pack('<I', 0))
        f.write(struct.pack('<I', len(groups) + 1))
        np.ascontiguousarray(groups).tofile(f)
    os.replace(path + '.part', path)


def main():
    p = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    p.add_argument('source')
    p.add_argument('out')
    p.add_argument('--cars', help='assettocorsa/content/cars, for wheel positions')
    p.add_argument('--from', dest='start', type=int, default=0, help='first frame')
    p.add_argument('--frames', type=int, default=3000)
    p.add_argument('--control', help='also write the stretch with the original frames')
    p.add_argument('--steer-from-ratio', action='store_true',
                   help='front wheel angle from steering / ratio, as a server would have to, instead of the measured one')
    args = p.parse_args()

    r = ar.Replay(args.source)
    a = max(0, min(args.start, r.num_frames - 1))
    n = min(args.frames, r.num_frames - a)
    dt = r.interval_ms / 1000.0
    cars = [car_from_frames(r, ci, a, a + n, args.cars, not args.steer_from_ratio) for ci in range(r.num_cars)]
    sun = r.global_frames()['sun'][[a, a + n - 1]].astype('f8')
    summary = ar.write_replay(args.out, r.track, r.layout, cars, a * dt, n, r.interval_ms, r.weather,
                              (float(sun[0]), float(sun[1])), is_race=bool(len(r.standings) and r.standings[0]['race'][0]))
    print('wrote %s: %d frames, %d cars, %.1f MB, %d standings groups' % (
        args.out, n, len(cars), summary['size'] / 1e6, summary['standings_groups']))
    missing = sorted({c['model'] for c in summary['cars'] if not c['own_geometry']})
    if missing:
        print('no car data, generic wheels used for:', ', '.join(missing))
    compare(r, args.out, a, n)
    if args.control:
        write_control(r, args.control, a, n)
        print('wrote control', args.control)


if __name__ == '__main__':
    main()
