"""Makes a recording journal out of a replay the game wrote, as if a server recorder had seen that
session: one sample per replay frame for every car with a driver, connect/disconnect and lap events.

    python tools/replay_to_journal.py <in.acreplay> <journal folder> [--from <frame>] [--frames <count>]
                                       [--start-unix <time of frame 0>] [--jitter-ms <n>] [--replace]

The journal folder must be new or empty; --replace first removes the journal files already in it
(session.json, events.jsonl, samples.bin, detail.bin, raw.jsonl, publish.json), so none of an earlier one is left.

Use: an example journal for whoever writes the recorder, and an end-to-end test of make_replay.py.
--jitter-ms adds random network delay to the receive times (the sender timestamps stay exact), to test
that make_replay.py removes it.
"""
import argparse
import os
import sys

import numpy as np

sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)), '..'))
import acreplay as ar              # noqa: E402
from journal import JournalWriter  # noqa: E402

JOURNAL_FILES = ('session.json', 'events.jsonl', 'samples.bin', 'detail.bin', 'raw.jsonl', 'publish.json')


def main():
    p = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    p.add_argument('source')
    p.add_argument('journal')
    p.add_argument('--from', dest='start', type=int, default=0)
    p.add_argument('--frames', type=int, default=3000)
    p.add_argument('--start-unix', type=float, default=1_700_000_000.0)
    p.add_argument('--jitter-ms', type=float, default=0.0)
    p.add_argument('--replace', action='store_true', help='remove the journal already in the folder first')
    args = p.parse_args()
    existing = [n for n in JOURNAL_FILES if os.path.exists(os.path.join(args.journal, n))]
    if existing and not args.replace:
        p.error('%s already holds a journal (%s): use a new folder, or --replace' % (args.journal, ', '.join(existing)))
    for name in existing:
        os.remove(os.path.join(args.journal, name))

    r = ar.Replay(args.source)
    a = max(0, min(args.start, r.num_frames - 1))
    n = min(args.frames, r.num_frames - a)
    dt = r.interval_ms / 1000.0
    t0 = args.start_unix + a * dt
    sun = float(r.global_frames()['sun'][a])
    w = JournalWriter(args.journal, r.track, r.layout,
                      [dict(id=i, model=c['model'], skin=c['skin'], team=c['team'], nation=c['nation'])
                       for i, c in enumerate(r.cars)],
                      session='RACE', is_race=bool(len(r.standings) and r.standings[0]['race'][0]),
                      start_unix=t0, weather=r.weather, sun_angle=sun, time_mult=0, steer_unit='deg')
    rng = np.random.default_rng(1)
    events, rows = [], []
    for ci, c in enumerate(r.cars):
        f = r.frames(ci)['b']
        seg = f[a:a + n]
        pr = seg['present'].astype('i1')
        if pr[0]:
            events.append((t0, 'connect', ci, dict(driver=c['driver'], nation=c['nation'], team=c['team'])))
        for k in np.nonzero(np.diff(pr))[0] + 1:
            if pr[k]:
                events.append((t0 + k * dt, 'connect', ci, dict(driver=c['driver'], nation=c['nation'], team=c['team'])))
            else:
                events.append((t0 + k * dt, 'disconnect', ci, {}))
        lt = f[:a + n]['lapTime'].astype('i8')
        ok = (f[1:a + n]['present'] == 1) & (f[:a + n - 1]['present'] == 1)
        for j in np.nonzero((np.diff(lt) < -5000) & ok)[0]:
            events.append((args.start_unix + (j + 1) * dt, 'lap', ci, dict(lap_ms=int(lt[j]), cuts=0)))
        good = np.nonzero((seg['present'] == 1) & np.isfinite(seg['vel'].astype('f8')).all(axis=1))[0]
        for k in good:
            rows.append((t0 + k * dt, ci, k))
    rows.sort()
    frames = [r.frames(ci)['b'][a:a + n] for ci in range(r.num_cars)]
    for t, ci, k in rows:
        b = frames[ci][k]
        delay = rng.exponential(args.jitter_ms / 1000.0) if args.jitter_ms else 0.0
        w.sample(t + delay, ci, b['pos'].tolist(), b['rot'].astype('f8').tolist(), b['vel'].astype('f8').tolist(),
                 float(b['rpm']), int(b['gear']), gas=int(b['gas']), status=0x10 if b['brake'] else 0,
                 client_ts=int(round((t - args.start_unix + 1000.0) * 1000)), steer_deg=float(b['steer']))
    for t, kind, ci, fields in sorted(events, key=lambda e: e[0]):
        w.event(t, kind, ci, **fields)
    w.close()
    print('journal %s: %d samples, %d events, %d cars, %.1f s from frame %d' % (
        args.journal, len(rows), len(events), r.num_cars, n * dt, a))


if __name__ == '__main__':
    main()
