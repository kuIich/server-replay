"""Compares a replay written by this project with the game's own replay of the same stretch.

    python tools/compare_replays.py <game.acreplay> <written.acreplay> [--from <frame of the game's replay>]

Per car, over the frames in which it moves in both: largest position difference, wheel differences in
the car's own axes (x sideways, z lengthwise, y height), wheel hub rotation, wheel speed, rpm, gear.

Cars are paired by model, skin and driver name, not by their place in the file: make_replay.py puts
cars in the order they were first seen. A car whose model, skin and name are not unique in both files
is left out (listed), unless --pair <game index>=<written index> names its partner.
"""
import collections
import argparse
import os
import sys

import numpy as np

sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)), '..'))
import acreplay as ar   # noqa: E402


def pairs(r, o, given=()):
    """[(game car index, written car index)]: the --pair ones, then every car whose (model, skin, driver)
    is found exactly once in each file."""
    key = lambda c: (c['model'], c['skin'], c['driver'])
    theirs = collections.Counter(key(c) for c in r.cars)
    mine = collections.defaultdict(list)
    for c in o.cars:
        mine[key(c)].append(c['index'])
    out = list(given)
    taken = {a for a, _ in out} | {b for _, b in out}
    for c in r.cars:
        if c['index'] in taken:
            continue
        k = key(c)
        if theirs[k] == 1 and len(mine[k]) == 1 and mine[k][0] not in taken:
            out.append((c['index'], mine[k][0]))
        elif mine[k]:
            print('car %d (%s, %s, %s) is not unique: left out, or use --pair' % ((c['index'],) + k))
    return out


def compare(r, out_path, a, n, given=()):
    o = ar.Replay(out_path)
    rows = []
    for ci, oi in pairs(r, o, given):
        x = r.frames(ci)['b'][a:a + n]
        y = o.frames(oi)['b']
        both = (x['present'] == 1) & (y['present'] == 1)
        moving = both & (np.linalg.norm(x['vel'].astype('f8'), axis=1) > 5)
        if moving.sum() < 50:
            continue
        x, y = x[moving], y[moving]
        d = lambda name: np.abs(x[name].astype('f8') - y[name].astype('f8'))
        rb = ar.euler_to_matrix(x['rot'][:, 0], x['rot'][:, 1], x['rot'][:, 2])
        wl = np.einsum('nji,nwj->nwi', rb, x['wp'].astype('f8') - y['wp'].astype('f8'))   # wheel error, body frame
        hub = np.abs(ar.wrap_angle(x['wsr'].astype('f8') - y['wsr'].astype('f8')))
        rows.append((ci, r.cars[ci]['model'][:34], int(moving.sum()), d('pos').max(),
                     np.abs(wl[..., 0]).max(), np.abs(wl[..., 2]).max(), np.median(np.abs(wl[..., 1])),
                     np.abs(wl[..., 1]).max(), np.median(hub), hub.max(),
                     np.median(d('wav')), np.median(d('rpm')), int((x['gear'] != y['gear']).sum())))
    print('car model                               frames  pos max  wheel x  wheel z  wheel y med/max   hub rot med/max'
          '   wav med  rpm med  gear diffs')
    for row in rows:
        print('%3d %-34s %6d  %7.4f  %7.4f  %7.4f  %7.4f %7.4f   %7.4f %7.4f   %7.3f  %7.1f  %d' % row)


if __name__ == '__main__':
    p = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    p.add_argument('game')
    p.add_argument('written')
    p.add_argument('--from', dest='start', type=int, default=0)
    p.add_argument('--pair', action='append', default=[], metavar='GAME=WRITTEN',
                   help='pair these two car indexes (repeatable)')
    args = p.parse_args()
    given = [tuple(int(v) for v in x.split('=')) for x in args.pair]
    compare(ar.Replay(args.game), args.written, args.start, ar.Replay(args.written).num_frames, given)
