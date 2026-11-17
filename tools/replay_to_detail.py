"""Makes own-car detail (a detail.bin, see detail.py) out of a replay the game wrote, as if the driver's
game had run client/rac_replay_detail.lua during that drive: the recording player's car is the only one
a replay holds in full.

    python tools/replay_to_detail.py <own.acreplay> <out detail.bin> --frame0-unix <unix time of frame 0>
                                      [--car-id 0] [--session-zero-unix <t>] [--level 2] [--mirror]

Use: testing make_replay.py's detail path against the truth (the same replay). --frame0-unix ties the
replay to the server's journal of the same drive. --mirror writes the side axis pointing right, as the
game may report it; make_replay.py has to cope with both.
"""
import argparse
import os
import sys

import numpy as np

sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)), '..'))
import acreplay as ar       # noqa: E402
import detail as dt_format  # noqa: E402


def main():
    p = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    p.add_argument('source')
    p.add_argument('out')
    p.add_argument('--frame0-unix', type=float, required=True)
    p.add_argument('--car-id', type=int, default=0, help='entry-list id to put in the uploads')
    p.add_argument('--session-zero-unix', type=float, help='unix time at which the session clock reads 0')
    p.add_argument('--level', type=int, default=2)
    p.add_argument('--mirror', action='store_true')
    args = p.parse_args()

    r = ar.Replay(args.source)
    f = r.frames(0)['b']
    step = r.interval_ms / 1000.0
    zero = args.session_zero_unix if args.session_zero_unix is not None else args.frame0_unix - 1234.5
    rb = ar.euler_to_matrix(f['rot'][:, 0], f['rot'][:, 1], f['rot'][:, 2])
    pos = f['pos'].astype('f8')
    offset = np.einsum('nji,nwj->nwi', rb, f['wp'].astype('f8') - pos[:, None, :])
    hub = np.stack([np.swapaxes(rb, 1, 2) @ ar.euler_to_matrix(f['wsr'][:, w, 0], f['wsr'][:, w, 1], f['wsr'][:, w, 2])
                    for w in range(4)], axis=1)                       # columns: left, up, forward
    comps = np.stack([hub[..., 0, 2], hub[..., 1, 2], hub[..., 0, 1]], axis=-1)   # fwd.side, fwd.up, up.side
    side = -1.0 if args.mirror else 1.0
    if os.path.exists(args.out):
        os.remove(args.out)
    q = lambda v, scale, lo, hi: int(min(max(round(float(v) * scale), lo), hi))
    uploads, samples = 0, []
    with open(args.out, 'ab') as out:
        for k in range(len(f)):
            b = f[k]
            if not b['present']:
                continue
            row = [q((args.frame0_unix + k * step - zero), 1000, -2 ** 31, 2 ** 31 - 1), q(b['steer'], 10, -32768, 32767)]
            row += [int(b['gas']), int(b['brake']), 0, 0] if args.level == 2 else [0, 0, 0, 0]
            for w in range(4):
                row += [q(offset[k, w, 0] * side, 1000, -32768, 32767), q(offset[k, w, 1], 1000, -32768, 32767),
                        q(offset[k, w, 2], 1000, -32768, 32767)]
            for w in range(4):
                row += [q(comps[k, w, 0] * side, 32767, -32767, 32767), q(comps[k, w, 1], 32767, -32767, 32767),
                        q(comps[k, w, 2] * side, 32767, -32767, 32767)]
            row += [q(x, 10, -32768, 32767) for x in b['wav']]
            row += [int(x) for x in b['tyreDirt']]
            row += [int(b['dmgFrontDeform']), int(b['dmgRear']), int(b['dmgLeft']), int(b['dmgRight']), int(b['dmgFront'])]
            row += [int(b['fuel']), int(b['dirt']), (1 if b['status'] & ar.STATUS_LIGHTS else 0) + (2 if b['status'] & ar.STATUS_HORN else 0)]
            row += [q(x, 1, 0, 65535) for x in b['load']] + [q(x, 1000, 0, 65535) for x in b['ndSlip']]
            row += [q(x, 10000, -32768, 32767) for x in b['slipRatio']]
            samples.append(tuple(row))
            if len(samples) == 50 or k == len(f) - 1:
                body = dt_format.encode_upload(args.level, args.car_id, 0, samples, tuple(pos[k]))
                out.write(dt_format.STORED.pack(args.frame0_unix + k * step + 0.08, len(body)) + body)
                uploads += 1
                samples = []
    print('%s: %d uploads from %d frames' % (args.out, uploads, len(f)))


if __name__ == '__main__':
    main()
