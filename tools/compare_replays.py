"""Compares a replay written by this project with the game's own replay of the same stretch.

    python tools/compare_replays.py <game.acreplay> <written.acreplay> [--from <frame of the game's replay>]

Per car, over the frames in which it moves in both: largest position difference, wheel differences in
the car's own axes (x sideways, z lengthwise, y height), wheel hub rotation, wheel speed, rpm, gear.
"""
import argparse
import os
import sys

import numpy as np

sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)), '..'))
import acreplay as ar   # noqa: E402


def compare(r, out_path, a, n):
    o = ar.Replay(out_path)
    rows = []
    for ci in range(r.num_cars):
        x = r.frames(ci)['b'][a:a + n]
        y = o.frames(ci)['b']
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
    args = p.parse_args()
    compare(ar.Replay(args.game), args.written, args.start, ar.Replay(args.written).num_frames)
